# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2021  Picheral, Colin, Irisson (UPMC-CNRS)
#
import os
import shutil
from pathlib import Path
from typing import Dict, List, Optional

from starlette.datastructures import UploadFile

from DB.User import UserIDT
from FS.CommonDir import CommonFolder, DirEntryT
from FS.Unpack import (
    PROGRESS_PREFIX,
    Unpacker,
    _log_exception_throw,
    active_stagings,
    sweep_stale,
)
from FS.Uploads import get_tus_files_dir
from helpers.AppConfig import Config
from helpers.CustomException import UnprocessableEntityException
from helpers.httpexception import (
    DETAIL_EXTRACTION_IN_PROGRESS,
    DETAIL_FILE_PROTECTED,
    DETAIL_IMPORT_IN_PROGRESS,
    DETAIL_NOTHING_DONE,
)

BUFFER_SIZE = 1024 * 1024


class UserFilesDirectory(object):
    """
    Base directory for storing user files.
    """

    USER_DIR_PATTERN = "ecotaxa_user.%d"
    TRASH_DIRECTORY = "trash.%d"

    def __init__(self, user_id: UserIDT):
        config = Config()
        users_files_dir = config.get_users_files_dir()
        self.user_id = user_id
        self._root_path = Path(users_files_dir, self.USER_DIR_PATTERN % user_id)
        self.trash_directory = self.TRASH_DIRECTORY % user_id
        self.unpacker = Unpacker(
            root_path=self._root_path,
            user_id=user_id,
            list_errors={},
            registry_dir=get_unpack_registry_dir(),
        )

    async def add_file(self, name: str, path: Optional[str], stream: UploadFile) -> str:
        """
        Add the byte stream as the file with name 'name' into self.
        :param name: File name.
        :param path: The client-side full path of the file. For replicating a directory structure.
        :param stream: The byte stream with file content.
        """
        base_path: Path = self._root_path
        self.ensure_exists(base_path)
        if path is not None:
            assert path.endswith(name)
            self._not_importing_throw(path[: -len(name)], around=True)
            base_path /= path[: -len(name)]
            self.ensure_exists(base_path)
        source_path = base_path.absolute().joinpath(name.lstrip(os.path.sep))
        # Copy data from the stream into source_path
        with open(source_path, "wb") as file:
            buff = await stream.read(BUFFER_SIZE)
            while len(buff) != 0:
                file.write(buff)  # type: ignore # Mypy is unaware of async read result
                buff = await stream.read(BUFFER_SIZE)
        compressed_path = base_path.absolute() / name.lstrip(os.path.sep)
        self.unpacker.compressed_origin = compressed_path
        self.unpacker.dispatch_unpack(compressed_path, base_path.absolute())
        return str(source_path)

    def list(self, sub_path: str) -> List[DirEntryT]:
        """
        Only list the known (with tags) directory.
        """
        # Leading / implies root directory
        self.ensure_exists(self._root_path)
        sub_path = sub_path.lstrip(os.path.sep)
        ret: List[DirEntryT] = []
        path: Path = self._root_path.joinpath(sub_path)

        CommonFolder.list_dir_into(path, ret)
        return ret

    def _is_trash_dir_throw(self, path: str):
        if self._is_trash_dir(path):
            raise UnprocessableEntityException(DETAIL_FILE_PROTECTED)

    def _is_trash_dir(self, path: str) -> bool:
        return self._root_path.joinpath(
            path.lstrip(os.path.sep)
        ) == self._root_path.joinpath(self.trash_directory)

    def resolve_path(self, rel_path: str) -> Path:
        root = self._root_path.resolve()
        rel = rel_path.lstrip(os.path.sep)
        if not rel:
            raise UnprocessableEntityException("Empty path")
        candidate = (root / rel).resolve()
        if candidate == root or root not in candidate.parents:
            raise UnprocessableEntityException("Invalid path")
        return candidate

    def has_extraction_in_progress(self, path: str) -> bool:
        """
        Whether the folder at path holds, at any depth, an archive extraction registered
        as in progress, or whether the file at path lies inside an active extraction
        staging folder. From the registry, not a walk of the folder which can be big.
        """
        abs_path: Path = self._root_path.joinpath(path.lstrip(os.path.sep)).absolute()
        if abs_path.is_symlink():
            return False
        stagings = active_stagings(get_unpack_registry_dir())
        if abs_path.is_dir():
            return any(
                a_staging == abs_path or abs_path in a_staging.parents
                for a_staging in stagings
            )
        return any(a_staging in abs_path.parents for a_staging in stagings)

    def is_importing(
        self, path: str, around: bool = False, but_job: Optional[int] = None
    ) -> bool:
        """
        Whether path is, or is inside, a folder an import job reads from.
        With around, also whether path holds such a folder.
        """
        abs_path = self._root_path.joinpath(path.lstrip(os.path.sep)).absolute()
        return any(
            a_lock == abs_path
            or a_lock in abs_path.parents
            or (around and abs_path in a_lock.parents)
            for a_job, a_lock in import_locks().items()
            if a_job != but_job
        )

    def _not_importing_throw(self, path: str, around: bool = False) -> None:
        if self.is_importing(path, around):
            raise UnprocessableEntityException(DETAIL_IMPORT_IN_PROGRESS)

    def _no_extraction_inside_throw(self, path: str) -> None:
        """Moving or removing such a folder would take the extraction in progress away"""
        if self.has_extraction_in_progress(path):
            raise UnprocessableEntityException(DETAIL_EXTRACTION_IN_PROGRESS)

    def move(self, source_name: str, dest_name: str) -> str:
        self._is_trash_dir_throw(source_name)
        self._is_trash_dir_throw(dest_name)
        self._no_extraction_inside_throw(source_name)
        self._not_importing_throw(source_name, around=True)
        self._not_importing_throw(dest_name)
        source_path: Path = self._root_path.joinpath(source_name.lstrip(os.path.sep))
        dest_path: Path = self._root_path.joinpath(dest_name.lstrip(os.path.sep))
        self.ensure_exists(dest_path.parent)
        if dest_path.is_dir():
            if dest_path.joinpath(source_path.stem).exists():
                raise UnprocessableEntityException(DETAIL_NOTHING_DONE)
        elif dest_path.exists():
            # can't rename
            raise UnprocessableEntityException(DETAIL_NOTHING_DONE)
        try:
            shutil.move(str(source_path), dest_path)
        except Exception as e:
            _log_exception_throw(e, f"moving {source_path} to {dest_path}")
        return str(dest_path)

    def remove(self, path: str):
        if path == "*" or self._is_trash_dir(str(path)):
            if path == "*":
                pathtoremove = self._root_path
                path = ""
            else:
                pathtoremove = self._root_path.joinpath(path)
                path += os.path.sep
            for item in os.listdir(pathtoremove):
                if (
                    item.startswith(PROGRESS_PREFIX)
                    or self.has_extraction_in_progress(path + item)
                    or self.is_importing(path + item, around=True)
                ):
                    continue  # An extraction or import in progress stays where it is
                if (
                    pathtoremove.joinpath(item).is_file()
                    or item != self.trash_directory
                ):
                    self.remove(path + item)
            return
        self._is_trash_dir_throw(path)
        self._no_extraction_inside_throw(path)
        self._not_importing_throw(path, around=True)
        source_path: Path = self._root_path.joinpath(path.lstrip(os.path.sep))
        # send to trash if not in trash
        if not path.startswith(self.trash_directory + os.path.sep):
            # Same name already in trash: keep both, the new one under a free name.
            # Also no slow deletion of a big folder there.
            trash_path = self._free_trash_path(
                self._root_path.joinpath(self.trash_directory, path.lstrip(os.path.sep))
            )
            try:
                self.ensure_exists(self._root_path.joinpath(self.trash_directory))
                self.move(path, str(trash_path.relative_to(self._root_path)))
            except Exception as e:
                _log_exception_throw(e, f"trashing {path}")

        else:
            self._remove_definitely(source_path)

    @staticmethod
    def _free_trash_path(trash_path: Path) -> Path:
        """trash_path if free, else 'name (2)', 'name (3)'... in the same folder"""
        if not (trash_path.exists() or trash_path.is_symlink()):
            return trash_path
        stem, suffix = (
            (trash_path.name, "")
            if trash_path.is_dir()
            else (trash_path.stem, trash_path.suffix)
        )
        num = 2
        while True:
            candidate = trash_path.with_name("%s (%d)%s" % (stem, num, suffix))
            if not (candidate.exists() or candidate.is_symlink()):
                return candidate
            num += 1

    @staticmethod
    def _remove_definitely(source_path: Path):
        try:
            if source_path.is_dir():
                shutil.rmtree(source_path)
            else:
                os.remove(source_path)
        except Exception as e:
            _log_exception_throw(e, f"removing definitely {source_path}")

    def create(self, path: str) -> str:
        # Cannot create directly in trash
        self._is_trash_dir_throw(path[0 : len(self.trash_directory + os.path.sep)])
        self._not_importing_throw(path)
        source_path: Path = self._root_path.joinpath(path.lstrip(os.path.sep))
        if source_path.exists():
            raise UnprocessableEntityException(DETAIL_NOTHING_DONE)
        self.ensure_exists(source_path)
        return str(source_path)

    @staticmethod
    def ensure_exists(path: Path):
        if not path.exists():
            try:
                path.mkdir(parents=True)
            except FileExistsError:
                pass


