# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2026  Picheral, Colin, Irisson (UPMC-CNRS)
#
# Routes with a single project check, decided by BO.AccessControl with the same HTTP
# answers and recent projects as the RightsBO.user_wants calls they replace:
# consistency check and stats (READ), technical export (ADMINISTRATE), file import,
# simple import, prediction and similarity search (ANNOTATE).
import uuid

import pytest
from starlette import status

import BO.AccessControl as access_control
from API_operations.CRUD.Projects import ProjectsService
from DB.ProjectPrivilege import ProjectPrivilege
from tests.api_wrappers import api_wait_for_stable_job
from tests.credentials import ADMIN_USER_ID
from tests.jobs import clear_all_jobs
from tests.test_import import create_project

MISSING_PRJ = 987654321
FORBIDDEN = {"detail": "You can't do this."}
PRIVATE = "0"


def _check(fastapi, prj_id, auth):
    return fastapi.get("/projects/%d/check" % prj_id, headers=auth)


def _stats(fastapi, prj_id, auth):
    return fastapi.get("/projects/%d/stats" % prj_id, headers=auth)


def _technical_export(fastapi, prj_id, auth):
    return fastapi.post("/admin/technical_export?project_id=%d" % prj_id, headers=auth)


def _file_import(fastapi, prj_id, auth):
    req = {"source_path": "nowhere_%s.zip" % uuid.uuid4().hex[:6]}
    return fastapi.post("/file_import/%d" % prj_id, headers=auth, json=req)


def _simple_import(fastapi, prj_id, auth):
    req = {"source_path": "nowhere", "values": {}}
    url = "/simple_import/%d?dry_run=true" % prj_id
    return fastapi.post(url, headers=auth, json=req)


def _predict(fastapi, prj_id, auth):
    req = {
        "project_id": prj_id,
        "source_project_ids": [prj_id],
        "features": ["area"],
        "categories": [1],
        "pre_mapping": {},
    }
    return fastapi.post(
        "/object_set/predict", headers=auth, json={"filters": {}, "request": req}
    )


def _similarity_search(fastapi, prj_id, auth):
    url = "/object_set/%d/similarity_search/1" % prj_id
    return fastapi.post(url, headers=auth, json={})


# route, lowest privilege refused, lowest privilege granted
ROUTES = [
    (_check, None, "View"),
    (_stats, None, "View"),
    (_technical_export, "Annotate", "Manage"),
    (_file_import, "View", "Annotate"),
    (_simple_import, "View", "Annotate"),
    (_predict, "View", "Annotate"),
    (_similarity_search, "View", "Annotate"),
]
ROUTE_IDS = [r[0].__name__[1:] for r in ROUTES]


@pytest.fixture(autouse=True)
def _cleanup_jobs(database):
    clear_all_jobs()
    yield
    clear_all_jobs()


def _user(privileges=()):
    from tests.test_users_with_validation import create_db_user

    tag = uuid.uuid4().hex[:8]
    user_id = create_db_user(email="sgl_%s@test.org" % tag, name="Sgl %s" % tag)
    with ProjectsService() as sce:
        for prj_id, privilege in privileges:
            priv = ProjectPrivilege()
            priv.projid, priv.member, priv.privilege = prj_id, user_id, privilege
            sce.session.add(priv)
        sce.session.commit()
    return {"Authorization": "Bearer %d" % user_id}


def _project() -> int:
    title = "Sgl %s" % uuid.uuid4().hex[:8]
    return create_project(ADMIN_USER_ID, title, access=PRIVATE)


def _recent(fastapi, auth):
    me = fastapi.get("/users/me", headers=auth).json()
    return {p["projid"] for p in me["last_used_projects"]}


def _settle(fastapi, call, rsp):
    """
    Let a created background job settle before the next test clears the jobs. A
    prediction job stays pending, waiting for a slot: the cleanup removes it.
    """
    if rsp.status_code != status.HTTP_200_OK or call is _predict:
        return
    body = rsp.json()
    job_id = body if isinstance(body, int) else None
    if isinstance(body, dict):
        job_id = body.get("job_id")
    if job_id:
        api_wait_for_stable_job(fastapi, job_id)


@pytest.mark.parametrize("call, refused, granted", ROUTES, ids=ROUTE_IDS)
def test_privileges(fastapi, call, refused, granted):
    prj_id = _project()
    # refused: 403, project not recent
    auth = _user([(prj_id, refused)] if refused else [])
    rsp = call(fastapi, prj_id, auth)
    assert rsp.status_code == status.HTTP_403_FORBIDDEN, rsp.text
    assert rsp.json() == FORBIDDEN
    assert prj_id not in _recent(fastapi, auth)
    # granted: passes the check, project becomes recent
    auth = _user([(prj_id, granted)])
    rsp = call(fastapi, prj_id, auth)
    _settle(fastapi, call, rsp)
    assert rsp.status_code == status.HTTP_200_OK, rsp.text
    assert prj_id in _recent(fastapi, auth)


# the import services assert the project exists in their constructor, outside
# RightsThrower: a missing project is a 500 there, as before the switch-over
IMPORT_CTOR_ASSERT = pytest.mark.xfail(
    reason="project asserted in the import service constructor: 500", strict=True
)
MISSING_ROUTES = [
    pytest.param(*r, marks=IMPORT_CTOR_ASSERT) if r[0] in (_file_import, _simple_import) else r
    for r in ROUTES
]


@pytest.mark.parametrize("call, refused, granted", MISSING_ROUTES, ids=ROUTE_IDS)
def test_missing_project(fastapi, call, refused, granted):
    rsp = call(fastapi, MISSING_PRJ, _user())
    assert rsp.status_code == status.HTTP_404_NOT_FOUND, rsp.text


@pytest.mark.parametrize("call, refused, granted", ROUTES, ids=ROUTE_IDS)
def test_anonymous(fastapi, call, refused, granted):
    rsp = call(fastapi, _project(), {})
    assert rsp.status_code == status.HTTP_403_FORBIDDEN, rsp.text
    # also before the project lookup
    rsp = call(fastapi, MISSING_PRJ, {})
    assert rsp.status_code == status.HTTP_403_FORBIDDEN, rsp.text


@pytest.mark.parametrize("call, refused, granted", ROUTES, ids=ROUTE_IDS)
def test_decided_by_access_control(fastapi, monkeypatch, call, refused, granted):
    # a granted caller is refused once AccessControl says no
    prj_id = _project()
    auth = _user([(prj_id, granted)])
    monkeypatch.setattr(access_control, "decide_project", lambda *a, **k: False)
    rsp = call(fastapi, prj_id, auth)
    assert rsp.status_code == status.HTTP_403_FORBIDDEN, rsp.text
