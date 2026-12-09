# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2026  Picheral, Colin, Irisson (UPMC-CNRS)
#
import contextlib
import datetime
import fcntl
import gzip
import json
import os
import re
import shutil
import tarfile
import tempfile
import time
import uuid
import zipfile
import zlib
from functools import partial
from pathlib import Path
from typing import (
    Any,
    BinaryIO,
    Callable,
    Dict,
    Generator,
    IO,
    Iterable,
    List,
    Literal,
    Optional,
    Set,
    Tuple,
    Union,
)

import stream_unzip
from magic_rs import from_bytes

from API_models.constants import DEFAULT_ARCHIVES, DEFAULT_MIMETYPES
from DB.User import UserIDT
from FS import ZipUtils
from FS.Uploads import get_tus_files_dir
from helpers.AppConfig import Config
from helpers.CustomException import BaseAppException, UnprocessableEntityException
from helpers.DynamicLogs import get_logger
from helpers.httpexception import (
    DETAIL_ARCHIVE_MEMBER_REFUSED,
    DETAIL_CORRUPT_ARCHIVE,
    DETAIL_EMPTY_ARCHIVE,
    DETAIL_FILE_TYPE_NOT_ACCEPTED,
    DETAIL_UNPACK_INTERRUPTED,
    DETAIL_UNPACK_NO_DISK_SPACE,
    DETAIL_UNPACK_PARTIAL,
    DETAIL_UNPACK_TOO_DEEP,
    DETAIL_UNPACK_TOO_LARGE,
    DETAIL_UNPACK_TOO_MANY_ENTRIES,
)

logger = get_logger(__name__)

ArchiveKind = Literal["zip", "tar", "gz"]
MemberClassification = Optional[Union[ArchiveKind, Literal["accepted"]]]
# Called once per extracted entry, with its path, its first bytes when known,
# and whether it is a regular file to check
NewEntryCallback = Callable[[Path, bytes, bool], None]

BUFFER_SIZE = 1024 * 1024
PROGRESS_PREFIX = "⌛"
# Additional accepted tabular/text formats, by extension, as magic detection can't type them
TEXT_EXTENSIONS = {"csv", "txt", "tsv"}

# What a broken archive, sent by the user, raises while being read
CORRUPT_ARCHIVE_EXCEPTIONS = (
    zipfile.BadZipFile,
    stream_unzip.UnzipError,
    zlib.error,
    tarfile.TarError,
    gzip.BadGzipFile,
    EOFError,
)

# What a compressed member can be recognized as, from its first bytes
ARCHIVE_MIME_TYPES = {
    "application/zip",
    "application/gzip",
    "application/x-bzip2",
    "application/x-xz",
    "application/x-tar",
}

# TUS upload ids are uuid4().hex
_UPLOAD_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

# Registry of the archive unpackings in progress, shared between server processes.
SUFFIX = ".json"
TMP_SUFFIX = ".tmp"
# A temporary entry younger than this (s) may be about to be locked and published
TMP_GRACE = 60
# Entries held by this process. On NFS, flock is a per-process POSIX lock, so a
# sweep from the owning process would get the lock of a live entry.
_LIVE: Set[str] = set()
# The HTTP status of an interrupted unpacking, for status polling
INTERRUPTED_STATUS_CODE = 500
# Minimum delay between two visible status changes, unless the state changes
MIN_STATUS_INTERVAL = 1


class EmptyArchiveException(UnprocessableEntityException):
    """An archive without any entry"""

    def __init__(self) -> None:
        super().__init__(DETAIL_EMPTY_ARCHIVE)


class InsufficientStorageException(BaseAppException):
    """Not the user's fault, the server disk is (almost) full"""

    def __init__(self, message: str):
        super().__init__(message, status_code=507)


# A publish keeps aside what it replaces, and journals its moves, next to the staging
# directory, never inside: the archive content there could fake a journal
JOURNAL, PUBLISHED = "moves.jsonl", "published"


def _backup_of(staging: Path) -> Path:
    """Where the publish of staging keeps what it replaces, and its journal"""
    return staging.with_name(staging.name + "~replaced")


class PartialPublishException(BaseAppException):
    """A failed publish could not be undone, part of the extraction may be in place"""

    def __init__(self) -> None:
        super().__init__(DETAIL_UNPACK_PARTIAL, status_code=500)


class FileTypeRefusedException(UnprocessableEntityException):
    """An uploaded plain file, i.e. not an archive, of a type not accepted"""

    def __init__(self) -> None:
        super().__init__(DETAIL_FILE_TYPE_NOT_ACCEPTED)


def _unpack_exception_throw(e: Exception, context: Optional[str] = None) -> None:
    """
    During unpacking: a corrupt or refused archive is the user's problem, raise it as such (422).
    Other errors (e.g. disk full) are re-raised as they are.
    """
    if isinstance(e, BaseAppException):
        # Already qualified, e.g. from a nested archive
        raise e
    if isinstance(e, CORRUPT_ARCHIVE_EXCEPTIONS):
        error_detail = str(e) if str(e) else e.__class__.__name__
        if isinstance(e, tarfile.FilterError):
            message = f"{DETAIL_ARCHIVE_MEMBER_REFUSED}: {error_detail}"
        else:
            message = f"{DETAIL_CORRUPT_ARCHIVE}: {error_detail}"
        logger.error("422 " + message + " " + str(context))
        raise UnprocessableEntityException(message) from e
    _log_exception_throw(e, context)


def _log_exception_throw(e: Exception, context: Optional[str] = None) -> None:
    error_detail = str(e) if str(e) else repr(e)
    message = f"[{e.__class__.__name__}] {error_detail}"
    logger.error("500 " + message + " " + str(context))
    raise e


