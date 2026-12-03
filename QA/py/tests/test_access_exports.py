# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2026  Picheral, Colin, Irisson (UPMC-CNRS)
#
# The project exports (exports/ForProject.py) are decided by BO.AccessControl:
# EXPORT (general without images, summary) or EXPORT_FULL (backup, general with images)
# on all the requested projects at once, with the same HTTP answers as the
# RightsBO.user_wants_export loop they replace.
import uuid

import pytest
from starlette import status

import BO.AccessControl as access_control
from API_operations.CRUD.Projects import ProjectsService
from DB.Job import Job
from DB.ProjectPrivilege import ProjectPrivilege
from DB.helpers.ORM import func, select
from tests.api_wrappers import api_wait_for_stable_job
from tests.credentials import ADMIN_USER_ID
from tests.jobs import clear_all_jobs
from tests.test_import import create_project

SUMMARY_URL = "/object_set/export/summary"  # EXPORT
BACKUP_URL = "/object_set/export/backup"  # EXPORT_FULL
PRIVATE, PUBLIC, OPEN = "0", "1", "2"


@pytest.fixture(autouse=True)
def _cleanup_jobs(database):
    clear_all_jobs()
    yield
    clear_all_jobs()


def _user(privileges=()):
    """A new active user, auth headers and id, with (project id, privilege) pairs."""
    from tests.test_users_with_validation import create_db_user

    tag = uuid.uuid4().hex[:8]
    user_id = create_db_user(email="exp_%s@test.org" % tag, name="Export %s" % tag)
    with ProjectsService() as sce:
        for prj_id, privilege in privileges:
            priv = ProjectPrivilege()
            priv.projid, priv.member, priv.privilege = prj_id, user_id, privilege
            sce.session.add(priv)
        sce.session.commit()
    return {"Authorization": "Bearer %d" % user_id}, user_id


def _project(access: str) -> int:
    title = "Export %s %s" % (access, uuid.uuid4().hex[:6])
    return create_project(ADMIN_USER_ID, title, access=access)


def _export(fastapi, url, auth, prj_ids):
    req = {"project_id": ",".join(str(p) for p in prj_ids)}
    if url == SUMMARY_URL:
        req["summarise_by"] = "none"
    rsp = fastapi.post(url, headers=auth, json={"filters": {}, "request": req})
    if rsp.status_code == status.HTTP_200_OK:
        # let the background job settle before the next test clears the jobs
        api_wait_for_stable_job(fastapi, rsp.json()["job_id"])
    return rsp


def _job_count() -> int:
    with ProjectsService() as sce:
        return sce.session.scalar(select(func.count(Job.id)))


@pytest.mark.parametrize(
    "url, access, privilege, expected",
    [
        # the plan's smoke checks (ACCESS_CONTROL_INTEGRATION.md §8.6)
        (SUMMARY_URL, OPEN, None, status.HTTP_200_OK),
        (SUMMARY_URL, PUBLIC, None, status.HTTP_403_FORBIDDEN),
        (SUMMARY_URL, PRIVATE, "View", status.HTTP_403_FORBIDDEN),
        (SUMMARY_URL, PRIVATE, "Annotate", status.HTTP_200_OK),
        (BACKUP_URL, PRIVATE, "Annotate", status.HTTP_403_FORBIDDEN),
        (BACKUP_URL, PRIVATE, "Manage", status.HTTP_200_OK),
        (BACKUP_URL, OPEN, None, status.HTTP_200_OK),
    ],
)
def test_export_answers(fastapi, url, access, privilege, expected):
    prj_id = _project(access)
    auth, _uid = _user([(prj_id, privilege)] if privilege else [])
    rsp = _export(fastapi, url, auth, [prj_id])
    assert rsp.status_code == expected, rsp.text
    if expected == status.HTTP_403_FORBIDDEN:
        assert rsp.json() == {"detail": "You can't do this."}


def test_one_refused_project_refuses_the_export(fastapi):
    allowed, refused = _project(OPEN), _project(PUBLIC)
    auth, _uid = _user()
    before = _job_count()
    rsp = _export(fastapi, SUMMARY_URL, auth, [allowed, refused])
    assert rsp.status_code == status.HTTP_403_FORBIDDEN
    assert _job_count() == before  # no job created


def test_missing_project_is_not_found(fastapi):
    auth, _uid = _user()
    rsp = _export(fastapi, SUMMARY_URL, auth, [_project(OPEN), 987654321])
    assert rsp.status_code == status.HTTP_404_NOT_FOUND


def test_exported_projects_become_recent(fastapi):
    first, second = _project(OPEN), _project(OPEN)
    auth, _uid = _user()
    rsp = _export(fastapi, SUMMARY_URL, auth, [first, second])
    assert rsp.status_code == status.HTTP_200_OK, rsp.text
    me = fastapi.get("/users/me", headers=auth).json()
    recent = [p["projid"] for p in me["last_used_projects"]]
    assert {first, second} <= set(recent)


def test_exports_are_decided_by_access_control(fastapi, monkeypatch):
    # an OPEN project is exportable by any user, unless AccessControl says no:
    # RightsBO is out of the way
    prj_id = _project(OPEN)
    auth, _uid = _user()
    monkeypatch.setattr(access_control, "decide_project", lambda *a, **k: False)
    rsp = _export(fastapi, SUMMARY_URL, auth, [prj_id])
    assert rsp.status_code == status.HTTP_403_FORBIDDEN
