# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2026  Picheral, Colin, Irisson (UPMC-CNRS)
#
# The image maintenance routes (admin/ImageManager.py) are decided by BO.AccessControl:
# ADMINISTRATE_APP on Resource.global_() (Service.require_app_admin), in place of
# RightsBO.user_has_role(APP_ADMINISTRATOR), with the same HTTP answers.
import uuid

import pytest
from starlette import status

import BO.AccessControl as access_control
from API_operations.CRUD.Projects import ProjectsService
from DB.ProjectPrivilege import ProjectPrivilege
from DB.User import UserStatus
from tests.credentials import ADMIN_AUTH, ADMIN_USER_ID, USERS_ADMIN_AUTH
from tests.test_import import create_project

FORBIDDEN = {"detail": "You can't do this."}


@pytest.fixture(scope="module")
def prj_id(fastapi):
    return create_project(ADMIN_USER_ID, "Img access %s" % uuid.uuid4().hex[:8])


def _urls(prj_id):
    return [
        "/admin/images/%d/digest?max_digests=1" % prj_id,
        "/admin/images/cleanup1?project_id=%d" % prj_id,
    ]


def _user(prj_id, privilege=None, status_=UserStatus.active.value):
    from tests.test_users_with_validation import create_db_user

    tag = uuid.uuid4().hex[:8]
    user_id = create_db_user(
        email="img_%s@test.org" % tag, name="Img %s" % tag, status=status_
    )
    if privilege is not None:
        with ProjectsService() as sce:
            priv = ProjectPrivilege()
            priv.projid, priv.member, priv.privilege = prj_id, user_id, privilege
            sce.session.add(priv)
            sce.session.commit()
    return {"Authorization": "Bearer %d" % user_id}


def test_app_admin_only(fastapi, prj_id):
    for url in _urls(prj_id):
        rsp = fastapi.get(url, headers=ADMIN_AUTH)
        assert rsp.status_code == status.HTTP_200_OK, (url, rsp.text)
        # not even a users admin, nor the project's manager
        for auth in (USERS_ADMIN_AUTH, _user(prj_id, "Manage")):
            rsp = fastapi.get(url, headers=auth)
            assert rsp.status_code == status.HTTP_403_FORBIDDEN, (url, rsp.text)
            assert rsp.json() == FORBIDDEN
        rsp = fastapi.get(url)
        assert rsp.status_code == status.HTTP_403_FORBIDDEN, url


def test_inactive_caller_is_refused(fastapi, prj_id):
    auth = _user(prj_id, status_=UserStatus.inactive.value)
    for url in _urls(prj_id):
        rsp = fastapi.get(url, headers=auth)
        assert rsp.status_code == status.HTTP_403_FORBIDDEN, url


def test_images_are_decided_by_access_control(fastapi, prj_id, monkeypatch):
    # the app admin is refused once AccessControl finds no active account
    monkeypatch.setattr(access_control.Subject, "user", lambda self, session: None)
    for url in _urls(prj_id):
        rsp = fastapi.get(url, headers=ADMIN_AUTH)
        assert rsp.status_code == status.HTTP_403_FORBIDDEN, url
        assert rsp.json() == FORBIDDEN