class _HeaderPeekStream:
    """Wrap a binary stream to peek at first bytes without slowing down subsequent reads."""

    def __init__(self, source, peek_size: int = 512):
        self._source = source
        self._peek_size = peek_size
        self.header = b""

    def reset(self, source) -> None:
        """Reuse this wrapper on the next file of the same archive, or on another stream."""
        self._source = source
        self.header = b""
        # Undo the read() bypass installed once the header was complete
        self.__dict__.pop("read", None)

    def read(self, size: int = -1) -> bytes:
        chunk = self._source.read(size)
        if chunk:
            needed = self._peek_size - len(self.header)
            if needed > 0:
                self.header = (
                    chunk[:needed] if not self.header else self.header + chunk[:needed]
                )
            # Once the header is complete (true after the 1st read() in 99.9% of cases),
            # bypass this Python wrapper for all subsequent reads on this file.
            if len(self.header) >= self._peek_size or size == -1:
                self.read = self._source.read  # type: ignore
        return chunk

    def __enter__(self):
        self._source.__enter__()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        return self._source.__exit__(exc_type, exc_val, exc_tb)

    def __getattr__(self, name):
        return getattr(self._source, name)


class _NewEntryReporter(object):
    """
    Part common to the filtered archive classes: tell, through on_new_entry, each entry
    just written. The callback is in charge of what to keep, refusing and collecting
    embedded archives, it is not duplicated for each archive format.
    It must be set before extraction.
    """

    on_new_entry: Optional[NewEntryCallback] = None

    def _notify_new_entry(self, path: Path, header: bytes, is_file: bool) -> None:
        if self.on_new_entry is not None:
            self.on_new_entry(path, header, is_file)


class _StreamBudget(object):
    """
    Charge an Unpacker for entries and bytes actually streamed from an archive,
    once they exceed the totals declared in the archive metadata. The declared
    totals are already charged before extraction; this only adds the excess, so
    metadata that understates the content cannot bypass the limits.
    """

    def __init__(
        self,
        unpacker: "Unpacker",
        declared_entries: int,
        declared_size: int,
        where: Path,
    ) -> None:
        self._unpacker = unpacker
        self._declared_entries = declared_entries
        self._declared_size = declared_size
        self._where = where
        self._entries = 0
        self._size = 0
        self._charged_entries = 0
        self._charged_size = 0

    def entry(self) -> None:
        self._entries += 1
        excess = self._entries - self._declared_entries
        if excess > self._charged_entries:
            self._unpacker._consume_unpack_budget(
                excess - self._charged_entries, 0, self._where
            )
            self._charged_entries = excess

    def bytes(self, size: int) -> None:
        self._size += size
        excess = self._size - self._declared_size
        if excess > self._charged_size:
            self._unpacker._consume_unpack_budget(
                0, excess - self._charged_size, self._where
            )
            self._charged_size = excess


class FilteredZipFile(_NewEntryReporter):
    """
    Zip archive reader that scans the central directory without keeping members
    in memory and extracts members in a single streaming pass via stream-unzip,
    reporting each extracted member to an on_new_entry callback with its first bytes.
    """

    def __init__(
        self,
        file: Union[str, os.PathLike[str]],
        mode: str = "r",
        allowZip64: bool = True,
    ) -> None:
        if mode != "r":
            raise ValueError(f"Unsupported mode: {mode}")
        self._file_path = Path(file)
        self._fp: Optional[BinaryIO] = None
        self._start_offset: Optional[int] = None
        self.current_entry: Optional[str] = None

    def __enter__(self) -> "FilteredZipFile":
        self._fp = open(self._file_path, "rb", buffering=1024 * 1024)
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def close(self) -> None:
        if self._fp is not None:
            self._fp.close()
            self._fp = None

    def scan_entries(self) -> Generator[Tuple[str, int, bool], None, None]:
        """
        Yield `(name, file_size, is_dir)` for each member in the central directory
        without retaining any member in memory.
        """
        fp = self._fp
        assert fp is not None
        cd_start, entries = ZipUtils.scan_entries_with_offsets(fp)
        min_offset: Optional[int] = None
        for name, file_size, is_dir, header_offset in entries:
            if min_offset is None or header_offset < min_offset:
                min_offset = header_offset
            yield name, file_size, is_dir
        self._start_offset = cd_start if min_offset is None else min_offset

    def extractall(self, path: str, budget: Optional["_StreamBudget"] = None) -> None:
        assert self._fp is not None
        target_dir = Path(path)
        target_dir.mkdir(parents=True, exist_ok=True)
        start_offset = (
            self._start_offset
            if self._start_offset is not None
            else ZipUtils.data_start_offset(self._fp)
        )
        self._fp.seek(start_offset)
        for file_name_bytes, _file_size, unzipped_chunks in stream_unzip.stream_unzip(
            iter(partial(self._fp.read, BUFFER_SIZE), b"")
        ):
            if budget is not None:
                budget.entry()
            name = ZipUtils.decode_name(file_name_bytes)
            self.current_entry = name
            is_dir = ZipUtils.is_dir_name(name)
            rel_path = ZipUtils.safe_rel_path(name)
            if rel_path is None:
                for chunk in unzipped_chunks:
                    if budget is not None:
                        budget.bytes(len(chunk))
                self.current_entry = None
                continue
            dest = target_dir / rel_path
            if is_dir:
                for chunk in unzipped_chunks:
                    if budget is not None:
                        budget.bytes(len(chunk))
                dest.mkdir(parents=True, exist_ok=True)
                self._notify_new_entry(dest, b"", False)
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                header = b""
                with open(dest, "wb") as f_out:
                    for chunk in unzipped_chunks:
                        if not chunk:
                            continue
                        if budget is not None:
                            budget.bytes(len(chunk))
                        if len(header) < 512:
                            header += chunk[: 512 - len(header)]
                        f_out.write(chunk)
                self._notify_new_entry(dest, header, True)
            self.current_entry = None


