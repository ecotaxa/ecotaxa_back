# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2026  Picheral, Colin, Irisson (UPMC-CNRS)
import asyncio
import contextlib
import os
import shutil
from pathlib import Path
from typing import Callable, Dict, Any, Set, Optional

from fastapi import Depends, HTTPException, Request
from tuspyserver import create_tus_router
from tuspyserver.file import _validate_uid_within_dir
from tuspyserver.lock import acquire_upload_lock
from tuspyserver.storage.local import LocalFileStorage

from FS.Unpack import UnpackStatus, Unpacker, PROGRESS_PREFIX
from FS.Uploads import (
    claim_upload,
    get_tus_files_dir,
    get_tus_info_dir,
    release_claim,
)
from FS.UserFilesDir import UserFilesDirectory
from helpers.AppConfig import Config
from helpers.CustomException import BaseAppException, UnprocessableEntityException
from helpers.DynamicLogs import get_logger
from helpers.fastApiUtils import get_current_user
from helpers.httpexception import (
    DETAIL_UNKNOWN_ERROR,
    DETAIL_EXTRACTION_IN_PROGRESS,
    DETAIL_IMPORT_IN_PROGRESS,
)

TUS_PREFIX = "/user_files/upload"


logger = get_logger(__name__)

background_tasks: Set[asyncio.Task[Any]] = (
    set()
)  # MEM: Unbounded but low (1 or 2) in practice


async def tus_auth(
    request: Request, current_user: int = Depends(get_current_user)
) -> None:
    """
    TUS authentication dependency.
    It attaches the user id to the request state for further use in hooks.
    """
    logger.info("TUS auth: current_user=%s", current_user)
    request.state.current_user_id = current_user
    return None


async def _background_unpack(
    user_dir: UserFilesDirectory, file_path: Path, dest_dir: Path
) -> None:
    try:
        await asyncio.to_thread(
            user_dir.unpacker.dispatch_unpack,
            compressed_path=file_path,
            to_path=dest_dir,
        )
        logger.info("Done unpacking %s in background", file_path)
    except asyncio.CancelledError:
        # e.g. server shutdown. The unpacking thread itself cannot be stopped.
        logger.warning(
            "Unpacking %s in background was cancelled, thread may continue", file_path
        )
        raise
    except Exception as e:
        logger.error(
            "Error unpacking %s in background: %s", file_path, str(e), exc_info=True
        )
        raise


def _forget_task(task: asyncio.Task[None]) -> None:
    background_tasks.discard(task)
    if not task.cancelled():
        # Mark the exception, if any, as retrieved: it was logged by _background_unpack,
        # and after the sync wait nobody awaits the task.
        task.exception()


async def _start_unpack(
    user_dir: UserFilesDirectory,
    tus_path: Path,
    dest_path: Path,
    dest_dir: Path,
    name: str,
    user_id: int = -1,
) -> asyncio.Task[None]:
    """
    Start unpacking dest_path into dest_dir in background, and wait a bit for it.
    The status, for polling, is keyed by the TUS upload id, i.e. tus_path name.
    A failure during the wait is raised.
    """
    user_dir.unpacker.upload_id = tus_path.name
    status = _new_status(tus_path.name, user_id, name)
    if status is not None:
        # Before the task, so a poll right after the last PATCH finds it
        status.update({"state": "unpacking", "percent": 0})
        user_dir.unpacker.status_reporter = status.update
    task = asyncio.create_task(
        _background_unpack(user_dir, dest_path, dest_dir),
        name=f"unpack_{name}",
    )
    background_tasks.add(task)
    task.add_done_callback(_forget_task)
    logger.info("TUS file upload complete: uncompressing into %s ", dest_dir)
    try:
        # Shield: on timeout, wait_for cancels only the shield, the unpack goes on
        await asyncio.wait_for(
            asyncio.shield(task), timeout=Config().get_unpack_sync_wait()
        )
        logger.info("TUS file upload unpack done into %s ", dest_dir)
    except TimeoutError:
        logger.info("TUS file upload unpack CONTINUES into %s ", dest_dir)
    return task


def _new_status(upload_id: str, user_id: int, name: str) -> Optional[UnpackStatus]:
    """Best effort, a status problem must not prevent the unpacking"""
    try:
        return UnpackStatus(upload_id, user_id, name)
    except Exception as e:
        logger.error("No unpack status for %s: %s", upload_id, e)
        return None


