# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2026  Picheral, Colin, Irisson (UPMC-CNRS)
#
# The job routes (CRUD/Jobs.py) are decided by BO.AccessControl (JOB_OWNER rule: the owner
# or an app admin; ADMINISTRATE_APP to list everyone's jobs), with the same HTTP answers
# as the RightsBO checks they replace.
import uuid

import pytest
from starlette import status

import BO.AccessControl as access_control
from BO.Job import JobBO
from API_operations.CRUD.Jobs import JobCRUDService
from DB.Job import DBJobStateEnum
from DB.User import UserStatus
from tests.credentials import (
    ADMIN_AUTH,
    CREATOR_AUTH,
    CREATOR_USER_ID,
    USER_AUTH,
)
from tests.jobs import clear_all_jobs

JOB_URL = "/jobs/{job_id}/"
JOB_RESTART_URL = "/jobs/{job_id}/restart"
JOB_DELETE_URL = "/jobs/{job_id}"
JOBS_URL = "/jobs/"
FORBIDDEN = {"detail": "You can't do this."}


@pytest.fixture(autouse=True)
def _cleanup_jobs(database):
    clear_all_jobs()
    yield
    clear_all_jobs()


def _create_job(owner_id: int, state: DBJobStateEnum = DBJobStateEnum.Error) -> int:
    with JobCRUDService() as sce:
        job = JobBO.create_job(owner_id, "TestJobType", {"k": "v"})
        job.state = state
        job.progress_msg = "initial_msg"
        sce.session.add(job)
        sce.session.commit()
        return job.id


def test_owner_and_app_admin_read_a_job(fastapi):
    job_id = _create_job(CREATOR_USER_ID)
    for auth in (CREATOR_AUTH, ADMIN_AUTH):
        rsp = fastapi.get(JOB_URL.format(job_id=job_id), headers=auth)
        assert rsp.status_code == status.HTTP_200_OK, rsp.text
        assert rsp.json()["id"] == job_id


def test_other_user_is_refused_everywhere(fastapi):
    job_id = _create_job(CREATOR_USER_ID)
    for method, url in (
        ("GET", JOB_URL),
        ("GET", JOB_RESTART_URL),
        ("DELETE", JOB_DELETE_URL),
    ):
        rsp = fastapi.request(method, url.format(job_id=job_id), headers=USER_AUTH)
        assert rsp.status_code == status.HTTP_403_FORBIDDEN, (method, url, rsp.text)
        assert rsp.json() == FORBIDDEN
    # untouched by the refused restart / delete
    rsp = fastapi.get(JOB_URL.format(job_id=job_id), headers=CREATOR_AUTH)
    assert rsp.json()["state"] == DBJobStateEnum.Error


def test_missing_job_is_not_found(fastapi):
    rsp = fastapi.get(JOB_URL.format(job_id=987654321), headers=USER_AUTH)
    assert rsp.status_code == status.HTTP_404_NOT_FOUND


def test_inactive_owner_is_refused(fastapi):
    from tests.test_users_with_validation import create_db_user

    tag = uuid.uuid4().hex[:6]
    owner = create_db_user(
        email="job_inactive_%s@test.org" % tag,
        name="Job inactive %s" % tag,
        status=UserStatus.inactive.value,
    )
    job_id = _create_job(owner)
    auth = {"Authorization": "Bearer %d" % owner}
    rsp = fastapi.get(JOB_URL.format(job_id=job_id), headers=auth)
    assert rsp.status_code == status.HTTP_403_FORBIDDEN
    rsp = fastapi.get(JOBS_URL, headers=auth)
    assert rsp.status_code == status.HTTP_403_FORBIDDEN


def test_only_app_admin_lists_everyones_jobs(fastapi):
    mine = _create_job(CREATOR_USER_ID)
    other = _create_job(2)
    rsp = fastapi.get(JOBS_URL, headers=CREATOR_AUTH)
    assert rsp.status_code == status.HTTP_200_OK
    assert [j["id"] for j in rsp.json()] == [mine]
    rsp = fastapi.get(JOBS_URL, headers=CREATOR_AUTH, params={"for_admin": True})
    assert rsp.status_code == status.HTTP_403_FORBIDDEN
    assert rsp.json() == FORBIDDEN
    rsp = fastapi.get(JOBS_URL, headers=ADMIN_AUTH, params={"for_admin": True})
    assert rsp.status_code == status.HTTP_200_OK
    assert {mine, other} <= {j["id"] for j in rsp.json()}


def test_jobs_are_decided_by_access_control(fastapi, monkeypatch):
    # if AccessControl refuses, even the owner is refused: RightsBO is out of the way
    job_id = _create_job(CREATOR_USER_ID)
    monkeypatch.setattr(
        access_control.AccessControl,
        "_decide_job",
        lambda self, subject, resource: access_control.Decision(
            False, reason=access_control.NOT_AUTHORIZED
        ),
    )
    rsp = fastapi.get(JOB_URL.format(job_id=job_id), headers=CREATOR_AUTH)
    assert rsp.status_code == status.HTTP_403_FORBIDDEN
    rsp = fastapi.get(JOB_RESTART_URL.format(job_id=job_id), headers=CREATOR_AUTH)
    assert rsp.status_code == status.HTTP_403_FORBIDDEN
