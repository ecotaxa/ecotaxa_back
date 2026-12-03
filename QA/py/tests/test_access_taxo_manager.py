# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2026  Picheral, Colin, Irisson (UPMC-CNRS)
#
# Adding a taxon to the central taxonomy (TaxoManager.py) is decided by
# BO.AccessControl: CREATE_TAXON, an app admin or a manager of any project, in place of
# RightsBO.user_can_add_taxonomy. The taxonomy server is mocked.
import uuid

import pytest
from starlette import status

import BO.AccessControl as access_control
from API_operations.CRUD.Projects import ProjectsService
from DB.ProjectPrivilege import ProjectPrivilege
from DB.User import UserStatus
from tests.credentials import ADMIN_AUTH, ADMIN_USER_ID
from tests.taxoserver_fixture import mock_taxoserver  # noqa: F401 (fixture)
from tests.test_import import create_project

TAXON_PUT = "/taxon/central"
ADD_WORMS = "/addworms/"
FORBIDDEN = {"detail": "You can't do this."}
ANONYMOUS: dict = {}


def _user(privilege=None, status_=UserStatus.active.value):
    """A new user's auth headers, with the privilege on a new project if given."""
    from tests.test_users_with_validation import create_db_user

    tag = uuid.uuid4().hex[:8]
    user_id = create_db_user(
        email="tx_%s@test.org" % tag, name="Tx %s" % tag, status=status_
    )
    if privilege is not None:
        prj_id = create_project(ADMIN_USER_ID, "Tx %s" % tag)
        with ProjectsService() as sce:
            priv = ProjectPrivilege()
            priv.projid, priv.member, priv.privilege = prj_id, user_id, privilege
            sce.session.add(priv)
            sce.session.commit()
    return {"Authorization": "Bearer %d" % user_id}


def _calls(fastapi, auth):
    """The two routes adding a taxon, their HTTP status."""
    params = {
        "name": "Tx taxon %s" % uuid.uuid4().hex[:6],
        "parent_id": 1,
        "taxotype": "P",
        "creator_email": "creator@test.com",
    }
    put = fastapi.put(TAXON_PUT, params=params, headers=auth)
    worms = fastapi.post(ADD_WORMS, headers=auth, json={"aphia_id": 104251})
    return put, worms


@pytest.mark.parametrize(
    "who, expected",
    [
        ("admin", status.HTTP_200_OK),
        ("Manage", status.HTTP_200_OK),
        ("Annotate", status.HTTP_403_FORBIDDEN),
        ("none", status.HTTP_403_FORBIDDEN),
        ("anonymous", status.HTTP_403_FORBIDDEN),
    ],
)
def test_who_adds_a_taxon(fastapi, mock_taxoserver, who, expected):  # noqa: F811
    if who == "admin":
        auth = ADMIN_AUTH
    elif who == "anonymous":
        auth = ANONYMOUS
    else:
        auth = _user(None if who == "none" else who)
    for rsp in _calls(fastapi, auth):
        assert rsp.status_code == expected, (rsp.request.url, rsp.text)
    if expected == status.HTTP_403_FORBIDDEN:
        assert mock_taxoserver.mock_call.call_count == 0


def test_inactive_manager_is_refused(fastapi, mock_taxoserver):  # noqa: F811
    auth = _user("Manage", status_=UserStatus.inactive.value)
    for rsp in _calls(fastapi, auth):
        assert rsp.status_code == status.HTTP_403_FORBIDDEN, rsp.request.url
    assert mock_taxoserver.mock_call.call_count == 0


def test_taxa_are_decided_by_access_control(
    fastapi, mock_taxoserver, monkeypatch  # noqa: F811
):
    # a project manager is refused once AccessControl says no
    auth = _user("Manage")
    monkeypatch.setattr(access_control, "decide_global", lambda *a, **k: False)
    for rsp in _calls(fastapi, auth):
        assert rsp.status_code == status.HTTP_403_FORBIDDEN, rsp.request.url
        assert rsp.json() == FORBIDDEN
    assert mock_taxoserver.mock_call.call_count == 0
