# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2026  Picheral, Colin, Irisson (UPMC-CNRS)
#
# The project routes (CRUD/Projects.py) are decided by BO.AccessControl, one call for
# anonymous and logged-in callers, with the same HTTP answers as the RightsBO checks
# they replace:
# - query: READ, or ADMINISTRATE for managing (a user only); the project becomes recent,
# - update, patch, delete, recompute geo/sunpos, clone: ADMINISTRATE, recent,
# - prediction settings: ANNOTATE, recent,
# - collections of a project and statistics: READ (user stats ADMINISTRATE) on all the
#   projects at once, recent projects unchanged,
# - create: CREATE_PROJECT; list / search: any active user (or anonymous).
import uuid

import pytest
from starlette import status

import BO.AccessControl as access_control
from API_operations.CRUD.Projects import ProjectsService
from DB.Project import Project
from DB.ProjectPrivilege import ProjectPrivilege
from DB.User import UserStatus
from tests.credentials import ADMIN_AUTH, ADMIN_USER_ID
from tests.test_import import create_project

PRIVATE, PUBLIC, OPEN = "0", "1", "2"
MISSING_PRJ = 987654321
FORBIDDEN = {"detail": "You can't do this."}
ANONYMOUS: dict = {}


def _tag() -> str:
    return uuid.uuid4().hex[:8]


def _user(privileges=(), status_=UserStatus.active.value):
    """A new user's auth headers, with (project id, privilege) pairs."""
    from tests.test_users_with_validation import create_db_user

    tag = _tag()
    user_id = create_db_user(
        email="prj_%s@test.org" % tag, name="Prj %s" % tag, status=status_
    )
    with ProjectsService() as sce:
        for prj_id, privilege in privileges:
            priv = ProjectPrivilege()
            priv.projid, priv.member, priv.privilege = prj_id, user_id, privilege
            sce.session.add(priv)
        sce.session.commit()
    return {"Authorization": "Bearer %d" % user_id}


def _project(access: str = PRIVATE) -> int:
    return create_project(ADMIN_USER_ID, "Prj access %s" % _tag(), access=access)


def _recent(fastapi, auth):
    me = fastapi.get("/users/me", headers=auth).json()
    return {p["projid"] for p in me["last_used_projects"]}


def _who(prj_id, who):
    if who == "anonymous":
        return ANONYMOUS
    return _user([(prj_id, who)] if who else [])


