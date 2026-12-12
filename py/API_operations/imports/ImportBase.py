# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2020  Picheral, Colin, Irisson (UPMC-CNRS)
#
import os
from abc import ABC
from typing import Union, Optional

from fastapi import HTTPException
from starlette import status

from API_models.imports import ImportReq, SimpleImportReq
from API_operations.helpers.JobService import JobServiceOnProjectBase, ArgsDict
from DB.User import UserIDT
from FS.CommonDir import CommonFolder
from FS.Unpack import PROGRESS_PREFIX, FilteredZipFile
from FS.UserFilesDir import UserFilesDirectory
from FS.Vault import Vault
from helpers.DynamicLogs import get_logger
from helpers.httpexception import (
    DETAIL_EXTRACTION_IN_PROGRESS,
    DETAIL_IMPORT_IN_PROGRESS,
)

logger = get_logger(__name__)


class ImportServiceBase(JobServiceOnProjectBase, ABC):
    """
    Common methods and data for import task steps.
    """

    req: Union[ImportReq, SimpleImportReq]
    from_myfiles: Optional[UserIDT] = None

    def __init__(self, prj_id: int, req: Union[ImportReq, SimpleImportReq]):
        super().__init__(prj_id)
        """ The project ID to import into """
        self.req = req
        # An archive is being unpacked there, content is incomplete
        if any(
            a_part.startswith(PROGRESS_PREFIX)
            for a_part in req.source_path.split(os.path.sep)
        ):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=DETAIL_EXTRACTION_IN_PROGRESS,
            )
        # From legacy code, vault and temptask are in src directory
        self.vault = Vault(self.config.vault_dir())

    def init_args(self, args: ArgsDict) -> ArgsDict:
        super().init_args(args)
        args["req"] = self.req.model_dump()
        return args

    def _no_extraction_inside_throw(self, owner_id: UserIDT) -> None:
        """
        Refuse an import from a My Files folder holding an archive extraction in progress:
        its partial content would be imported, and the folder, extraction included, trashed after.
        """
        if UserFilesDirectory(owner_id).has_extraction_in_progress(self.req.source_path):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=DETAIL_EXTRACTION_IN_PROGRESS,
            )
        # Nor from a folder another import reads
        if UserFilesDirectory(owner_id).is_importing(self.req.source_path, True):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=DETAIL_IMPORT_IN_PROGRESS,
            )

    def _extraction_inside_raise(self, owner_id: UserIDT) -> None:
        """
        In the job, an extraction may have started since the request.
        """
        if UserFilesDirectory(owner_id).has_extraction_in_progress(self.req.source_path):
            raise Exception(DETAIL_EXTRACTION_IN_PROGRESS)

    def unzip_if_needed(self, owner_id: UserIDT) -> str:
        """
        If a .zip was sent, unzip it. Otherwise, it is assumed that we point to an import directory.
        """
        self._extraction_inside_raise(owner_id)
        source_dir_or_zip = self.req.source_path
        my_files_source_dir = UserFilesDirectory(owner_id)._root_path.joinpath(
            source_dir_or_zip.lstrip(os.path.sep)
        )
        if my_files_source_dir.exists():
            self.from_myfiles = owner_id
            return str(my_files_source_dir)
        else:
            # prevent directory escape trick
            assert ".." not in source_dir_or_zip
            common_folder = self.config.common_folder()
            if common_folder is None:
                raise Exception("No common folder defined")
            source_dir_or_zip = CommonFolder(common_folder).path_to(source_dir_or_zip)
        if source_dir_or_zip.lower().endswith(".zip"):
            logger.info("SubTask : Unzip File into temporary folder")
            self.update_progress(1, "Unzip File into temporary folder")
            input_path = source_dir_or_zip
            assert self.job_id
            source_dir_or_zip = self.temp_for_jobs.unzipped_dir_for(self.job_id)
            with FilteredZipFile(input_path, "r") as z:
                z.extractall(source_dir_or_zip)
        return source_dir_or_zip

    def remove_source_path(self):
        if self.from_myfiles is None:
            return
        my_files_source_dir = UserFilesDirectory(self.from_myfiles)._root_path.joinpath(
            self.req.source_path.lstrip(os.path.sep)
        )
        assert ".." not in str(self.req.source_path), "Forbidden"
        folder = UserFilesDirectory(self.from_myfiles)
        if folder.has_extraction_in_progress(self.req.source_path):
            # Started during the import, the folder stays with its extraction
            logger.warning(
                "Kept source %s: archive extraction in progress inside",
                self.req.source_path,
            )
            return
        if my_files_source_dir.exists():
            folder.remove(self.req.source_path)
            logger.info("Moved to Trash: " + self.req.source_path)
