# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2026  Picheral, Colin, Irisson (UPMC-CNRS)
#
# The samples, acquisitions and processes (CRUD/ObjectParents.py) are decided by
# BO.AccessControl, one call for anonymous and logged-in callers, with the same HTTP
# answers as the RightsBO checks they replace:
# - reading one entity, or the acquisitions of a project: READ on its project, which
#   becomes a recent one for a user,
# - searches, map points and taxo stats: READ on all the projects at once, recent
#   projects unchanged,
# - bulk updates: ADMINISTRATE on the project.
import uuid

import pytest
from starlette import status

import BO.AccessControl as access_control
from API_operations.CRUD.Projects import ProjectsService
from DB.Acquisition import Acquisition
from DB.Project import Project
from DB.ProjectPrivilege import ProjectPrivilege
from DB.Sample import Sample
from DB.helpers.ORM import select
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
    user_id = create_db_user(email="parents_%s@test.org" % tag, name="Par %s" % tag)
    with ProjectsService() as sce:
        for prj_id, privilege in privileges:
            priv = ProjectPrivilege()
            priv.projid, priv.member, priv.privilege = prj_id, user_id, privilege
            sce.session.add(priv)
        sce.session.commit()
    return {"Authorization": "Bearer %d" % user_id}


@pytest.fixture(scope="module")
def project(fastapi):
    """An imported project, with its first sample and acquisition (= process) ids."""
    prj_id = do_test_import(fastapi, "Parents access %s" % _tag())
    with ProjectsService() as sce:
        sample_id, acquis_id = sce.session.execute(
            select(Sample.sampleid, Acquisition.acquisid)
            .join(Acquisition, Acquisition.acq_sample_id == Sample.sampleid)
            .where(Sample.projid == prj_id)
            .limit(1)
        ).one()
    return prj_id, sample_id, acquis_id


def _set_access(prj_id: int, access: str) -> None:
    with ProjectsService() as sce:
        sce.session.get(Project, prj_id).access = access
        sce.session.commit()


def _recent(fastapi, auth):
    me = fastapi.get("/users/me", headers=auth).json()
    return {p["projid"] for p in me["last_used_projects"]}


def _reads(project):
    """(name, method, url, body) of the read routes, all on the project."""
    prj_id, sample_id, acquis_id = project
    return [
        ("sample", "GET", "/sample/%d" % sample_id, None),
        ("acquisition", "GET", "/acquisition/%d" % acquis_id, None),
        ("process", "GET", "/process/%d" % acquis_id, None),
        ("acquisitions", "GET", "/acquisitions/search?project_id=%d" % prj_id, None),
        ("search", "GET", "/samples/search?project_ids=%d&id_pattern=" % prj_id, None),
        ("map", "POST", "/samples/map_points", {"project_ids": str(prj_id)}),
        ("stats", "GET", "/sample_set/taxo_stats?sample_ids=%d" % sample_id, None),
    ]


# the routes reading one entity mark its project as recent, the searches do not
MARKS_RECENT = {"sample", "acquisition", "process", "acquisitions"}


def _call(fastapi, method, url, body, auth):
    return fastapi.request(method, url, headers=auth, json=body)


@pytest.mark.parametrize(
    "access, privilege, expected",
    [
        (OPEN, "anonymous", status.HTTP_200_OK),
        (PUBLIC, "anonymous", status.HTTP_403_FORBIDDEN),
        (PRIVATE, "anonymous", status.HTTP_403_FORBIDDEN),
        (PRIVATE, None, status.HTTP_403_FORBIDDEN),
        (PUBLIC, None, status.HTTP_200_OK),
        (PRIVATE, "View", status.HTTP_200_OK),
    ],
)
def test_reads(fastapi, project, access, privilege, expected):
    prj_id = project[0]
    _set_access(prj_id, access)
    if privilege == "anonymous":
        auth = ANONYMOUS
    else:
        auth = _user([(prj_id, privilege)] if privilege else [])
    for name, method, url, body in _reads(project):
        rsp = _call(fastapi, method, url, body, auth)
        assert rsp.status_code == expected, (name, rsp.text)
        if expected == status.HTTP_403_FORBIDDEN:
            assert rsp.json() == FORBIDDEN, name
    if auth is not ANONYMOUS:
        assert (prj_id in _recent(fastapi, auth)) == (expected == status.HTTP_200_OK)


@pytest.mark.parametrize("name", sorted(MARKS_RECENT | {"search", "map", "stats"}))
def test_recent_projects(fastapi, project, name):
    prj_id = project[0]
    _set_access(prj_id, PRIVATE)
    auth = _user([(prj_id, "View")])
    method, url, body = [r[1:] for r in _reads(project) if r[0] == name][0]
    rsp = _call(fastapi, method, url, body, auth)
    assert rsp.status_code == status.HTTP_200_OK, rsp.text
    assert (prj_id in _recent(fastapi, auth)) == (name in MARKS_RECENT)


@pytest.mark.parametrize(
    "auth, expected",
    [(ANONYMOUS, status.HTTP_403_FORBIDDEN), ("user", status.HTTP_404_NOT_FOUND)],
)
def test_missing_project(fastapi, project, auth, expected):
    # only a user learns that a project does not exist
    auth = _user() if auth == "user" else auth
    _set_access(project[0], OPEN)
    for url in (
        "/acquisitions/search?project_id=%d" % MISSING_PRJ,
        "/samples/search?project_ids=%d,%d&id_pattern=" % (project[0], MISSING_PRJ),
    ):
        rsp = fastapi.get(url, headers=auth)
        assert rsp.status_code == expected, (url, rsp.text)


@pytest.mark.parametrize(
    "kind, target",
    [("sample", 1), ("acquisition", 2), ("process", 2)],
)
def test_bulk_updates_need_manage(fastapi, project, kind, target):
    prj_id = project[0]
    _set_access(prj_id, OPEN)
    url = "/%s_set/update" % kind
    req = {"target_ids": [project[target]], "updates": []}
    for privilege, expected in (
        ("Annotate", status.HTTP_403_FORBIDDEN),
        ("Manage", status.HTTP_200_OK),
    ):
        auth = _user([(prj_id, privilege)])
        rsp = fastapi.post(url, headers=auth, json=req)
        assert rsp.status_code == expected, (privilege, rsp.text)
    assert fastapi.post(url, json=req).status_code == status.HTTP_403_FORBIDDEN


def test_parents_are_decided_by_access_control(fastapi, project, monkeypatch):
    # an OPEN project is readable by anyone, unless AccessControl says no
    _set_access(project[0], OPEN)
    monkeypatch.setattr(access_control, "decide_project", lambda *a, **k: False)
    for name, method, url, body in _reads(project):
        rsp = _call(fastapi, method, url, body, ANONYMOUS)
        assert rsp.status_code == status.HTTP_403_FORBIDDEN, (name, rsp.text)