def get_unpack_registry_dir() -> Path:
    """Where unpackings in progress are registered, shared by all server processes."""
    return Path(get_tus_files_dir(), ".unpacking")


def get_import_registry_dir() -> Path:
    """Where the folders read by import jobs are registered, one file per job."""
    return Path(get_tus_files_dir(), ".importing")


def lock_for_import(job_id: int, path: Path) -> None:
    """No change in path from My Files until unlock_for_import."""
    registry = get_import_registry_dir()
    registry.mkdir(parents=True, exist_ok=True)
    tmp = registry / f"{job_id}.tmp"
    tmp.write_text(str(path.absolute()))
    tmp.replace(registry / f"{job_id}.lock")


def unlock_for_import(job_id: int) -> None:
    (get_import_registry_dir() / f"{job_id}.lock").unlink(missing_ok=True)


def import_locks() -> Dict[int, Path]:
    """Locked folders per job id. Best effort: an unreadable entry is ignored."""
    ret = {}
    for an_entry in get_import_registry_dir().glob("*.lock"):
        try:
            ret[int(an_entry.stem)] = Path(an_entry.read_text())
        except (OSError, ValueError):
            pass
    return ret


def sweep_stale_unpacks() -> int:
    """Clean up after the unpackings of dead processes, see Unpack."""
    return sweep_stale(get_unpack_registry_dir(), Path(Config().get_users_files_dir()))
