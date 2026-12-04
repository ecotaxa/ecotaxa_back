# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2026  Picheral, Colin, Irisson (UPMC-CNRS)
#
# The last RightsBO user and project checks, decided by BO.AccessControl with the same
# HTTP answers: common folder listing, status, taxonomy recast search, taxa
# reclassification stats and history (TaxonomyService), per-project preferences
# (BO/User.py).
import uuid

import pytest
from starlette import status

import BO.AccessControl as access_control
from API_operations.CRUD.Projects import ProjectsService
from DB.ProjectPrivilege import ProjectPrivilege
from DB.User import UserStatus
from tests.credentials import ADMIN_USER_ID
from tests.test_import import create_project

MISSING_PRJ = 987654321
FORBIDDEN = {"detail": "You can't do this."}
PRIVATE, OPEN = "0", "2"
NOT_ACTIVE = [
    UserStatus.inactive.value,
    UserStatus.blocked.value,
    UserStatus.pending.value,
]

COMMON_FILES_URL = "/common_files/?path="
STATUS_URL = "/status"
RECAST_SEARCH_URL = "/taxo_recast/search?operation=project_export"
RECLASSIF_STATS_URL = "/taxa/reclassification_stats?taxa_ids=1"
HISTORY_URL = "/taxa/reclassification_history/%d"
PREFS_URL = "/users/my_preferences/%d?key=cwd"
SET_PREFS_URL = "/users/my_preferences/%d?key=cwd&value=x"


def _user(privileges=(), status_=UserStatus.active.value):
    from tests.test_users_with_validation import create_db_user

    tag = uuid.uuid4().hex[:8]
    user_id = create_db_user(
        email="msc_%s@test.org" % tag, name="Msc %s" % tag, status=status_
    )
    with ProjectsService() as sce:
        for prj_id, privilege in privileges:
            priv = ProjectPrivilege()
            priv.projid, priv.member, priv.privilege = prj_id, user_id, privilege
            sce.session.add(priv)
        sce.session.commit()
    return {"Authorization": "Bearer %d" % user_id}


def _project(access: str) -> int:
    return create_project(ADMIN_USER_ID, "Msc %s" % uuid.uuid4().hex[:8], access=access)


def _recent(fastapi, auth):
    me = fastapi.get("/users/me", headers=auth).json()
    return {p["projid"] for p in me["last_used_projects"]}


# any active user; %d is a project id. Setting a preference was a 500 for a
# non-active user (no RightsThrower on the route), now a 403.
LOGGED_IN_CALLS = [
    ("get", COMMON_FILES_URL),
    ("get", RECAST_SEARCH_URL),
    ("get", RECLASSIF_STATS_URL),
    ("get", PREFS_URL),
    ("put", SET_PREFS_URL),
]
LOGGED_IN_IDS = ["common_files", "recast_search", "reclassif_stats", "get_prefs", "set_prefs"]


def _url(url):
    return url % _project(OPEN) if "%d" in url else url


@pytest.mark.parametrize("method, url", LOGGED_IN_CALLS, ids=LOGGED_IN_IDS)
def test_logged_in(fastapi, method, url):
    url = _url(url)
    rsp = getattr(fastapi, method)(url, headers=_user())
    assert rsp.status_code == status.HTTP_200_OK, rsp.text
    rsp = getattr(fastapi, method)(url)
    assert rsp.status_code == status.HTTP_403_FORBIDDEN, rsp.text


@pytest.mark.parametrize("status_", NOT_ACTIVE)
@pytest.mark.parametrize("method, url", LOGGED_IN_CALLS, ids=LOGGED_IN_IDS)
def test_not_active_user(fastapi, method, url, status_):
    url = _url(url)
    rsp = getattr(fastapi, method)(url, headers=_user(status_=status_))
    assert rsp.status_code == status.HTTP_403_FORBIDDEN, rsp.text
    assert rsp.json() == FORBIDDEN


def test_status(fastapi):
    rsp = fastapi.get(STATUS_URL)
    assert rsp.text == "UP!"
    rsp = fastapi.get(STATUS_URL, headers=_user(status_=UserStatus.blocked.value))
    assert rsp.text == "Who?"
    rsp = fastapi.get(STATUS_URL, headers=_user())
    assert rsp.text.startswith("Config dump:")


@pytest.mark.parametrize(
    "access, privilege, expected",
    [
        (OPEN, None, status.HTTP_200_OK),
        (PRIVATE, None, status.HTTP_403_FORBIDDEN),
        (PRIVATE, "View", status.HTTP_200_OK),
    ],
)
def test_history_user(fastapi, access, privilege, expected):
    prj_id = _project(access)
    auth = _user([(prj_id, privilege)] if privilege else [])
    rsp = fastapi.get(HISTORY_URL % prj_id, headers=auth)
    assert rsp.status_code == expected, rsp.text
    # a history is not an access to the project
    assert prj_id not in _recent(fastapi, auth)


@pytest.mark.parametrize(
    "access, expected",
    [(OPEN, status.HTTP_200_OK), (PRIVATE, status.HTTP_403_FORBIDDEN)],
)
def test_history_anonymous(fastapi, access, expected):
    rsp = fastapi.get(HISTORY_URL % _project(access))
    assert rsp.status_code == expected, rsp.text


def test_history_missing_project(fastapi):
    rsp = fastapi.get(HISTORY_URL % MISSING_PRJ, headers=_user())
    assert rsp.status_code == status.HTTP_404_NOT_FOUND, rsp.text
    # anonymous: refused before the project lookup
    rsp = fastapi.get(HISTORY_URL % MISSING_PRJ)
    assert rsp.status_code == status.HTTP_403_FORBIDDEN, rsp.text


def test_history_not_active_user(fastapi):
    auth = _user(status_=UserStatus.inactive.value)
    rsp = fastapi.get(HISTORY_URL % _project(OPEN), headers=auth)
    assert rsp.status_code == status.HTTP_403_FORBIDDEN, rsp.text
    rsp = fastapi.get(HISTORY_URL % MISSING_PRJ, headers=auth)
    assert rsp.status_code == status.HTTP_403_FORBIDDEN, rsp.text


def test_history_is_decided_by_access_control(fastapi, monkeypatch):
    prj_id = _project(OPEN)
    monkeypatch.setattr(access_control, "decide_project", lambda *a, **k: False)
    rsp = fastapi.get(HISTORY_URL % prj_id, headers=_user())
    assert rsp.status_code == status.HTTP_403_FORBIDDEN
