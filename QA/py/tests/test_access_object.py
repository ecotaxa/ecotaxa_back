# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2026  Picheral, Colin, Irisson (UPMC-CNRS)
#
# The single object routes (CRUD/Object.py) are decided by BO.AccessControl: READ on
# the object's project, one call for anonymous and logged-in callers
# (Service.read_project), with the same HTTP answers as the RightsBO checks they
# replace. For a user, the project becomes a recent one.
import uuid

import pytest
from starlette import status

import BO.AccessControl as access_control
from API_operations.CRUD.Projects import ProjectsService
from DB.Project import Project
from DB.ProjectPrivilege import ProjectPrivilege
from tests.credentials import ADMIN_AUTH
from tests.test_classification import query_all_objects
from tests.test_import import do_test_import

PRIVATE, PUBLIC, OPEN = "0", "1", "2"
FORBIDDEN = {"detail": "You can't do this."}
ANONYMOUS: dict = {}


def _user(privileges=()):
    from tests.test_users_with_validation import create_db_user

    tag = uuid.uuid4().hex[:8]
    user_id = create_db_user(email="obj_%s@test.org" % tag, name="Obj %s" % tag)
    with ProjectsService() as sce:
        for prj_id, privilege in privileges:
            priv = ProjectPrivilege()
            priv.projid, priv.member, priv.privilege = prj_id, user_id, privilege
            sce.session.add(priv)
        sce.session.commit()
    return {"Authorization": "Bearer %d" % user_id}


@pytest.fixture(scope="module")
def project(fastapi):
    """An imported project and one of its objects."""
    prj_id = do_test_import(fastapi, "Obj access %s" % uuid.uuid4().hex[:8])
    return prj_id, query_all_objects(fastapi, ADMIN_AUTH, prj_id)[0]


def _set_access(prj_id: int, access: str) -> None:
    with ProjectsService() as sce:
        sce.session.get(Project, prj_id).access = access
        sce.session.commit()


def _recent(fastapi, auth):
    me = fastapi.get("/users/me", headers=auth).json()
    return {p["projid"] for p in me["last_used_projects"]}


def _urls(obj_id):
    return ["/object/%d" % obj_id, "/object/%d/history" % obj_id]


@pytest.mark.parametrize(
    "access, who, expected",
    [
        (OPEN, "anonymous", status.HTTP_200_OK),
        (PUBLIC, "anonymous", status.HTTP_403_FORBIDDEN),
        (PRIVATE, None, status.HTTP_403_FORBIDDEN),
        (PUBLIC, None, status.HTTP_200_OK),
        (PRIVATE, "View", status.HTTP_200_OK),
    ],
)
def test_reads(fastapi, project, access, who, expected):
    prj_id, obj_id = project
    _set_access(prj_id, access)
    if who == "anonymous":
        auth = ANONYMOUS
    else:
        auth = _user([(prj_id, who)] if who else [])
    for url in _urls(obj_id):
        rsp = fastapi.get(url, headers=auth)
        assert rsp.status_code == expected, (url, rsp.text)
        if expected == status.HTTP_403_FORBIDDEN:
            assert rsp.json() == FORBIDDEN, url
    if auth is not ANONYMOUS:
        assert (prj_id in _recent(fastapi, auth)) == (expected == status.HTTP_200_OK)


def test_missing_object(fastapi):
    # answered before any check, as before
    auth = _user()
    assert fastapi.get("/object/987654321", headers=auth).status_code == 404
    rsp = fastapi.get("/object/987654321/history", headers=auth)
    assert rsp.status_code == status.HTTP_200_OK
    assert rsp.json() == []


def test_objects_are_decided_by_access_control(fastapi, project, monkeypatch):
    # an OPEN project is readable by anyone, unless AccessControl says no
    prj_id, obj_id = project
    _set_access(prj_id, OPEN)
    monkeypatch.setattr(access_control, "decide_project", lambda *a, **k: False)
    for url in _urls(obj_id):
        rsp = fastapi.get(url)
        assert rsp.status_code == status.HTTP_403_FORBIDDEN, url
