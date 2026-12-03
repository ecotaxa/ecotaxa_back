# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2026  Picheral, Colin, Irisson (UPMC-CNRS)
#
# Subsetting a project (Subset.py) is decided by BO.AccessControl: READ on the source,
# then ADMINISTRATE on the destination, with the same HTTP answers and recent projects
# as the RightsBO checks they replace.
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

SUBSET_URL = "/projects/%d/subset"
PRIVATE, PUBLIC, OPEN = "0", "1", "2"
FORBIDDEN = {"detail": "You can't do this."}


@pytest.fixture(autouse=True)
def _cleanup_jobs(database):
    clear_all_jobs()
    yield
    clear_all_jobs()


def _user(privileges=()):
    from tests.test_users_with_validation import create_db_user

    tag = uuid.uuid4().hex[:8]
    user_id = create_db_user(email="sub_%s@test.org" % tag, name="Sub %s" % tag)
    with ProjectsService() as sce:
        for prj_id, privilege in privileges:
            priv = ProjectPrivilege()
            priv.projid, priv.member, priv.privilege = prj_id, user_id, privilege
            sce.session.add(priv)
        sce.session.commit()
    return {"Authorization": "Bearer %d" % user_id}


def _project(access: str = PRIVATE) -> int:
    return create_project(ADMIN_USER_ID, "Sub %s" % uuid.uuid4().hex[:8], access=access)


def _recent(fastapi, auth):
    me = fastapi.get("/users/me", headers=auth).json()
    return {p["projid"] for p in me["last_used_projects"]}


def _job_count() -> int:
    with ProjectsService() as sce:
        return sce.session.scalar(select(func.count(Job.id)))


def _subset(fastapi, auth, src, dest):
    req = {
        "dest_prj_id": dest,
        "group_type": "A",
        "limit_type": "P",
        "limit_value": 10,
        "do_images": False,
    }
    rsp = fastapi.post(SUBSET_URL % src, headers=auth, json=req)
    if rsp.status_code == status.HTTP_200_OK:
        # let the background job settle before the next test clears the jobs
        api_wait_for_stable_job(fastapi, rsp.json()["job_id"])
    return rsp


@pytest.mark.parametrize(
    "src_access, src_priv, dest_priv, expected, recent",
    [
        (PRIVATE, "View", "Manage", status.HTTP_200_OK, {"src", "dest"}),
        (OPEN, None, "Manage", status.HTTP_200_OK, {"src", "dest"}),
        # the source is read, and becomes recent, before the destination is refused
        (PRIVATE, "View", "Annotate", status.HTTP_403_FORBIDDEN, {"src"}),
        (PRIVATE, None, "Manage", status.HTTP_403_FORBIDDEN, set()),
    ],
)
def test_subset_needs_read_and_manage(
    fastapi, src_access, src_priv, dest_priv, expected, recent
):
    src, dest = _project(src_access), _project()
    privs = [(p, v) for p, v in ((src, src_priv), (dest, dest_priv)) if v]
    auth = _user(privs)
    before = _job_count()
    rsp = _subset(fastapi, auth, src, dest)
    assert rsp.status_code == expected, rsp.text
    if expected == status.HTTP_403_FORBIDDEN:
        assert rsp.json() == FORBIDDEN
        assert _job_count() == before  # no job created
    named = {"src": src, "dest": dest}
    assert _recent(fastapi, auth) & {src, dest} == {named[r] for r in recent}


@pytest.mark.xfail(
    reason="known, not an access check: a missing source or destination project "
    "fails an assert in the service constructor, before any check (500)"
)
@pytest.mark.parametrize("missing", ["source", "destination"])
def test_missing_project(fastapi, missing):
    prj = _project()
    auth = _user([(prj, "Manage")])
    if missing == "source":
        rsp = _subset(fastapi, auth, 987654321, prj)
    else:
        rsp = _subset(fastapi, auth, prj, 987654321)
    assert rsp.status_code == status.HTTP_404_NOT_FOUND, rsp.text


def test_subset_is_decided_by_access_control(fastapi, monkeypatch):
    # an OPEN source and a managed destination, refused once AccessControl says no
    src, dest = _project(OPEN), _project()
    auth = _user([(dest, "Manage")])
    monkeypatch.setattr(access_control, "decide_project", lambda *a, **k: False)
    rsp = _subset(fastapi, auth, src, dest)
    assert rsp.status_code == status.HTTP_403_FORBIDDEN