class FilteredTarFile(_NewEntryReporter, tarfile.TarFile):
    """
    Subclass of TarFile that reports each extracted member to an on_new_entry
    callback, along with its first bytes.
    """

    def __init__(
        self,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        kwargs.setdefault("stream", True)
        super().__init__(*args, **kwargs)
        self._peek: _HeaderPeekStream = _HeaderPeekStream(None)
        self.current_entry: Optional[str] = None

    def _extract_member(self, tarinfo, targetpath, *args, **kwargs) -> None:
        self.current_entry = tarinfo.name
        super()._extract_member(tarinfo, targetpath, *args, **kwargs)
        header, self._peek.header = self._peek.header, b""
        # Only regular files are checked for their format, not dirs and links
        self._notify_new_entry(Path(os.fsdecode(targetpath)), header, tarinfo.isreg())
        self.current_entry = None

    def makefile(self, tarinfo, targetpath) -> None:
        orig_fileobj = self.fileobj
        self._peek.reset(orig_fileobj)
        self.fileobj = self._peek  # type: ignore[assignment]
        try:
            super().makefile(tarinfo, targetpath)
        finally:
            self.fileobj = orig_fileobj

    def scan_entries(self) -> Generator[Tuple[str, int, bool], None, None]:
        """
        Yield `(name, size, is_dir)` for each member in one streaming pass
        without retaining any member in memory.
        """
        assert self.name is not None
        with FilteredTarFile.open(self.name, "r|*", bufsize=BUFFER_SIZE) as tar:
            for member in tar:
                self.current_entry = member.name
                yield member.name, member.size, member.isdir()
            self.current_entry = None


class UnpackStatus(object):
    """
    Writer and reader of the status of one upload unpacking.
    """

    SUFFIX = ".unpack.json"

    def __init__(self, upload_id: str, user_id: int, name: str):
        self.path = self.path_for(upload_id)
        self.base: Dict[str, Any] = {"user_id": user_id, "name": name}
        self._last_write = 0.0
        self._last_state: Optional[str] = None

    @classmethod
    def path_for(cls, upload_id: str) -> Path:
        if not _UPLOAD_ID_RE.match(upload_id):
            raise ValueError("Invalid upload id")
        return Path(get_tus_files_dir(), upload_id + cls.SUFFIX)

    def update(self, fields: Dict[str, Any]) -> None:
        """
        Write the status, at most every MIN_STATUS_INTERVAL seconds unless the state changes. Never raises.
        """
        state = fields.get("state")
        now = time.monotonic()
        if state == self._last_state and now - self._last_write < MIN_STATUS_INTERVAL:
            return
        data = dict(self.base)
        data.update(fields)
        data["updated"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        try:
            self._write_atomic(data)
        except Exception as e:
            logger.error("Could not write unpack status %s: %s", self.path, e)
            return
        self._last_write = now
        self._last_state = state

    def _write_atomic(self, data: Dict[str, Any]) -> None:
        # Readers in other processes see the previous version or this one, never a partial file
        fd, tmp_name = tempfile.mkstemp(
            dir=self.path.parent, prefix=self.path.name, suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w") as fout:
                json.dump(data, fout)
            os.replace(tmp_name, self.path)
        except Exception:
            Path(tmp_name).unlink(missing_ok=True)
            raise

    @classmethod
    def read(cls, upload_id: str) -> Optional[Dict[str, Any]]:
        """The last written status, or None if unknown"""
        try:
            path = cls.path_for(upload_id)
            return json.loads(path.read_text())
        except (ValueError, OSError):
            return None


class Unpacker(object):
    """
    Handles unpacking of uploaded archives (zip, tar, gz) into user directories,
    checking limits, filtering entries, and reporting progress and errors.
    """

    ACCEPTED_MIME_TYPES: Set[str] = set(DEFAULT_MIMETYPES)
    ARCHIVE_EXTENSIONS: Set[str] = {an_ext.lower() for an_ext in DEFAULT_ARCHIVES}

    def __init__(
        self,
        root_path: Path,
        user_id: UserIDT,
        list_errors: Dict[str, str],
        registry_dir: Path,
    ):
        self.user_id = user_id
        self._root_path = root_path
        self.list_errors: Dict[str, str] = list_errors
        self.compressed_origin: Optional[Path] = None
        # Where unpackings in progress are registered, to clean up after a restart
        self.registry_dir = registry_dir
        # The TUS upload being unpacked, if any
        self.upload_id: Optional[str] = None
        # Limits of one upload once unpacked, nested archives included
        config = Config()
        self.max_unpacked_size = config.get_max_unpacked_size()
        self.max_unpack_depth = config.get_max_unpack_depth()
        self.max_unpack_entries = config.get_max_unpack_entries()
        self.min_free_disk_ratio, self.min_free_disk_bytes = (
            config.get_unpack_min_free_disk()
        )
        self._reset_unpack_budget()
        # Optional, called with the unpack status as it changes, see _status
        self.status_reporter: Optional[Callable[[Dict[str, Any]], None]] = None
        self._status_fields: Dict[str, Any] = {}

    @staticmethod
    def _inspect_entries(
        entries: Iterable[Tuple[str, int, bool]],
    ) -> Tuple[int, int, Optional[str]]:
        """
        Count the entries, sum their declared sizes, and find their unique root
        directory if all entries live under a single top-level folder.
        """
        nb_entries = 0
        declared_size = 0
        root: Optional[str] = None
        several_roots = False
        for raw_name, size, is_dir in entries:
            nb_entries += 1
            declared_size += size
            if not several_roots:
                name = raw_name.removeprefix("./")
                if not name:
                    continue
                top, sep, _ = name.partition("/")
                if (
                    not top
                    or top == "__MACOSX"
                    or top == ".DS_Store"
                    or top.startswith("._")
                ):
                    continue
                if not sep and not is_dir:
                    several_roots = True  # File at root level
                elif root is None:
                    root = top
                elif top != root:
                    several_roots = True
        return nb_entries, declared_size, None if several_roots else root

    def extract_archive(
        self, archive: FilteredZipFile | FilteredTarFile, filepath: str, path: Path
    ) -> None:
        """
        Extract contents from an archive (zip or tar) into the target directory,
        handling subfolder placement, recursive decompression of nested archives,
        and filtering out unaccepted file formats.

        :param archive: An open FilteredZipFile or FilteredTarFile archive instance.
        :param filepath: Full path of the archive file.
        :param path: Target directory Path where archive contents are to be extracted.
        """
        # Retrieve member count, declared size and unique root folder in a single pass
        nb_entries, declared_size, unique_root = self._inspect_entries(
            archive.scan_entries()
        )

        if nb_entries == 0:
            raise EmptyArchiveException()

        # Check limits from what the archive declares, before writing anything
        self._consume_unpack_budget(nb_entries, declared_size, path)
        if self._unpack_depth == 1:
            self._status(bytes_declared=declared_size)

        # The archive's own name, without its (last) extension, e.g. "inner" for sub/inner.zip
        archive_path = Path(filepath)
        own_name = archive_path.stem
        # Extract next to the archive, into a folder with its name unless all entries
        # are already in such a folder. So nothing goes outside that folder.
        if own_name == "temp" and archive_path.parent == path:
            pass  # Zipfile sent by client, its content goes directly into path
        elif unique_root == own_name:
            path = archive_path.parent  # Already wrapped
        else:
            path = archive_path.parent / own_name

        # Extract all files and directories into the target path.
        # Each entry written is reported, at every depth: progress is reported there, and
        # what depends on the entry's format is decided there (keep, refuse, or unpack later).
        embedded: List[Tuple[Path, ArchiveKind]] = []
        archive.on_new_entry = partial(self._on_new_entry, embedded)
        if isinstance(archive, FilteredZipFile):
            # Declared totals were charged above. Charge anything the stream actually
            # contains beyond them, so metadata that lies cannot bypass the limits.
            budget = _StreamBudget(self, nb_entries, declared_size, path)
            archive.extractall(path.as_posix(), budget)
        else:
            # No absolute paths, no escape out of path, no links outside, no devices
            archive.extractall(path.as_posix(), filter="data")

        # Unpack nested archives collected during extraction
        for compressed_path, kind in embedded:
            if not compressed_path.exists():
                continue
            try:
                self._dispatch_nested(compressed_path, path, kind=kind)
            except EmptyArchiveException:
                # Nothing to keep from it, and it was removed. Not worth failing the whole upload.
                logger.info("Empty nested archive '%s' removed", compressed_path)

    def _on_new_entry(
        self,
        embedded: List[Tuple[Path, ArchiveKind]],
        path: Path,
        header: bytes,
        is_file: bool,
    ) -> None:
        """
        One entry written by an archive: report progress, then decide what to do with it
        from its format, i.e. keep it, refuse it (removed), or unpack it later as a nested
        archive.
        """
        self._entry_done()
        if not is_file:
            return
        try:
            classification = self.classify_file(path, header)
        except Exception:
            path.unlink(missing_ok=True)
            raise
        if classification is None:
            path.unlink(missing_ok=True)
            logger.info("NOT EXTRACTED '%s' ", str(path))
        elif classification != "accepted":
            embedded.append((path, classification))

    @staticmethod
    def _mime_from_header(head: bytes) -> Optional[str]:
        """Fast mime type from first 512 bytes"""
        if not head:
            return None

        # Images
        if head.startswith(b"\xff\xd8\xff"):
            return "image/jpeg"
        if head.startswith(b"\x89PNG\r\n\x1a\n"):
            return "image/png"
        if head.startswith((b"GIF87a", b"GIF89a")):
            return "image/gif"
        if head.startswith((b"II*\x00", b"MM\x00*")):
            return "image/tiff"
        if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
            return "image/webp"
        if head.startswith(b"BM"):
            return "image/bmp"

        # Archives / compressed
        if head.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
            return "application/zip"
        if head.startswith(b"\x1f\x8b"):
            return "application/gzip"
        if head.startswith(b"BZh"):
            return "application/x-bzip2"
        if head.startswith(b"\xfd7zXZ\x00"):
            return "application/x-xz"

        # Fallback to magic_rs on the already-read 512-byte buffer (no file re-open)
        try:
            return from_bytes(head).mime_type()
        except Exception:
            return None

    @classmethod
    def classify_file(
        cls, filepath: Path, header: Optional[bytes] = None
    ) -> MemberClassification:
        """
        Classify a newly extracted regular file, from its first bytes when enough:
        - Returns 'zip', 'tar', or 'gz' if it is a nested archive to unpack.
        - Returns 'accepted' if it is an accepted non-archive file.
        - Returns None if the file format is refused and should be deleted.
        """
        name = filepath.name.lower()
        parts = name.rsplit(".", 2)
        ext = parts[-1] if len(parts) >= 2 else ""

        if filepath.name.startswith("export__TEK_") and filepath.name.endswith(
            "tar.zst"
        ):  # Tech export archive
            return "accepted"

        if ext in TEXT_EXTENSIONS:
            return "accepted"

        if header is None:
            try:
                with open(filepath, "rb") as f:
                    header = f.read(512)
            except OSError:
                return None

        archive_ext = bool(ext) and (
            ext in cls.ARCHIVE_EXTENSIONS
            or (len(parts) == 3 and f"{parts[1]}.{ext}" in cls.ARCHIVE_EXTENSIONS)
        )
        mime_type = cls._mime_from_header(header)
        if archive_ext and (
            mime_type in ARCHIVE_MIME_TYPES
            or mime_type is None  # Empty tars have no signature
        ):
            # A compressed member is for unpacking, not to be kept as a file
            kind = cls.detect_archive_type(filepath, header=header)
            if kind is not None:
                return kind

        # Binary type known from the header: settled, no need to look further
        return "accepted" if mime_type in cls.ACCEPTED_MIME_TYPES else None

    @staticmethod
    def _error_context(
        input_path: Path,
        archive: Optional[Union[FilteredZipFile, FilteredTarFile]] = None,
    ) -> str:
        if archive is not None and archive.current_entry:
            return f"{input_path} (entry: {archive.current_entry})"
        return str(input_path)

    def unpack_zip(self, input_path: Path, path: Path) -> None:
        archive: Optional[FilteredZipFile] = None
        try:
            with FilteredZipFile(
                input_path,
                "r",
                allowZip64=True,
            ) as archive:
                self.extract_archive(archive, str(input_path), path)
        except Exception as e:
            _unpack_exception_throw(e, self._error_context(input_path, archive))
        finally:
            input_path.unlink(missing_ok=True)

    def unpack_tar(self, input_path: Path, path: Path) -> None:
        archive: Optional[FilteredTarFile] = None
        try:
            with FilteredTarFile.open(
                input_path,
                "r|*",
                bufsize=BUFFER_SIZE,
            ) as archive:
                self.extract_archive(archive, str(input_path), path)
        except Exception as e:
            _unpack_exception_throw(e, self._error_context(input_path, archive))
        finally:
            input_path.unlink(missing_ok=True)

    def unpack_gz(self, input_path: Path, path: Path) -> None:
        decompressed_path = input_path.with_suffix("")
        try:
            # Size is unknown in advance, check limits while decompressing
            self._consume_unpack_budget(1, 0, path)
            with gzip.open(input_path, "rb") as f_in, open(
                decompressed_path, "wb"
            ) as f_out:
                while True:
                    chunk = f_in.read(BUFFER_SIZE)
                    if not chunk:
                        break
                    self._consume_unpack_budget(0, len(chunk), path)
                    f_out.write(chunk)
            self._entry_done()
            self._dispatch_nested(path / decompressed_path.name, path)
        except Exception as e:
            if decompressed_path.exists():
                decompressed_path.unlink()
            _unpack_exception_throw(e, self._error_context(input_path))
        finally:
            input_path.unlink(missing_ok=True)

    def _reset_unpack_budget(self) -> None:
        self._unpacked_size = 0
        self._unpacked_entries = 0
        self._entries_done = 0
        self._unpack_depth = 0
        self._bytes_since_last_disk_check = 0

    @contextlib.contextmanager
    def _one_level_deeper(self) -> Generator[None, None, None]:
        self._unpack_depth += 1
        try:
            # A 0 limit means no check
            if 0 < self.max_unpack_depth < self._unpack_depth:
                raise UnprocessableEntityException(
                    "%s (max. %d levels)"
                    % (DETAIL_UNPACK_TOO_DEEP, self.max_unpack_depth)
                )
            yield
        finally:
            self._unpack_depth -= 1

    def _consume_unpack_budget(self, nb_entries: int, size: int, where: Path) -> None:
        """
        Account for nb_entries / size bytes about to be written in where, raise if over a limit.
        """
        # A 0 limit means no check
        self._unpacked_entries += nb_entries
        if 0 < self.max_unpack_entries < self._unpacked_entries:
            raise UnprocessableEntityException(
                "%s (max. %d)"
                % (DETAIL_UNPACK_TOO_MANY_ENTRIES, self.max_unpack_entries)
            )
        self._unpacked_size += size
        self._status(
            files_done=self._unpacked_entries,
            bytes_done=self._unpacked_size,
            entries_total=self._unpacked_entries,
            entries_done=self._entries_done,
            percent=self._entries_progress(),
        )
        if 0 < self.max_unpacked_size < self._unpacked_size:
            raise UnprocessableEntityException(
                "%s (max. %d bytes)" % (DETAIL_UNPACK_TOO_LARGE, self.max_unpacked_size)
            )
        # A 0 margin means no check
        if size > 0 and (self.min_free_disk_ratio or self.min_free_disk_bytes):
            self._bytes_since_last_disk_check += size
            # Check on first allocation or when accumulated delta exceeds 32 MB
            if (
                self._bytes_since_last_disk_check >= 32 * 1024 * 1024
                or self._unpacked_size == size
            ):
                self._bytes_since_last_disk_check = 0
                usage = shutil.disk_usage(where)
                if self.min_free_disk_ratio is not None:
                    min_free = usage.total * self.min_free_disk_ratio
                else:
                    min_free = self.min_free_disk_bytes or 0
                if usage.free - size < min_free:
                    logger.error(
                        "Disk almost full, refusing to unpack %d bytes into %s",
                        size,
                        where,
                    )
                    raise InsufficientStorageException(DETAIL_UNPACK_NO_DISK_SPACE)

    @staticmethod
    def _new_staging_dir(parent: Path, archive: Path) -> Path:
        """
        Create a new, private, staging directory for unpacking archive into parent.
        Its name starts with PROGRESS_PREFIX so that the user sees the extraction in progress.
        """
        name = archive.name
        stem = name.rsplit(".", 1)[0] if "." in name else name
        base = PROGRESS_PREFIX + stem
        num = 1
        while True:
            candidate = parent / (base if num == 1 else "%s-%d" % (base, num))
            try:
                candidate.mkdir()
                return candidate
            except FileExistsError:
                num += 1

    @classmethod
    def _publish(cls, staging: Path, parent: Path) -> List[str]:
        """
        Move the content of the staging directory into parent, merged into what is
        already there: new entries are added, same-name ones replaced, others kept.
        All or nothing: each move is journaled before it is done, and undone on failure,
        here or by the sweep after a kill, see _undo. Return the published names.
        """
        published = sorted(staging.iterdir())  # Same order on any filesystem
        backup = _backup_of(staging)
        backup.mkdir()
        with open(backup / JOURNAL, "a") as journal:
            try:
                for an_entry in published:
                    cls._merge(an_entry, parent / an_entry.name, backup, journal)
            except Exception:
                cls._undo(backup / JOURNAL)
                raise
        (backup / JOURNAL).rename(backup / PUBLISHED)  # Done, nothing to undo from here
        shutil.rmtree(staging)
        shutil.rmtree(backup)  # What was replaced
        return sorted(an_entry.name for an_entry in published)

    @classmethod
    def _merge(cls, src: Path, dst: Path, backup: Path, journal: IO[str]) -> None:
        """
        Put src at dst, merging into an existing directory: new entries are added,
        same-name ones replaced, others kept. One rename when dst is absent.
        """
        if (
            src.is_dir()
            and not src.is_symlink()
            and dst.is_dir()
            and not dst.is_symlink()
        ):
            for a_child in sorted(src.iterdir()):
                cls._merge(a_child, dst / a_child.name, backup, journal)
            src.rmdir()
        else:
            cls._replace(src, dst, backup, journal)

    @classmethod
    def _replace(cls, src: Path, dst: Path, backup: Path, journal: IO[str]) -> None:
        """
        Put src at dst, moving whatever was at dst into backup first, e.g. a file where
        a directory comes. Merging only goes down existing directories, see _merge.
        """
        if dst.is_symlink() or dst.exists():
            cls._move(dst, backup / uuid.uuid4().hex, journal)
        cls._move(src, dst, journal)

    @staticmethod
    def _move(src: Path, dst: Path, journal: IO[str]) -> None:
        """A rename, journaled before it is done"""
        journal.write(json.dumps([str(src), str(dst)]) + "\n")
        journal.flush()
        os.fsync(journal.fileno())
        src.rename(dst)

    @staticmethod
    def _undo(journal_path: Path) -> None:
        """
        Undo the journaled moves, last first, skipping those not done or already undone.
        Best effort, raise at the end if one failed.
        """
        failed = False
        for a_line in reversed(journal_path.read_text().splitlines()):
            try:
                src, dst = map(Path, json.loads(a_line))
            except ValueError:
                continue  # Cut by a kill, so not done
            if not (dst.exists() or dst.is_symlink()):
                continue
            try:
                # A merged directory is removed once its last child moved
                src.parent.mkdir(parents=True, exist_ok=True)
                dst.rename(src)
            except OSError as e:
                logger.error("Could not undo the move of %s to %s: %s", src, dst, e)
                failed = True
        if failed:
            raise PartialPublishException()

    def unpack_failure(self, name: str, e: Exception) -> Tuple[int, str]:
        """
        The HTTP status code and the message, for the user, of e raised while unpacking
        the upload 'name'. The message has no server path, and no detail of server errors,
        which are in the logs.
        """
        if isinstance(e, BaseAppException):
            code, reason = e.status_code, e.message
            for a_root in (str(self._root_path.absolute()), str(self._root_path)):
                reason = reason.replace(a_root, "")
        else:
            code, reason = 500, "unexpected server error"
        if isinstance(e, FileTypeRefusedException):
            return code, "Upload of '%s' refused: %s" % (name, reason)
        if isinstance(e, PartialPublishException):
            message = "Extraction of '%s' failed, part of it may have been kept: %s"
            return code, message % (name, reason)
        return code, "Extraction of '%s' failed, nothing was kept: %s" % (name, reason)

    def _report_failure(self, parent: Path, archive_name: str, e: Exception) -> None:
        """
        Tell, in the status, why the upload produced nothing: the message, and dated as log.
        Never raises.
        """
        code, message = self.unpack_failure(archive_name, e)
        when = datetime.datetime.now(datetime.timezone.utc).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
        log = "%s UTC %s" % (when, message)
        logger.info("Unpack failure in %s: %s", parent, log)
        self._status(state="error", status_code=code, message=message, log=log)

    def _status(self, **fields: Any) -> None:
        """
        Merge fields into the unpack status, and tell the reporter if any. Only reports,
        never changes the unpacking. Never raises.
        """
        if self.status_reporter is None:
            return
        self._status_fields.update(fields)
        try:
            self.status_reporter(self._status_fields)
        except Exception as e:
            logger.error("Could not report unpack status: %s", e)

    def _entries_progress(self) -> int:
        # 100 only once published
        if not self._unpacked_entries:
            return 0
        return min(99, 100 * self._entries_done // self._unpacked_entries)

    def _entry_done(self) -> None:
        """One entry extracted. A nested archive opening can make the percent go down."""
        self._entries_done += 1
        self._status(
            entries_total=self._unpacked_entries,
            entries_done=self._entries_done,
            percent=self._entries_progress(),
        )

    @classmethod
    def detect_archive_type(
        cls, path: Path, header: Optional[bytes] = None
    ) -> Optional[ArchiveKind]:
        """
        Single-open, 512-byte magic-byte detection returning 'zip', 'tar', 'gz', or None.
        A recognized but truncated stream still gets its kind, so that reading it raises
        the proper corruption error instead of it being kept as a plain file.
        Accepts optional header bytes if the first 512 bytes have already been read.
        """
        try:
            head = header
            if not head:
                with open(path, "rb") as f:
                    head = f.read(512)
            if len(head) < 2:
                return None
            # Zip
            if head[:4] in (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"):
                return "zip"
            # Gzip (.gz, .tgz, .tar.gz): distinguish tar.gz from plain .gz
            if head[:2] == b"\x1f\x8b":
                try:
                    if tarfile.is_tarfile(path):
                        return "tar"
                except (EOFError, zlib.error, gzip.BadGzipFile):
                    # Truncated or corrupt: let the gunzip step report it as corrupt
                    return "gz"
                return "gz"
            # Bzip2 (always tar in EcoTaxa)
            if head[:3] == b"BZh":
                try:
                    return "tar" if tarfile.is_tarfile(path) else None
                except (EOFError, zlib.error, gzip.BadGzipFile):
                    # Truncated or corrupt: let the tar step report it as corrupt
                    return "tar"
            # XZ (always tar in EcoTaxa)
            if head[:6] == b"\xfd7zXZ\x00":
                try:
                    return "tar" if tarfile.is_tarfile(path) else None
                except (EOFError, zlib.error, gzip.BadGzipFile):
                    # Truncated or corrupt: let the tar step report it as corrupt
                    return "tar"
            # Uncompressed tar ('ustar' at offset 257)
            if len(head) >= 262 and head[257:262] == b"ustar":
                return "tar"
            # Fallback for edge cases (old V7 tar without 'ustar' or SFX zip)
            if zipfile.is_zipfile(path):
                return "zip"
            try:
                return "tar" if tarfile.is_tarfile(path) else None
            except (EOFError, zlib.error, gzip.BadGzipFile):
                return None
        except OSError:
            return None

    def dispatch_unpack(self, compressed_path: Path, to_path: Path) -> None:
        """
        Top-level unpacking of compressed_path, an uploaded file, into to_path.
        All or nothing for an archive: it is extracted, recursively, into a private
        staging directory, which content is moved into to_path only on success.
        On failure, the staging directory (archive and partial output) is removed.
        """
        archive_name = compressed_path.name
        self._reset_unpack_budget()
        self._status_fields = {}
        kind = self.classify_file(compressed_path)
        if kind is None:
            compressed_path.unlink(missing_ok=True)
            logger.info(
                "Top-level file format not accepted '%s' '%s' , user_id '%s'",
                str(to_path),
                str(compressed_path),
                str(self.user_id),
            )
            self.list_errors.update({"Not accepted": str(compressed_path)})
            e = FileTypeRefusedException()
            self._report_failure(to_path, archive_name, e)
            raise e
        elif kind == "accepted":
            self._status(
                state="done",
                name=archive_name,
                percent=100,
                result_paths=self._relative_paths(to_path, [archive_name]),
            )
            return
        else:
            # Archive
            self._status(state="unpacking", name=archive_name, percent=0)
            staging = self._new_staging_dir(to_path, compressed_path)
            # If this process dies meanwhile, the next one to start cleans up
            with registered(
                self.registry_dir,
                {
                    "staging": str(staging.absolute()),
                    "parent": str(to_path.absolute()),
                    "name": archive_name,
                    "user_id": self.user_id,
                    "upload_id": self.upload_id,
                },
            ):
                try:
                    try:
                        relative = compressed_path.relative_to(to_path)
                    except ValueError:
                        relative = Path(archive_name)
                    # Same relative position, so the same layout as without staging
                    staged_archive = staging / relative
                    staged_archive.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(compressed_path, staged_archive)
                    self._dispatch_nested(staged_archive, staging, kind=kind)
                    published = self._publish(staging, to_path)
                except Exception as e:
                    if isinstance(e, PartialPublishException):
                        # They hold what the extraction replaced, for a recovery
                        logger.error(
                            "Kept %s(~replaced), publish not undone during unpack",
                            staging,
                        )
                    else:
                        shutil.rmtree(staging, ignore_errors=True)
                        shutil.rmtree(_backup_of(staging), ignore_errors=True)
                    compressed_path.unlink(missing_ok=True)
                    self._report_failure(to_path, archive_name, e)
                    raise
            self._status(
                state="done",
                percent=100,
                result_paths=self._relative_paths(to_path, published),
            )

    def _relative_paths(self, parent: Path, names: List[str]) -> List[str]:
        """Paths of names in parent, relative to the user root, as My Files shows them"""
        ret = []
        for a_name in names:
            try:
                ret.append(
                    (parent / a_name)
                    .absolute()
                    .relative_to(self._root_path.absolute())
                    .as_posix()
                )
            except ValueError:
                ret.append(a_name)
        return ret

    @classmethod
    def is_compressed(cls, path: Path) -> bool:
        """Returns True if path is a compressed file, whatever its name"""
        return cls.detect_archive_type(path) is not None

    def _dispatch_nested(
        self,
        compressed_path: Path,
        to_path: Path,
        kind: MemberClassification = None,
    ) -> None:
        if kind is None:
            kind = self.classify_file(compressed_path)
        if kind in ("zip", "tar", "gz"):
            with self._one_level_deeper():
                getattr(self, f"unpack_{kind}")(compressed_path, to_path)
        elif kind is None:
            os.remove(compressed_path)
            logger.info(
                "Nested file format not accepted '%s' '%s' , user_id '%s'",
                str(to_path),
                str(compressed_path),
                str(self.user_id),
            )
            self.list_errors.update({"Not accepted": str(compressed_path)})
        logger.info(f"Unpack done for {compressed_path}->{to_path}")


@contextlib.contextmanager
def registered(
    registry_dir: Optional[Path], info: Dict[str, Any]
) -> Generator[None, None, None]:
    """
    Register, while in the block, an unpacking described by info (staging, parent, name,
    user_id, upload_id). Best effort: a registry problem never prevents the unpacking.
    """
    entry: Optional[Path] = None
    fd: Optional[int] = None
    if registry_dir is not None:
        tmp_name = None
        try:
            registry_dir.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(dir=registry_dir, suffix=TMP_SUFFIX)
            fcntl.flock(fd, fcntl.LOCK_EX)
            data = dict(info, pid=os.getpid())
            os.write(fd, json.dumps(data).encode("utf-8"))
            # Published locked and complete, the lock follows the inode
            entry = registry_dir / (uuid.uuid4().hex + SUFFIX)
            os.replace(tmp_name, entry)
            _LIVE.add(str(entry))
        except Exception as e:
            logger.error("Could not register unpacking %s: %s", info, e)
            try:
                if tmp_name is not None:
                    try:
                        Path(tmp_name).unlink(missing_ok=True)
                    except OSError:
                        pass
            finally:
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
            fd, entry = None, None
    try:
        yield
    finally:
        try:
            if entry is not None:
                try:
                    entry.unlink(missing_ok=True)
                except OSError as e:
                    logger.error("Could not unregister unpacking %s: %s", entry, e)
                finally:
                    _LIVE.discard(str(entry))
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError as e:
                    logger.error("Could not close unpack registry fd %s: %s", entry, e)


def active_stagings(registry_dir: Path) -> List[Path]:
    """
    The staging folders of the unpackings registered as in progress. Best effort: an
    unreadable entry, or one being written, is ignored.
    """
    ret: List[Path] = []
    try:
        entries = list(registry_dir.glob("*" + SUFFIX))
    except OSError:
        return ret
    for an_entry in entries:
        try:
            staging = json.loads(an_entry.read_text()).get("staging")
        except (OSError, ValueError, AttributeError):
            continue
        if staging:
            ret.append(Path(staging))
    return ret


def sweep_stale(registry_dir: Path, users_files_dir: Path) -> int:
    """
    Clean up after the unpackings of dead processes: remove their staging folder, tell the
    user in an error file and in the upload status. Return the number of entries cleaned.
    Never raises for one entry.
    """
    if not registry_dir.is_dir():
        return 0
    ret = 0
    for an_entry in sorted(registry_dir.iterdir()):
        if str(an_entry) in _LIVE:
            continue
        if an_entry.name.endswith(TMP_SUFFIX):
            try:
                if time.time() - an_entry.stat().st_mtime < TMP_GRACE:
                    continue
            except OSError:
                continue
        elif not an_entry.name.endswith(SUFFIX):
            continue
        try:
            if _sweep_one(an_entry, users_files_dir):
                ret += 1
        except Exception as e:
            logger.error("Could not sweep unpack entry %s: %s", an_entry, e)
    return ret


def _sweep_one(entry: Path, users_files_dir: Path) -> bool:
    try:
        fd = os.open(entry, os.O_RDWR)
    except FileNotFoundError:
        return False  # Done meanwhile
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False  # Live
        if not entry.exists():
            return False  # Done, or swept by another process, meanwhile
        if entry.name.endswith(TMP_SUFFIX):
            entry.unlink(missing_ok=True)
            return False
        try:
            info = json.loads(entry.read_text())
        except ValueError:
            info = None
        if isinstance(info, dict):
            _clean_up(info, users_files_dir)
        else:
            logger.error("Unreadable unpack entry %s, dropped", entry)
        entry.unlink(missing_ok=True)
        return True
    finally:
        os.close(fd)


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


def _clean_up(info: Dict[str, Any], users_files_dir: Path) -> None:
    """The unpacking described by info was interrupted, undo and report it"""
    name = str(info.get("name", "?"))
    staging = Path(str(info.get("staging", "")))
    logger.warning(
        "Unpacking of %s by process %s was interrupted", info, info.get("pid")
    )
    status: Dict[str, Any] = {"state": "error", "status_code": INTERRUPTED_STATUS_CODE}
    outcome: Optional[str] = "nothing was kept: " + DETAIL_UNPACK_INTERRUPTED
    # Never trust the path blindly
    if staging.name.startswith(PROGRESS_PREFIX) and _inside(staging, users_files_dir):
        backup = _backup_of(staging)
        try:
            if (backup / PUBLISHED).exists():
                status, outcome = {"state": "done", "percent": 100}, None
            elif (backup / JOURNAL).exists():
                Unpacker._undo(backup / JOURNAL)  # Killed while publishing
            shutil.rmtree(staging, ignore_errors=True)
            shutil.rmtree(backup, ignore_errors=True)
        except PartialPublishException:
            logger.error(
                "Kept %s(~replaced), publish not undone during stale cleanup", staging
            )
            outcome = "part of it may have been kept: " + DETAIL_UNPACK_PARTIAL
    else:
        logger.error("Not removing unexpected staging path %s", staging)
    if outcome is not None:
        message = "Extraction of '%s' failed, %s" % (name, outcome)
        when = datetime.datetime.now(datetime.timezone.utc)
        log = "%s UTC %s" % (when.strftime("%Y-%m-%d %H:%M:%S"), message)
        status.update(message=message, log=log)
    upload_id = info.get("upload_id")
    if upload_id:
        try:
            UnpackStatus(str(upload_id), int(info.get("user_id", -1)), name).update(
                status
            )
        except Exception as e:
            logger.error(
                "Could not set status of interrupted unpack %s: %s", upload_id, e
            )
