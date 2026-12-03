# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2026  Picheral, Colin, Irisson (UPMC-CNRS)
#
# The application administration routes (admin/Database.py, FilesCleanup.py,
# NightlyJob.py, TechnicalImport.py) are decided by BO.AccessControl: ADMINISTRATE_APP on
# Resource.global_() (Service.require_app_admin), in place of
# RightsBO.user_has_role(APP_ADMINISTRATOR), with the same HTTP answers.
# The image routes are in test_access_image_manager.py.
import uuid

import pytest
from starlette import status

import BO.AccessControl as access_control
from DB.User import UserStatus
from tests.credentials import ADMIN_AUTH, CREATOR_AUTH, USERS_ADMIN_AUTH
from tests.jobs import clear_all_jobs

FORBIDDEN = {"detail": "You can't do this."}
ANONYMOUS: dict = {}
# (method, url) of the routes; none of them does anything when refused
ROUTES = [
    ("GET", "/admin/db/query?q=SELECT%201"),
    ("GET", "/admin/files_cleanup"),
    ("GET", "/admin/nightly"),
    ("POST", "/admin/technical_import?archive_name=none.tar.zst"),
]


@pytest.fixture(autouse=True)
def _cleanup_jobs(database):
    clear_all_jobs()
    yield
    clear_all_jobs()


def _inactive():
    from tests.test_users_with_validation import create_db_user

    tag = uuid.uuid4().hex[:8]
    user_id = create_db_user(
        email="adm_%s@test.org" % tag,
        name="Adm %s" % tag,
        status=UserStatus.inactive.value,
    )
    return {"Authorization": "Bearer %d" % user_id}


@pytest.mark.parametrize("who", ["users_admin", "user", "inactive", "anonymous"])
def test_only_the_app_admin(fastapi, who):
    auth = {
        "users_admin": USERS_ADMIN_AUTH,
        "user": CREATOR_AUTH,
        "anonymous": ANONYMOUS,
    }.get(who) or _inactive()
    for method, url in ROUTES:
        rsp = fastapi.request(method, url, headers=auth)
        assert rsp.status_code == status.HTTP_403_FORBIDDEN, (url, rsp.text)
        if auth is not ANONYMOUS:
            assert rsp.json() == FORBIDDEN, url


def test_app_admin_queries_the_db(fastapi):
    rsp = fastapi.get("/admin/db/query?q=SELECT%201", headers=ADMIN_AUTH)
    assert rsp.status_code == status.HTTP_200_OK, rsp.text


def test_admin_is_decided_by_access_control(fastapi, monkeypatch):
    # the app admin is refused once AccessControl says no
    monkeypatch.setattr(access_control, "decide_global", lambda *a, **k: False)
    for method, url in ROUTES:
        rsp = fastapi.request(method, url, headers=ADMIN_AUTH)
        assert rsp.status_code == status.HTTP_403_FORBIDDEN, (url, rsp.text)
        assert rsp.json() == FORBIDDEN, url
