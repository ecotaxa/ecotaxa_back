# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2020  Picheral, Colin, Irisson (UPMC-CNRS)
#
# Business object on top of job.
# The idea is to keep here the DB details, namely the fact that many fields are JSON-encoded.
#
from json import loads as json_loads, dumps as json_dumps, JSONDecodeError
from typing import Dict, Optional, Any, List, Final, Sequence

from DB import Session
from DB.Job import Job, JobIDT, DBJobStateEnum
from DB.Project import ProjectIDT
from DB.User import UserIDT
from DB.helpers.Core import select
from helpers import DateTime
from helpers.DynamicLogs import get_logger

logger = get_logger(__name__)


class JobBO(object):
    """
    Thin wrapper over DB job.
    """

    # Pending message
    PENDING_MESSAGE: Final = "Waiting for a slot"
    # An ack of Asking state
    REPLIED_MESSAGE: Final = "Proceeding"
    # An ack of Restart action
    RESTARTING_MESSAGE: Final = "Restarting"
    # An ack of Kill action
    KILLED_MESSAGE: Final = "Killed"

    UNFINISHED_STATES: Final[Sequence[DBJobStateEnum]] = (
        DBJobStateEnum.Pending,
        DBJobStateEnum.Starting,
        DBJobStateEnum.Running,
        DBJobStateEnum.Asking,
    )

    __slots__ = [
        "_job",
        "_session",
        "params",
        "result",
        "errors",
        "question",
        "reply",
        "inside",
    ]

    def __init__(self, db_job: Job):
        self._job = db_job
        self._session: Optional[Session] = None
        # Deserialize what we store in JSON
        self.params = self.deser(db_job.params, {})
        self.result = self.deser(db_job.result, {})
        self.errors = self.deser(db_job.messages, [])
        self.question = self.deser(db_job.question, {})
        self.inside = self.deser(db_job.inside, {})
        self.reply = self.deser(db_job.reply, {})

    @staticmethod
    def deser(value, fallback: Any) -> Any:
        if value:
            return json_loads(value)
        else:
            return fallback

    def update_inside(self, to_save: Dict) -> None:
        self.inside.update(to_save)
        self._job.inside = json_dumps(self.inside)

    def set_result(self, result: Any) -> None:
        self.result = result
        self._job.result = json_dumps(result)

    def get_result(self):
        try:
            return json_loads(self._job.result)
        except JSONDecodeError:
            return None

    def set_reply(self, reply: Dict) -> None:
        self.reply = reply
        self._job.reply = json_dumps(reply)

    def set_messages(self, messages: List) -> None:
        self.errors = messages
        self._job.messages = json_dumps(messages)

    def set_question(self, question: Dict) -> None:
        self.question = question
        self._job.question = json_dumps(question)

    def __getattr__(self, item):
        """Fallback for 'not found' field after the C getattr() call.
        If we did not enrich a Job field somehow then return it"""
        if item in self.__slots__:
            raise AttributeError(item)
        return getattr(self._job, item)

    def __setattr__(self, item, value):
        """Set the attribute in the underlying DB object"""
        if item in self.__slots__:
            super().__setattr__(item, value)
        else:
            setattr(self._job, item, value)

    @classmethod
    def find_jobs(
        cls,
        session: Session,
        job_type: Optional[str] = None,
        states: Optional[Sequence[DBJobStateEnum]] = UNFINISHED_STATES,
        proj_id: Optional[ProjectIDT] = None,
    ) -> List[Job]:
        """
        Return all non-archived jobs matching the optional `job_type`, `states`, and `proj_id` filters.
        """
        stmt = select(Job).where(Job.id > 0)
        if job_type is not None:
            stmt = stmt.where(Job.type == job_type)
        if states is not None:
            stmt = stmt.where(Job.state.in_(states))
        jobs = list(session.scalars(stmt).all())
        if proj_id is None:
            return jobs
        ret: List[Job] = []
        for a_job in jobs:
            if not a_job.params:
                continue
            try:
                params = json_loads(a_job.params)
            except ValueError:
                continue
            if not isinstance(params, dict):
                continue
            req = params.get("req")
            if params.get("prj_id") == proj_id or (
                isinstance(req, dict) and req.get("project_id") == proj_id
            ):
                ret.append(a_job)
        return ret

    @classmethod
    def get_one(cls, session: Session, job_id: JobIDT) -> Optional["JobBO"]:
        job = session.get(Job, job_id)
        if job is None:
            return None
        return JobBO(job)

    @classmethod
    def get_for_update(cls, session: Session, job_id: JobIDT) -> "JobBO":
        """
        Return a single JobBO. If used in a 'with' context, the session will commit on context exit.
        Note: it's not only the Job which will be committed, but the _whole_ session.
        """
        stmt = select(Job).where(Job.id == job_id).with_for_update()
        job = session.execute(stmt).scalar_one_or_none()
        if job is None:
            raise ValueError(f"Missing job {job_id}")
        job.updated_on = DateTime.now_time()
        ret = JobBO(job)
        ret._session = session
        return ret

    def delete(self) -> None:
        if self._session:
            self._session.delete(self._job)

    def archive(self) -> None:
        """Put the job in archival space, negative ids"""
        if self._job.state in (DBJobStateEnum.Pending, DBJobStateEnum.Asking):
            current_state = (
                self._job.state.value
                if isinstance(self._job.state, DBJobStateEnum)
                else self._job.state
            )
            self._job.state = DBJobStateEnum.Finished
            self._job.progress_msg = f"Cleaned {current_state} by user"
        self._job.id = -self._job.id

    def __enter__(self):
        assert self._session is not None
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self._session is None:
            return
        try:
            if exc_type is not None:
                self._session.rollback()
            else:
                self._session.commit()
        finally:
            self._session = None

    @classmethod
    def create_job(cls, user_id: UserIDT, job_type: str, args: Dict) -> Job:
        """
        Create a job, as pending, to add into the DB. The job will not start until a scheduler takes it.
        """
        job = Job()
        job.state = DBJobStateEnum.Pending
        job.progress_msg = cls.PENDING_MESSAGE
        job.creation_date = job.updated_on = DateTime.now_time()
        job.type = job_type
        job.owner_id = user_id
        job.params = json_dumps(args)
        job.inside = job.reply = json_dumps({})
        job.messages = json_dumps([])
        return job
