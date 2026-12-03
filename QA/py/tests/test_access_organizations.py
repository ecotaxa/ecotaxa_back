# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2026  Picheral, Colin, Irisson (UPMC-CNRS)
#
# The organization routes (CRUD/Organizations.py) ask BO.AccessControl.require_user for
# the caller's active account (Service.active_user), in place of
# RightsBO.get_user_throw, with the same HTTP answers. Who may list or update
# organizations (a manager of a project in a collection) stays in Organizations.py.
import uuid

import pytest
from starlette import status

import BO.AccessControl as access_control
from DB.User import UserStatus
from providers.EDMO import EDMOFetcher
from tests.credentials import ADMIN_AUTH

FORBIDDEN = {"detail": "You can't do this."}
NOT_A_MANAGER = {"detail": ["Not authorized"]}


@pytest.fixture(autouse=True)
def no_edmo(mocker):
    """No access to the real EDMO, nothing found there"""
    return mocker.patch.object(EDMOFetcher, "_query", return_value=[])


def _tag() -> str:
    return uuid.uuid4().hex[:8]


def _user(status_=UserStatus.active.value):
    from tests.test_users_with_validation import create_db_user

    tag = _tag()
    user_id = create_db_user(
        email="org_%s@test.org" % tag, name="Org %s" % tag, status=status_
    )
    return {"Authorization": "Bearer %d" % user_id}


def _org_body(org_id=-1):
    return {"id": org_id, "name": "Org access %s" % _tag(), "directories": ""}


@pytest.fixture(scope="module")
def org_id(fastapi):
    rsp = fastapi.post("/organizations/create", headers=ADMIN_AUTH, json=_org_body())
    assert rsp.status_code == status.HTTP_200_OK, rsp.text
    return rsp.json()


def _calls(org_id):
    """(name, method, url, body) of the routes needing the caller's active account."""
    return [
        ("list", "GET", "/organizations?ids=%d" % org_id, None),
        ("edmo", "GET", "/organizations/edmo_search?name=Ocean", None),
        ("create", "POST", "/organizations/create", _org_body()),
        ("update", "PUT", "/organizations/%d" % org_id, _org_body(org_id)),
    ]


@pytest.mark.parametrize(
    "status_",
    [UserStatus.inactive.value, UserStatus.blocked.value, UserStatus.pending.value],
)
def test_non_active_caller_is_refused(fastapi, org_id, status_):
    auth = _user(status_)
    for name, method, url, body in _calls(org_id):
        rsp = fastapi.request(method, url, headers=auth, json=body)
        assert rsp.status_code == status.HTTP_403_FORBIDDEN, (name, rsp.text)


def test_active_caller(fastapi, org_id):
    auth = _user()
    expected = {
        # any active user
        "edmo": status.HTTP_200_OK,
        "create": status.HTTP_200_OK,
        # a manager of a project in a collection only
        "list": status.HTTP_403_FORBIDDEN,
        "update": status.HTTP_403_FORBIDDEN,
    }
    for name, method, url, body in _calls(org_id):
        rsp = fastapi.request(method, url, headers=auth, json=body)
        assert rsp.status_code == expected[name], (name, rsp.text)
        if expected[name] == status.HTTP_403_FORBIDDEN:
            assert rsp.json() == NOT_A_MANAGER, name


def test_admin(fastapi, org_id):
    for name, method, url, body in _calls(org_id):
        rsp = fastapi.request(method, url, headers=ADMIN_AUTH, json=body)
        assert rsp.status_code == status.HTTP_200_OK, (name, rsp.text)


def test_organizations_are_decided_by_access_control(fastapi, org_id, monkeypatch):
    # the app admin is refused once AccessControl finds no active account
    monkeypatch.setattr(access_control.Subject, "user", lambda self, session: None)
    for name, method, url, body in _calls(org_id):
        rsp = fastapi.request(method, url, headers=ADMIN_AUTH, json=body)
        assert rsp.status_code == status.HTTP_403_FORBIDDEN, (name, rsp.text)
        assert rsp.json() == FORBIDDEN, name
