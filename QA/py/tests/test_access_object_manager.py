# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2026  Picheral, Colin, Irisson (UPMC-CNRS)
#
# The object routes on one project (ObjectManager.py) are decided by BO.AccessControl,
# one call for anonymous and logged-in callers, with the same HTTP answers as the
# RightsBO checks they replace. The project becomes a recent one for a user:
# - query, summary: READ; anonymous callers only see validated objects,
# - reset to predicted, revert to history, update: ADMINISTRATE,
# - reclassify, classify: ANNOTATE.
# (The object-set loops are in test_access_project_sets.py.)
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
MISSING_PRJ = 987654321
FORBIDDEN = {"detail": "You can't do this."}
ANONYMOUS: dict = {}


def _tag() -> str:
    return uuid.uuid4().hex[:8]


def _user(privileges=()):
    """A new active user's auth headers, with (project id, privilege) pairs."""
    from tests.test_users_with_validation import create_db_user

    tag = _tag()
    user_id = create_db_user(email="objm_%s@test.org" % tag, name="Objm %s" % tag)
    with ProjectsService() as sce:
        for prj_id, privilege in privileges:
            priv = ProjectPrivilege()
            priv.projid, priv.member, priv.privilege = prj_id, user_id, privilege
            sce.session.add(priv)
        sce.session.commit()
    return {"Authorization": "Bearer %d" % user_id}


def _who(prj_id, who):
    if who == "anonymous":
        return ANONYMOUS
    return _user([(prj_id, who)] if who else [])


@pytest.fixture(scope="module")
def project(fastapi):
    """An imported project and one of its objects."""
    prj_id = do_test_import(fastapi, "Objm access %s" % _tag())
    return prj_id, query_all_objects(fastapi, ADMIN_AUTH, prj_id)[0]


def _set_access(prj_id: int, access: str) -> None:
    with ProjectsService() as sce:
        sce.session.get(Project, prj_id).access = access
        sce.session.commit()


def _recent(fastapi, auth):
    me = fastapi.get("/users/me", headers=auth).json()
    return {p["projid"] for p in me["last_used_projects"]}


def _reads(prj_id):
    return [
        ("query", "/object_set/%d/query" % prj_id),
        ("summary", "/object_set/%d/summary?only_total=false" % prj_id),
    ]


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
    prj_id = project[0]
    _set_access(prj_id, access)
    auth = _who(prj_id, who)
    for name, url in _reads(prj_id):
        rsp = fastapi.post(url, headers=auth, json={})
        assert rsp.status_code == expected, (name, rsp.text)
        if expected == status.HTTP_403_FORBIDDEN:
            assert rsp.json() == FORBIDDEN, name
    if auth is not ANONYMOUS:
        assert (prj_id in _recent(fastapi, auth)) == (expected == status.HTTP_200_OK)


def test_anonymous_sees_only_validated(fastapi, project):
    prj_id = project[0]
    _set_access(prj_id, OPEN)
    url = "/object_set/%d/summary?only_total=false" % prj_id
    anonymous = fastapi.post(url, json={}).json()
    viewer = fastapi.post(url, headers=_user(), json={}).json()
    assert anonymous["total_objects"] == viewer["validated_objects"]
    assert viewer["total_objects"] > viewer["validated_objects"]


def test_missing_project(fastapi):
    auth = _user()
    for name, url in _reads(MISSING_PRJ):
        rsp = fastapi.post(url, headers=auth, json={})
        assert rsp.status_code == status.HTTP_404_NOT_FOUND, (name, rsp.text)
        rsp = fastapi.post(url, json={})
        assert rsp.status_code == status.HTTP_403_FORBIDDEN, (name, rsp.text)


def _writes(prj_id, obj_id):
    """(name, needed privilege, url, body) of the routes changing objects.
    The bodies change nothing: no object matches, or no update."""
    none = {"taxo": "1"}  # no object in category 1
    return [
        ("reset", "Manage", "/object_set/%d/reset_to_predicted" % prj_id, none),
        (
            "revert",
            "Manage",
            "/object_set/%d/revert_to_history?dry_run=true" % prj_id,
            none,
        ),
        ("update", "Manage", "/object_set/update", {"target_ids": [obj_id], "updates": []}),
        (
            "reclassify",
            "Annotate",
            "/object_set/%d/reclassify?forced_id=1&reason=W" % prj_id,
            none,
        ),
    ]


@pytest.mark.parametrize("who", ["anonymous", "View", "Annotate", "Manage"])
def test_writes(fastapi, project, who):
    prj_id, obj_id = project
    _set_access(prj_id, OPEN)
    auth = _who(prj_id, who)
    rank = {"anonymous": 0, "View": 1, "Annotate": 2, "Manage": 3}
    for name, needed, url, body in _writes(prj_id, obj_id):
        rsp = fastapi.post(url, headers=auth, json=body)
        if rank[who] >= rank[needed]:
            assert rsp.status_code == status.HTTP_200_OK, (name, rsp.text)
        else:
            assert rsp.status_code == status.HTTP_403_FORBIDDEN, (name, rsp.text)


def test_writes_mark_recent(fastapi, project):
    prj_id, obj_id = project
    for name, needed, url, body in _writes(prj_id, obj_id):
        auth = _user([(prj_id, needed)])
        rsp = fastapi.post(url, headers=auth, json=body)
        assert rsp.status_code == status.HTTP_200_OK, (name, rsp.text)
        assert prj_id in _recent(fastapi, auth), name


def test_classify(fastapi, project):
    prj_id, obj_id = project
    _set_access(prj_id, OPEN)
    req = {"target_ids": [obj_id], "classifications": [-1], "wanted_qualification": "V"}
    for who, expected in (
        ("View", status.HTTP_403_FORBIDDEN),
        ("Annotate", status.HTTP_200_OK),
    ):
        rsp = fastapi.post("/object_set/classify", headers=_who(prj_id, who), json=req)
        assert rsp.status_code == expected, (who, rsp.text)


def test_objects_are_decided_by_access_control(fastapi, project, monkeypatch):
    # an OPEN project is readable by anyone, unless AccessControl says no
    prj_id = project[0]
    _set_access(prj_id, OPEN)
    monkeypatch.setattr(access_control, "decide_project", lambda *a, **k: False)
    for name, url in _reads(prj_id):
        rsp = fastapi.post(url, json={})
        assert rsp.status_code == status.HTTP_403_FORBIDDEN, name
