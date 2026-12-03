# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2026  Picheral, Colin, Irisson (UPMC-CNRS)
#
# The user routes (CRUD/Users.py) ask BO.AccessControl.require_user for the caller's
# active account, in place of RightsBO.get_user_throw, with the same HTTP answers.
# Who may administrate users (Users._current_is_admin) stays in Users.py: business
# logic, not an access rule (ACCESS_CONTROL_INTEGRATION.md §2).
import uuid

import pytest
from starlette import status

import BO.AccessControl as access_control
from DB.User import UserStatus
from tests.credentials import ADMIN_AUTH, ORDINARY_USER2_USER_ID

FORBIDDEN = {"detail": "You can't do this."}


def _user(status_=UserStatus.active.value):
    from tests.test_users_with_validation import create_db_user

    tag = uuid.uuid4().hex[:8]
    user_id = create_db_user(
        email="usr_%s@test.org" % tag, name="Usr %s" % tag, status=status_
    )
    return {"Authorization": "Bearer %d" % user_id}, user_id


def _new_user_body():
    tag = uuid.uuid4().hex[:8]
    return {
        "email": "usr_new_%s@test.org" % tag,
        "name": "Usr new %s" % tag,
        "password": "Password123!",
        "organisation": "Test Org",
        "country": "France",
        "usercreationreason": "Test reason",
    }


def _calls(user_id):
    """(name, method, url, body) of the routes needing the caller's active account."""
    return [
        ("me", "GET", "/users/me", None),
        ("search", "GET", "/users/search?by_name=%25Usr%25", None),
        ("list", "GET", "/users", None),
        ("update", "PUT", "/users/%d" % user_id, None),
        ("create", "POST", "/users/create", _new_user_body()),
        ("activate", "POST", "/users/activate/%d/active" % user_id, {}),
    ]


@pytest.mark.parametrize(
    "status_",
    [UserStatus.inactive.value, UserStatus.blocked.value, UserStatus.pending.value],
)
def test_non_active_caller_is_refused(fastapi, status_):
    auth, user_id = _user(status_)
    for name, method, url, body in _calls(user_id):
        if name == "update":
            body = fastapi.get("/users/%d" % user_id, headers=ADMIN_AUTH).json()
        rsp = fastapi.request(method, url, headers=auth, json=body)
        assert rsp.status_code == status.HTTP_403_FORBIDDEN, (name, rsp.text)


def test_active_caller(fastapi):
    auth, user_id = _user()
    rsp = fastapi.get("/users/me", headers=auth)
    assert rsp.status_code == status.HTTP_200_OK
    assert rsp.json()["id"] == user_id
    rsp = fastapi.get("/users/search?by_name=%25Usr%25", headers=auth)
    assert rsp.status_code == status.HTTP_200_OK
    assert user_id in [u["id"] for u in rsp.json()]
    # not a users admin: nobody listed
    rsp = fastapi.get("/users", headers=auth)
    assert rsp.status_code == status.HTTP_200_OK
    assert rsp.json() == []
    # own record yes, someone else's no
    own = fastapi.get("/users/%d" % user_id, headers=ADMIN_AUTH).json()
    own["name"] = own["name"] + " updated"
    rsp = fastapi.put("/users/%d" % user_id, headers=auth, json=own)
    assert rsp.status_code == status.HTTP_200_OK, rsp.text
    other = fastapi.get("/users/%d" % ORDINARY_USER2_USER_ID, headers=ADMIN_AUTH)
    rsp = fastapi.put(
        "/users/%d" % ORDINARY_USER2_USER_ID, headers=auth, json=other.json()
    )
    assert rsp.status_code == status.HTTP_403_FORBIDDEN
    # only a users admin creates accounts directly
    rsp = fastapi.post("/users/create", headers=auth, json=_new_user_body())
    assert rsp.status_code == status.HTTP_403_FORBIDDEN


def test_admin_caller(fastapi):
    rsp = fastapi.get("/users", headers=ADMIN_AUTH)
    assert rsp.status_code == status.HTTP_200_OK
    assert len(rsp.json()) > 1
    rsp = fastapi.post("/users/create", headers=ADMIN_AUTH, json=_new_user_body())
    assert rsp.status_code == status.HTTP_200_OK, rsp.text


def test_users_are_decided_by_access_control(fastapi, monkeypatch):
    # an active caller is refused once AccessControl finds no active account
    auth, _uid = _user()
    monkeypatch.setattr(
        access_control.Subject, "user", lambda self, session: None
    )
    rsp = fastapi.get("/users/search?by_name=%25Usr%25", headers=auth)
    assert rsp.status_code == status.HTTP_403_FORBIDDEN
    assert rsp.json() == FORBIDDEN
