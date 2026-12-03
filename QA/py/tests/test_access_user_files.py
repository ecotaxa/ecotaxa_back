# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2026  Picheral, Colin, Irisson (UPMC-CNRS)
#
# The private files routes (UserFilesFolder.py) ask BO.AccessControl.require_user for
# the caller's active account (Service.active_user), in place of
# RightsBO.get_user_throw, with the same HTTP answers. Each user only sees their own
# folder.
import io
import uuid

import pytest
from starlette import status

import BO.AccessControl as access_control
from DB.User import UserStatus

FORBIDDEN = {"detail": "You can't do this."}


def _user(status_=UserStatus.active.value):
    from tests.test_users_with_validation import create_db_user

    tag = uuid.uuid4().hex[:8]
    user_id = create_db_user(
        email="uf_%s@test.org" % tag, name="Uf %s" % tag, status=status_
    )
    return {"Authorization": "Bearer %d" % user_id}


def _calls():
    """(name, method, url, kwargs) of every private files route, in a working order.
    In a new directory: user ids restart with the test DB, their folders stay."""
    d = "dir_%s" % uuid.uuid4().hex[:8]
    return [
        ("create", "POST", "/user_files/create/", {"data": {"source_path": d}}),
        (
            "put",
            "POST",
            "/user_files/",
            {
                "data": {"path": d + "/f.txt"},
                "files": {"file": ("f.txt", io.BytesIO(b"x"))},
            },
        ),
        ("list", "GET", "/user_files/" + d, {}),
        (
            "move",
            "POST",
            "/user_files/mv/",
            {"data": {"source_path": d + "/f.txt", "dest_path": d + "/g.txt"}},
        ),
        (
            "remove",
            "POST",
            "/user_files/rm/",
            {"data": {"source_path": d + "/g.txt"}},
        ),
    ]


@pytest.mark.parametrize(
    "status_",
    [UserStatus.inactive.value, UserStatus.blocked.value, UserStatus.pending.value],
)
def test_non_active_caller_is_refused(fastapi, status_):
    auth = _user(status_)
    for name, method, url, kwargs in _calls():
        rsp = fastapi.request(method, url, headers=auth, **kwargs)
        assert rsp.status_code == status.HTTP_403_FORBIDDEN, (name, rsp.text)


def test_active_caller(fastapi):
    auth = _user()
    calls = _calls()
    for name, method, url, kwargs in calls:
        rsp = fastapi.request(method, url, headers=auth, **kwargs)
        assert rsp.status_code == status.HTTP_200_OK, (name, rsp.text)
    # in one's own folder only
    rsp = fastapi.get(calls[2][2], headers=_user())
    assert rsp.status_code == status.HTTP_404_NOT_FOUND


def test_user_files_are_decided_by_access_control(fastapi, monkeypatch):
    # an active caller is refused once AccessControl finds no active account
    auth = _user()
    monkeypatch.setattr(access_control.Subject, "user", lambda self, session: None)
    for name, method, url, kwargs in _calls():
        rsp = fastapi.request(method, url, headers=auth, **kwargs)
        assert rsp.status_code == status.HTTP_403_FORBIDDEN, (name, rsp.text)
        assert rsp.json() == FORBIDDEN, name
