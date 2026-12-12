# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2020  Picheral, Colin, Irisson (UPMC-CNRS)
#
import os
import re
import signal
import time
from pathlib import Path
from typing import Tuple, List, Any, Dict, Optional

from BG_operations.JobsManager import JobsManager
from BO.Job import JobBO
from BO.Rights import RightsBO, NOT_FOUND, NOT_AUTHORIZED
from DB.Job import JobIDT, DBJobStateEnum, Job
from DB.User import Role, User, UserIDT
from FS.TempDirForTasks import TempDirForTasks
from FS.UserFilesDir import unlock_for_import
from ..Prediction import PredictForProject
from ..helpers.JobService import JobServiceBase
from ..helpers.Service import Service


class JobCRUDService(Service):
    """
    Basic query API operations on Jobs.
    They share temporary space with historical jobs AKA tasks.
    """

    def list(
        self,
        current_user_id: UserIDT,
        admin_mode: bool,
        job_type: Optional[str] = None,
        job_status: Optional[DBJobStateEnum] = None,
    ) -> List[JobBO]:
        """
        List jobs, if administrator mode then list all of them (for monitoring) else only return the jobs
        owned by caller.
        """
        # current_user = self.ro_session.get(User,current_user_id)
        current_user: User = RightsBO.get_user_throw(self.ro_session, current_user_id)
        # assert current_user is not None
        assert not admin_mode or (
            admin_mode and current_user.has_role(Role.APP_ADMINISTRATOR)
        ), NOT_AUTHORIZED
        qry = self.ro_session.query(Job).filter(Job.id > 0)
        if not admin_mode:
            qry = qry.filter(Job.owner_id == current_user_id)
        if job_type:
            qry = qry.filter(Job.type == job_type)
        if job_status:
            qry = qry.filter(Job.state == job_status)
        ret = [JobBO(a_job) for a_job in qry]
        return ret

    def unfinished_predictions_count(
        self, current_user_id: UserIDT, project_id: int
    ) -> int:
        """
        Return the number of unfinished Prediction jobs targeting the given project.
        """
        # Any authenticated user is allowed, no project-level rights are checked.
        RightsBO.get_user_throw(self.ro_session, current_user_id)
        return len(
            JobBO.find_jobs(
                self.ro_session,
                job_type=PredictForProject.JOB_TYPE,
                proj_id=project_id,
            )
        )

    def query(self, current_user_id: UserIDT, job_id: JobIDT) -> JobBO:
        """
        Return a single job BO by its id. Users/admin can query archived job if they know how.
        """
        # Sanity & security checks
        job = self.ro_session.get(Job, job_id)
        assert job is not None, NOT_FOUND
        # current_user = self.ro_session.get(User,current_user_id)
        current_user: User = RightsBO.get_user_throw(self.ro_session, current_user_id)
        # assert current_user is not None
        assert (job.owner_id == current_user_id) or (
            current_user.has_role(Role.APP_ADMINISTRATOR)
        ), NOT_AUTHORIZED
        return JobBO(job)

    def _query_for_update(self, current_user_id: UserIDT, job_id: JobIDT) -> JobBO:
        """
        Return a single job BO, from DB, by its id.
        """
        # Sanity & security checks before acquiring the FOR UPDATE row lock
        ro_job = self.ro_session.get(Job, job_id)
        assert ro_job is not None, NOT_FOUND
        current_user: User = RightsBO.get_user_throw(self.ro_session, current_user_id)
        is_admin = current_user.has_role(Role.APP_ADMINISTRATOR)
        assert (ro_job.owner_id == current_user_id) or is_admin, NOT_AUTHORIZED

        try:
            job = JobBO.get_for_update(self.session, job_id)
        except ValueError:
            assert False, NOT_FOUND
        if not ((job.owner_id == current_user_id) or is_admin):
            self.session.rollback()
            job._session = None
            assert False, NOT_AUTHORIZED
        return job

    def get_file(
        self, current_user_id: UserIDT, job_id: JobIDT
    ) -> Tuple[Path, str, str]:
        """
        Return the file path, file name, and media type associated with this job.
        """
        # Sanity & security checks.
        job_bo = self.query(current_user_id, job_id)
        temp_for_job = TempDirForTasks(self.config.jobs_dir())
        temp_dir = temp_for_job.base_dir_for(job_id)
        # Get the job in its state...
        sce_class = JobServiceBase.find_jobservice_class_by_type(job_bo.type)
        assert sce_class is not None, "Found unknown job type %s for id %d" % (
            job_bo.type,
            job_id,
        )
        with JobsManager.instantiate(sce_class, job_bo) as sce:
            out_file_name = sce.PRODUCED_FILE_NAME
            assert out_file_name is not None
        # ...and the file in its temp directory
        out_file_path = temp_dir / out_file_name
        if out_file_name.endswith(".zip"):
            media_type = "application/zip"
        elif out_file_name.endswith(".tsv"):
            media_type = "text/tab-separated-values"
        elif out_file_name.endswith(".tar.zst"):
            media_type = "application/zstd"
        else:
            media_type = "unknown"
        return out_file_path, out_file_name, media_type

    def get_log_path(self, current_user_id: UserIDT, job_id: JobIDT) -> Path:
        # Sanity & security checks
        job: JobBO = self.query(current_user_id, job_id)
        temp_for_job = TempDirForTasks(self.config.jobs_dir())
        log_file_path = (
            temp_for_job.base_dir_for(job.id) / JobServiceBase.JOB_LOG_FILE_NAME
        )
        return log_file_path

    def restart(self, current_user_id: UserIDT, job_id: JobIDT) -> None:
        with self._query_for_update(current_user_id, job_id) as job_bo:
            if job_bo.state not in (DBJobStateEnum.Error,):
                return
            job_bo.state = DBJobStateEnum.Pending
            job_bo.progress_msg = JobBO.RESTARTING_MESSAGE

    def reply(
        self, current_user_id: UserIDT, job_id: JobIDT, reply: Dict[str, Any]
    ) -> None:
        """
        Store a reply to a question 'asked by' the job.
        """
        with self._query_for_update(current_user_id, job_id) as job_bo:
            if job_bo.state not in (DBJobStateEnum.Asking,):
                return
            job_bo.state = DBJobStateEnum.Pending
            job_bo.progress_msg = JobBO.REPLIED_MESSAGE
            job_bo.set_reply(reply)

    def delete(self, current_user_id: UserIDT, job_id: JobIDT) -> None:
        """
        Erase the job, from user's point of view.
        """
        do_kill = False
        # Security check
        with self._query_for_update(current_user_id, job_id) as job_bo:
            temp_for_job = TempDirForTasks(self.config.jobs_dir())
            if job_bo.state in (
                DBJobStateEnum.Finished,
                DBJobStateEnum.Error,
                DBJobStateEnum.Pending,
                DBJobStateEnum.Asking,
            ):
                # TODO: Set the job to a state e.g. Trashed and erase in background, better for responsiveness
                temp_for_job.archive_for(job_id, {JobServiceBase.JOB_LOG_FILE_NAME})
                job_bo.archive()
            elif job_bo.state in (DBJobStateEnum.Starting, DBJobStateEnum.Running):
                # Set the status in DB immediately before anything else
                job_bo.state = DBJobStateEnum.Error
                job_bo.progress_msg = JobBO.KILLED_MESSAGE
                do_kill = True
        if do_kill:
            # Actually kill the background process, using the PID in log file.
            self.kill_process(current_user_id, job_id)
        # An import's source folder is free again
        unlock_for_import(job_id)

    def kill_process(self, current_user_id: UserIDT, job_id: JobIDT) -> None:
        """
        Actually kill the background process, using the PID in the log file, and log who did it.
        """
        log_path = self.get_log_path(current_user_id, job_id)
        if not log_path.exists():
            return

        last_pid: Optional[int] = None
        with open(log_path, "r") as f:
            for line in f:
                if "Running" in line and (  # fast filter out
                    match := re.search(r"Running job \d+ in PID (\d+)", line)
                ):
                    last_pid = int(match.group(1))

        kill_exc: Optional[Exception] = None
        if last_pid is not None:
            try:
                os.kill(last_pid, signal.SIGTERM)
                # Wait a bit for the process to exit
                time.sleep(0.5)
            except Exception as e:
                kill_exc = e

        # Log who killed the process
        with open(log_path, "a") as f:
            if last_pid is None:
                f.write(
                    f"\nProcess kill by user {current_user_id} failed: PID not found in log\n"
                )
            elif kill_exc is not None:
                f.write(
                    f"\nProcess kill by user {current_user_id} failed for PID {last_pid}: {kill_exc!r}\n"
                )
            else:
                f.write(f"\nProcess killed by user {current_user_id}\n")