def _reads(prj_id):
    """(name, url, marks recent) of the read routes on one project."""
    return [
        ("query", "/projects/%d" % prj_id, True),
        ("collections", "/projects/%d/collections" % prj_id, False),
        ("taxo_stats", "/project_set/taxo_stats?ids=%d&taxa_ids=all" % prj_id, False),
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
def test_reads(fastapi, access, who, expected):
    prj_id = _project(access)
    auth = _who(prj_id, who)
    for name, url, _marks in _reads(prj_id):
        rsp = fastapi.get(url, headers=auth)
        assert rsp.status_code == expected, (name, rsp.text)
        if expected == status.HTTP_403_FORBIDDEN:
            assert rsp.json() == FORBIDDEN, name
    if auth is not ANONYMOUS:
        # only the query is an access to the project
        assert (prj_id in _recent(fastapi, auth)) == (expected == status.HTTP_200_OK)


def test_reads_do_not_mark_recent_except_query(fastapi):
    prj_id = _project()
    for name, url, marks in _reads(prj_id):
        auth = _user([(prj_id, "View")])
        assert fastapi.get(url, headers=auth).status_code == status.HTTP_200_OK
        assert (prj_id in _recent(fastapi, auth)) == marks, name


@pytest.mark.parametrize(
    "who, expected, highest",
    [
        ("anonymous", status.HTTP_200_OK, ""),  # only asked to read (public fields)
        (None, status.HTTP_403_FORBIDDEN, None),
        ("Annotate", status.HTTP_403_FORBIDDEN, None),
        ("Manage", status.HTTP_200_OK, "Manage"),
    ],
)
def test_query_for_managing(fastapi, who, expected, highest):
    prj_id = _project(OPEN)
    auth = _who(prj_id, who)
    url = "/projects/%d?for_managing=true" % prj_id
    rsp = fastapi.get(url, headers=auth)
    assert rsp.status_code == expected, rsp.text
    if highest is not None:
        assert rsp.json()["highest_right"] == highest


@pytest.mark.parametrize("who", ["View", "Annotate", "Manage"])
def test_query_highest_right(fastapi, who):
    prj_id = _project()
    rsp = fastapi.get("/projects/%d" % prj_id, headers=_who(prj_id, who))
    assert rsp.json()["highest_right"] == who
    rsp = fastapi.get("/projects/%d" % prj_id, headers=ADMIN_AUTH)
    assert rsp.json()["highest_right"] == "Manage"


def _manage_calls(prj_id):
    """(name, method, url, body) of the routes needing Manage, harmless ones first."""
    return [
        ("patch", "PATCH", "/projects/%d" % prj_id, {"comments": "patched"}),
        ("geo", "POST", "/projects/%d/recompute_geo" % prj_id, None),
        ("sunpos", "POST", "/projects/%d/recompute_sunpos" % prj_id, None),
        ("user_stats", "GET", "/project_set/user_stats?ids=%d" % prj_id, None),
        ("clone", "POST", "/projects/create", None),
        ("delete", "DELETE", "/projects/%d?only_objects=true" % prj_id, None),
    ]


def _body(name, body, prj_id):
    if name == "clone":
        return {"title": "Prj clone %s" % _tag(), "clone_of_id": prj_id}
    return body


@pytest.mark.parametrize(
    "who, expected",
    [
        ("anonymous", status.HTTP_403_FORBIDDEN),
        ("Annotate", status.HTTP_403_FORBIDDEN),
        ("Manage", status.HTTP_200_OK),
    ],
)
def test_manage_routes(fastapi, who, expected):
    prj_id = _project(OPEN)
    auth = _who(prj_id, who)
    for name, method, url, body in _manage_calls(prj_id):
        rsp = fastapi.request(
            method, url, headers=auth, json=_body(name, body, prj_id)
        )
        assert rsp.status_code == expected, (name, rsp.text)
    if auth is not ANONYMOUS:
        assert (prj_id in _recent(fastapi, auth)) == (expected == status.HTTP_200_OK)


def test_missing_project(fastapi):
    auth = _user()
    for name, method, url, body in _manage_calls(MISSING_PRJ):
        rsp = fastapi.request(
            method, url, headers=auth, json=_body(name, body, MISSING_PRJ)
        )
        assert rsp.status_code == status.HTTP_404_NOT_FOUND, (name, rsp.text)
    for name, url, _marks in _reads(MISSING_PRJ):
        rsp = fastapi.get(url, headers=auth)
        assert rsp.status_code == status.HTTP_404_NOT_FOUND, (name, rsp.text)
        # an anonymous caller does not learn that it does not exist
        rsp = fastapi.get(url)
        assert rsp.status_code == status.HTTP_403_FORBIDDEN, (name, rsp.text)


@pytest.mark.parametrize(
    "who, expected",
    [
        ("View", status.HTTP_403_FORBIDDEN),
        ("Annotate", status.HTTP_200_OK),
    ],
)
def test_prediction_settings(fastapi, who, expected):
    prj_id = _project()
    auth = _who(prj_id, who)
    url = "/projects/%d/prediction_settings?settings=seltaxo=1" % prj_id
    rsp = fastapi.put(url, headers=auth)
    assert rsp.status_code == expected, rsp.text
    assert (prj_id in _recent(fastapi, auth)) == (expected == status.HTTP_200_OK)


def test_stats_on_several_projects(fastapi):
    readable, private = _project(OPEN), _project()
    auth = _user([(readable, "Manage")])
    ids = "%d,%d" % (readable, private)
    for url in (
        "/project_set/taxo_stats?ids=%s&taxa_ids=all" % ids,
        "/project_set/user_stats?ids=%s" % ids,
        "/project_set/column_stats?ids=%s&names=obj.depth_min" % ids,
    ):
        rsp = fastapi.get(url, headers=auth)
        assert rsp.status_code == status.HTTP_403_FORBIDDEN, (url, rsp.text)
    assert readable not in _recent(fastapi, auth)


@pytest.mark.parametrize(
    "status_, expected",
    [
        (UserStatus.active.value, status.HTTP_200_OK),
        (UserStatus.inactive.value, status.HTTP_403_FORBIDDEN),
    ],
)
def test_create_list_search(fastapi, status_, expected):
    auth = _user(status_=status_)
    rsp = fastapi.post(
        "/projects/create", headers=auth, json={"title": "Prj new %s" % _tag()}
    )
    assert rsp.status_code == expected, rsp.text
    for url in ("/projects", "/projects/search"):
        rsp = fastapi.get(url, headers=auth)
        assert rsp.status_code == expected, (url, rsp.text)


def test_projects_are_decided_by_access_control(fastapi, monkeypatch):
    # an OPEN project is readable by anyone, and its manager may patch it,
    # unless AccessControl says no
    prj_id = _project(OPEN)
    auth = _user([(prj_id, "Manage")])
    monkeypatch.setattr(access_control, "decide_project", lambda *a, **k: False)
    for name, url, _marks in _reads(prj_id):
        rsp = fastapi.get(url)
        assert rsp.status_code == status.HTTP_403_FORBIDDEN, name
    rsp = fastapi.patch("/projects/%d" % prj_id, headers=auth, json={"comments": "x"})
    assert rsp.status_code == status.HTTP_403_FORBIDDEN
    with ProjectsService() as sce:
        assert sce.session.get(Project, prj_id).comments != "x"
