# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2026  Picheral, Colin, Irisson (UPMC-CNRS)
#
# The guest routes (CRUD/Guests.py) ask BO.AccessControl.require_user for the caller's
# active account (Service.active_user), in place of RightsBO.get_user_throw, with the
# same HTTP answers. Who may manage guests (a manager of a project in a collection,
# Guests._is_manager_throw) stays in Guests.py.
import uuid

import pytest
from starlette import status

import BO.AccessControl as access_control
from DB.User import UserStatus
from tests.credentials import ADMIN_AUTH

FORBIDDEN = {"detail": "You can't do this."}
NOT_A_MANAGER = {"detail": ["Not authorized"]}


def _tag() -> str:
    return uuid.uuid4().hex[:8]


def _user(status_=UserStatus.active.value):
    from tests.test_users_with_validation import create_db_user

    tag = _tag()
    user_id = create_db_user(
        email="gst_%s@test.org" % tag, name="Gst %s" % tag, status=status_
    )
    return {"Authorization": "Bearer %d" % user_id}


def _guest_body():
    tag = _tag()
    return {
        "id": None,
        "email": "gst_new_%s@test.org" % tag,
        "name": "Gst %s" % tag,
        "organisation": "Test Org",
    }


@pytest.fixture(scope="module")
def guest_id(fastapi):
    rsp = fastapi.post("/guests/create", headers=ADMIN_AUTH, json=_guest_body())
    assert rsp.status_code == status.HTTP_200_OK, rsp.text
    return rsp.json()


def _calls(guest_id, body):
    """(name, method, url, body) of every guest route."""
    return [
        ("list", "GET", "/guests?ids=%d" % guest_id, None),
        ("search", "GET", "/guests/search?by_name=%25Gst%25", None),
        ("get", "GET", "/guests/%d" % guest_id, None),
        ("update", "PUT", "/guests/%d" % guest_id, body),
        ("create", "POST", "/guests/create", _guest_body()),
    ]


def _guest(fastapi, guest_id):
    return fastapi.get("/guests/%d" % guest_id, headers=ADMIN_AUTH).json()


@pytest.mark.parametrize(
    "status_",
    [UserStatus.inactive.value, UserStatus.blocked.value, UserStatus.pending.value],
)
def test_non_active_caller_is_refused(fastapi, guest_id, status_):
    auth = _user(status_)
    for name, method, url, body in _calls(guest_id, _guest(fastapi, guest_id)):
        rsp = fastapi.request(method, url, headers=auth, json=body)
        assert rsp.status_code == status.HTTP_403_FORBIDDEN, (name, rsp.text)


def test_active_non_manager_is_refused(fastapi, guest_id):
    # an active account, but no Manage on a project in a collection
    auth = _user()
    for name, method, url, body in _calls(guest_id, _guest(fastapi, guest_id)):
        rsp = fastapi.request(method, url, headers=auth, json=body)
        assert rsp.status_code == status.HTTP_403_FORBIDDEN, (name, rsp.text)
        assert rsp.json() == NOT_A_MANAGER, name


def test_admin(fastapi, guest_id):
    for name, method, url, body in _calls(guest_id, _guest(fastapi, guest_id)):
        rsp = fastapi.request(method, url, headers=ADMIN_AUTH, json=body)
        assert rsp.status_code == status.HTTP_200_OK, (name, rsp.text)


def test_guests_are_decided_by_access_control(fastapi, guest_id, monkeypatch):
    # the app admin is refused once AccessControl finds no active account
    monkeypatch.setattr(access_control.Subject, "user", lambda self, session: None)
    rsp = fastapi.get("/guests/%d" % guest_id, headers=ADMIN_AUTH)
    assert rsp.status_code == status.HTTP_403_FORBIDDEN
    assert rsp.json() == FORBIDDEN