async def on_tus_upload_complete(
    file_path: str, metadata: Dict[str, Any], current_user_id: int
) -> None:
    """
    Treat the uploaded file so it ends up in the user's files directory.
    """
    logger.info(
        "TUS on_tus_upload_complete: file_path=%s, user=%s, metadata=%s",
        file_path,
        current_user_id,
        metadata,
    )
    # e.g. /mnt/tus_uploads/fd8d989adda14069ba8495a71af1d6b8
    tus_path = Path(file_path)
    original_name = metadata.get("filename")
    if original_name is None:
        original_name = tus_path.name  # Hum, unlikely
    else:
        # Ensure no directory traversal
        original_name = os.path.basename(original_name)
    claim = claim_upload(tus_path.name)
    if claim is None:
        # tuspyserver called the hook again for an empty PATCH at the final offset
        logger.info(
            "TUS upload %s was already treated, ignoring a duplicate completion",
            tus_path.name,
        )
        return
    user_dir: Optional[UserFilesDirectory] = None
    try:

        user_dir = UserFilesDirectory(current_user_id)
        dest_dir = destination_directory(user_dir, metadata.get("path"))
        dest_path = dest_dir / original_name

        if Unpacker.is_compressed(tus_path):
            # Link destination, we have the upload from 2 inodes now.
            try:
                os.link(tus_path, dest_path)
            except FileExistsError:
                # Already there
                if dest_path.is_dir():
                    raise UnprocessableEntityException(
                        "A folder named '%s' is already there" % original_name
                    )
                dest_path.unlink(missing_ok=True)
                os.link(tus_path, dest_path)
            await _start_unpack(
                user_dir,
                tus_path,
                dest_path,
                dest_dir.absolute(),
                original_name,
                current_user_id,
            )
        else:
            # Plain uncompressed file case, should not happen with EcoTaxa client which always sends a zip
            stem = Path(original_name).stem
            suffix = Path(original_name).suffix
            counter = 1
            while dest_path.is_dir():
                logger.warning(
                    "Destination %s is a directory, appending suffix to filename",
                    dest_path,
                )
                new_name = f"{stem}_{counter}{suffix}"
                dest_path = dest_dir / new_name
                counter += 1
            if dest_path.exists():  # Always a file due to above
                logger.info(
                    "Destination file %s already exists, overwriting", dest_path
                )
            shutil.move(tus_path, str(dest_path))
            # Keep policy to exclude unwanted files, on the moved file, in its directory.
            # The client may be gone, so report a refusal to the user in the status too.
            status = _new_status(tus_path.name, current_user_id, dest_path.name)
            if status is not None:
                user_dir.unpacker.status_reporter = status.update
            user_dir.unpacker.dispatch_unpack(dest_path, dest_dir)
            logger.info(
                "TUS file upload complete: moved %s to %s", file_path, dest_path
            )
    except Exception as e:
        # Allow a retry, the upload was not (or not fully) treated
        release_claim(claim)
        # tuspyserver lets it through, so it is the response to the last PATCH
        logger.error(
            "Error in on_tus_upload_complete: %s",
            str(e),
            exc_info=not isinstance(e, BaseAppException),
        )
        raise _upload_failure(
            user_dir, tus_path.name, current_user_id, original_name, e
        )


def _upload_failure(
    user_dir: Optional[UserFilesDirectory],
    upload_id: str,
    user_id: int,
    name: str,
    e: Exception,
) -> HTTPException:
    """
    The HTTP error for e, raised while treating the upload. Unless the unpacking already did,
    record it in the upload status, for polling.
    """
    if user_dir is not None:
        code, message = user_dir.unpacker.unpack_failure(name, e)
    elif isinstance(e, BaseAppException):
        code, message = e.status_code, e.message
    else:
        code, message = 500, DETAIL_UNKNOWN_ERROR
    previous = UnpackStatus.read(upload_id)
    if previous is not None and previous.get("state") == "error":
        # Recorded by the unpacking, same answer
        code = previous.get("status_code", code)
        message = previous.get("message", message)
    else:
        status = _new_status(upload_id, user_id, name)
        if status is not None:
            status.update({"state": "error", "status_code": code, "message": message})
    return HTTPException(status_code=code, detail=message)


def destination_directory(
    user_dir: UserFilesDirectory, client_path: Optional[str]
) -> Path:
    dest_dir = user_dir._root_path

    # Metadata may carry the client-side destination sub-path, e.g.
    # "some/sub/dir/<filename>" (see js-dirtozip.js sendZipFile).
    # It mirrors what UserFilesDirectory.add_file() does for the non-TUS
    # upload path: strip the trailing filename to get the target dir.
    if client_path is not None:
        client_dir = os.path.dirname(client_path)
        client_dir = client_dir.lstrip(os.path.sep)
        parts = [p for p in Path(client_dir).parts if p not in (".", "")]
        if ".." in parts:
            logger.warning(
                "TUS upload rejected path traversal attempt: %s", client_path
            )
        elif any(a_part.startswith(PROGRESS_PREFIX) for a_part in parts):
            # Not into an archive extraction in progress, its content is not final
            raise UnprocessableEntityException(DETAIL_EXTRACTION_IN_PROGRESS)
        elif parts:
            dest_dir = dest_dir.joinpath(*parts)
    # The archive content could land in a folder being imported
    user_dir._not_importing_throw(str(dest_dir.relative_to(user_dir._root_path)), True)
    user_dir.ensure_exists(dest_dir)
    return dest_dir


