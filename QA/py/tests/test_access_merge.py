# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2026  Picheral, Colin, Irisson (UPMC-CNRS)
#
# Merging projects (Merge.py) is decided by BO.AccessControl: ADMINISTRATE on the
# destination, then on the source, with the same HTTP answers and recent projects as
# the RightsBO checks they replace.
import uuid

import pytest
from starlette import status

import BO.AccessControl as access_control
from API_operations.CRUD.Projects import ProjectsService
from DB.ProjectPrivilege import ProjectPrivilege
from tests.credentials import ADMIN_USER_ID
from tests.test_import import create_project

MERGE_URL = "/projects/%d/merge?source_project_id=%d&dry_run=true"
MISSING_PRJ = 987654321
FORBIDDEN = {"detail": "You can't do this."}


def _user(privileges=()):
    from tests.test_users_with_validation import create_db_user

    tag = uuid.uuid4().hex[:8]
    user_id = create_db_user(email="mrg_%s@test.org" % tag, name="Mrg %s" % tag)
    with ProjectsService() as sce:
        for prj_id, privilege in privileges:
            priv = ProjectPrivilege()
            priv.projid, priv.member, priv.privilege = prj_id, user_id, privilege
            sce.session.add(priv)
        sce.session.commit()
    return {"Authorization": "Bearer %d" % user_id}


def _project() -> int:
    return create_project(ADMIN_USER_ID, "Mrg %s" % uuid.uuid4().hex[:8], access="2")


def _recent(fastapi, auth):
    me = fastapi.get("/users/me", headers=auth).json()
    return {p["projid"] for p in me["last_used_projects"]}


@pytest.mark.parametrize(
    "dest_priv, src_priv, expected, recent",
    [
        ("Manage", "Manage", status.HTTP_200_OK, {"dest", "src"}),
        # the destination is checked, and becomes recent, before the source is refused
        ("Manage", "Annotate", status.HTTP_403_FORBIDDEN, {"dest"}),
        ("Annotate", "Manage", status.HTTP_403_FORBIDDEN, set()),
        (None, None, status.HTTP_403_FORBIDDEN, set()),
    ],
)
def test_merge_needs_manage_on_both(fastapi, dest_priv, src_priv, expected, recent):
    dest, src = _project(), _project()
    privs = [(p, v) for p, v in ((dest, dest_priv), (src, src_priv)) if v]
    auth = _user(privs)
    rsp = fastapi.post(MERGE_URL % (dest, src), headers=auth)
    assert rsp.status_code == expected, rsp.text
    if expected == status.HTTP_403_FORBIDDEN:
        assert rsp.json() == FORBIDDEN
    named = {"dest": dest, "src": src}
    assert _recent(fastapi, auth) & {dest, src} == {named[r] for r in recent}


def test_missing_project(fastapi):
    dest = _project()
    auth = _user([(dest, "Manage")])
    rsp = fastapi.post(MERGE_URL % (dest, MISSING_PRJ), headers=auth)
    assert rsp.status_code == status.HTTP_404_NOT_FOUND, rsp.text
    rsp = fastapi.post(MERGE_URL % (MISSING_PRJ, dest), headers=auth)
    assert rsp.status_code == status.HTTP_404_NOT_FOUND, rsp.text


def test_anonymous(fastapi):
    dest, src = _project(), _project()
    rsp = fastapi.post(MERGE_URL % (dest, src))
    assert rsp.status_code == status.HTTP_403_FORBIDDEN


def test_merge_is_decided_by_access_control(fastapi, monkeypatch):
    # a manager of both is refused once AccessControl says no
    dest, src = _project(), _project()
    auth = _user([(dest, "Manage"), (src, "Manage")])
    monkeypatch.setattr(access_control, "decide_project", lambda *a, **k: False)
    rsp = fastapi.post(MERGE_URL % (dest, src), headers=auth)
    assert rsp.status_code == status.HTTP_403_FORBIDDEN