async def get_pre_create_handler(
    request: Request,
) -> Callable[[Dict[str, Any], Dict[str, Any]], None]:
    """
    Dependency that returns the check done before any byte is sent: not into a folder being imported.
    """
    current_user_id = getattr(request.state, "current_user_id", None)

    def check(metadata: Dict[str, Any], _info: Dict[str, Any]) -> None:
        client_path = metadata.get("path")
        if (
            current_user_id is not None
            and client_path
            and UserFilesDirectory(current_user_id).is_importing(
                os.path.dirname(client_path), around=True
            )
        ):
            raise HTTPException(status_code=422, detail=DETAIL_IMPORT_IN_PROGRESS)

    return check


async def get_on_complete_handler(
    request: Request,
) -> Callable[[str, Dict[str, Any]], Any]:
    """
    Dependency that returns the completion handler with the current user id.
    """
    current_user_id = getattr(request.state, "current_user_id", None)
    if current_user_id is None:
        # This should not happen if tus_auth was called
        logger.error(
            "current_user_id not found in request state in get_on_complete_handler"
        )
        return lambda *_: None

    return lambda file_path, metadata: on_tus_upload_complete(
        file_path, metadata, current_user_id
    )


class SplitLocalFileStorage(LocalFileStorage):
    """
    Hybrid TUS Storage implementing tuspyserver.storage.TusStorage interface.
    - Metadata (.info) and locks -> Local /tmp directory (OverlayFS)
    - Heavy payload data files   -> GPFS / NFS mount / ordinary FS
    """

    MAX_PENDING_BYTES = 4 * 1024 * 1024  # 4 MiB cap per in-flight upload buffer

    def __init__(self, files_dir: str, info_dir: str):
        super().__init__(files_dir)
        self.info_dir = info_dir
        Path(info_dir).mkdir(parents=True, exist_ok=True)
        self.locks_dir = os.path.join(self.info_dir, ".locks")
        Path(self.locks_dir).mkdir(parents=True, exist_ok=True)

    def _info_path(self, uid: str) -> str:
        """Redirects .info metadata files to the local container filesystem."""
        _validate_uid_within_dir(self.info_dir, uid)
        return os.path.join(self.info_dir, f"{uid}.info")

    async def append(self, uid: str, chunk: bytes) -> None:
        buf = self._pending[uid]
        buf.extend(chunk)
        if len(buf) >= self.MAX_PENDING_BYTES:
            await self.flush(uid)

    @contextlib.asynccontextmanager
    async def lock(self, uid: str):  # type: ignore
        """Advisory file lock, shared with any other process using this dir."""
        path = self._path(uid)
        cm = acquire_upload_lock(path, locks_dir=self.locks_dir, blocking=True)
        enter_task = asyncio.ensure_future(asyncio.to_thread(cm.__enter__))
        entered = False
        try:
            await asyncio.shield(enter_task)
            entered = True
            yield
        except BaseException:
            if not entered:

                def _cleanup_on_cancel(fut: asyncio.Future[Any]) -> None:
                    if not fut.cancelled() and fut.exception() is None:
                        try:
                            cm.__exit__(None, None, None)
                        except Exception:
                            logger.warning(
                                "Error releasing cancelled lock for %s",
                                uid,
                                exc_info=True,
                            )

                enter_task.add_done_callback(_cleanup_on_cancel)
            raise
        finally:
            self._pending.pop(uid, None)
            if entered:
                await asyncio.shield(asyncio.to_thread(cm.__exit__, None, None, None))


hybrid_storage = SplitLocalFileStorage(
    files_dir=get_tus_files_dir(),
    info_dir=get_tus_info_dir(),
)


def create_big_files_router():
    """
    Create the TUS router for big files.
    """
    return create_tus_router(
        prefix=TUS_PREFIX,
        storage=hybrid_storage,
        max_size=Config().get_max_upload_size(),  # Same as client
        auth=tus_auth,
        pre_create_dep=get_pre_create_handler,
        upload_complete_dep=get_on_complete_handler,
        tags=["MyFiles"],
    )
