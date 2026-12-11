# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2026  Picheral, Colin, Irisson (UPMC-CNRS)
#
# The collection routes are decided by BO.AccessControl on Resource.collection
# (COLLECTION_ACCESS_PLAN.md):
# - READ (get, list, search): app admin, Manage on every project, or associate user,
# - ADMINISTRATE (update, patch, delete, DwC export): app admin or Manage on every project.
# CollectionModel.can_be_administered tells the caller which ones it may change.
import uuid

import pytest
from starlette import status

import BO.AccessControl as access_control
from API_operations.CRUD.Projects import ProjectsService
from DB.Project import Project
from DB.ProjectPrivilege import ProjectPrivilege
from DB.User import UserStatus
from tests.credentials import ADMIN_AUTH
from tests.test_import import do_test_import

COLLECTION_CREATE_URL = "/collections/create"
COLLECTION_URL = "/collections/{collection_id}"
COLLECTION_LIST_URL = "/collections"
COLLECTION_SEARCH_URL = "/collections/search"
DWC_EXPORT_URL = "/collections/export/darwin_core"
FORBIDDEN = {"detail": "You can't do this."}
PRIVATE = "0"


def _tag() -> str:
    return uuid.uuid4().hex[:8]


def _user(privileges=(), user_status: int = UserStatus.active.value):
    """A new user, auth headers and id, with (project id, privilege) pairs."""
    from tests.test_users_with_validation import create_db_user

    tag = _tag()
    user_id = create_db_user(
        email="coll_acc_%s@test.org" % tag,
        name="Coll access %s" % tag,
        status=user_status,
    )
    with ProjectsService() as sce:
        for prj_id, privilege in privileges:
            priv = ProjectPrivilege()
            priv.projid, priv.member, priv.privilege = prj_id, user_id, privilege
            sce.session.add(priv)
        sce.session.commit()
    return {"Authorization": "Bearer %d" % user_id}, user_id


@pytest.fixture(scope="module")
def prj_id(fastapi):
    """A PRIVATE project with samples (a collection needs samples)."""
    ret = do_test_import(fastapi, "Acl collection prj %s" % _tag())
    with ProjectsService() as sce:
        sce.session.get(Project, ret).access = PRIVATE
        sce.session.commit()
    return ret


@pytest.fixture
def coll(fastapi, prj_id):
    """A collection of the project, with an associate user and a creator user, and
    users: manager of the project, associate, creator, viewer of the project."""
    title = "Acl collection %s" % _tag()
    rsp = fastapi.post(
        COLLECTION_CREATE_URL,
        headers=ADMIN_AUTH,
        json={"title": title, "project_ids": [prj_id]},
    )
    assert rsp.status_code == status.HTTP_200_OK, rsp.text
    coll_id = rsp.json()
    users = {
        "manager": _user([(prj_id, "Manage")]),
        "associate": _user(),
        "creator": _user(),
        "viewer": _user([(prj_id, "View")]),
        "plain": _user(),
    }
    rsp = fastapi.patch(
        COLLECTION_URL.format(collection_id=coll_id),
        headers=ADMIN_AUTH,
        json={
            "associate_users": [users["associate"][1]],
            "creator_users": [users["creator"][1]],
            "display_order": {
                "creators": ["%d_u" % users["creator"][1]],
                "associates": ["%d_u" % users["associate"][1]],
            },
        },
    )
    assert rsp.status_code == status.HTTP_200_OK, rsp.text
    auths = {name: auth for name, (auth, _uid) in users.items()}
    auths["admin"] = ADMIN_AUTH
    return coll_id, title, auths


def _get(fastapi, coll_id, auth):
    return fastapi.get(COLLECTION_URL.format(collection_id=coll_id), headers=auth)


def _listed(fastapi, coll_id, title, auth):
    """(in list, in search) and the can_be_administered flags seen there."""
    out = []
    for url, params in (
        (COLLECTION_LIST_URL, {"collection_ids": str(coll_id)}),
        (COLLECTION_SEARCH_URL, {"title": title}),
    ):
        rsp = fastapi.get(url, headers=auth, params=params)
        assert rsp.status_code == status.HTTP_200_OK, rsp.text
        out.append([c["can_be_administered"] for c in rsp.json() if c["id"] == coll_id])
    return out


READERS = {"manager": True, "associate": False, "admin": True}  # -> can_be_administered
NON_READERS = ("creator", "viewer", "plain")


def test_read_by_managers_and_associates(fastapi, coll):
    coll_id, title, auths = coll
    for name, administrable in READERS.items():
        rsp = _get(fastapi, coll_id, auths[name])
        assert rsp.status_code == status.HTTP_200_OK, (name, rsp.text)
        assert rsp.json()["can_be_administered"] is administrable, name
        assert _listed(fastapi, coll_id, title, auths[name]) == [
            [administrable],
            [administrable],
        ], name
    for name in NON_READERS:
        assert _get(fastapi, coll_id, auths[name]).status_code == 404, name
        assert _listed(fastapi, coll_id, title, auths[name]) == [[], []], name


def test_by_title_has_no_rights_flag(fastapi, coll):
    coll_id, title, auths = coll
    rsp = fastapi.get("/collections/by_title", params={"q": title})
    assert rsp.status_code == status.HTTP_200_OK, rsp.text
    assert rsp.json()["can_be_administered"] is False


def test_associate_cannot_change(fastapi, coll):
    coll_id, title, auths = coll
    url = COLLECTION_URL.format(collection_id=coll_id)
    for name in ("associate",) + NON_READERS:
        auth = auths[name]
        rsp = fastapi.patch(url, headers=auth, json={"citation": "changed"})
        assert rsp.status_code == status.HTTP_404_NOT_FOUND, (name, rsp.text)
        rsp = fastapi.delete(url, headers=auth)
        assert rsp.status_code == status.HTTP_404_NOT_FOUND, (name, rsp.text)
        rsp = fastapi.post(
            DWC_EXPORT_URL, headers=auth, json={"collection_id": coll_id, "dry_run": True}
        )
        assert rsp.status_code == status.HTTP_403_FORBIDDEN, (name, rsp.text)
        assert rsp.json() == FORBIDDEN
    assert _get(fastapi, coll_id, ADMIN_AUTH).json()["citation"] != "changed"


def test_manager_changes(fastapi, coll):
    coll_id, title, auths = coll
    url = COLLECTION_URL.format(collection_id=coll_id)
    rsp = fastapi.patch(url, headers=auths["manager"], json={"citation": "changed"})
    assert rsp.status_code == status.HTTP_200_OK, rsp.text
    assert _get(fastapi, coll_id, ADMIN_AUTH).json()["citation"] == "changed"
    # permission passed, the PRIVATE project stops the export
    rsp = fastapi.post(
        DWC_EXPORT_URL,
        headers=auths["manager"],
        json={"collection_id": coll_id, "dry_run": True},
    )
    assert rsp.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, rsp.text
    rsp = fastapi.delete(url, headers=auths["manager"])
    assert rsp.status_code == status.HTTP_200_OK, rsp.text
    assert _get(fastapi, coll_id, ADMIN_AUTH).status_code == 404


def test_missing_collection_is_not_found(fastapi, coll):
    _coll_id, _title, auths = coll
    for name in ("manager", "plain", "admin"):
        assert _get(fastapi, 987654321, auths[name]).status_code == 404, name


def test_inactive_associate_is_refused(fastapi, prj_id, coll):
    coll_id, _title, _auths = coll
    auth, uid = _user(user_status=UserStatus.inactive.value)
    rsp = fastapi.patch(
        COLLECTION_URL.format(collection_id=coll_id),
        headers=ADMIN_AUTH,
        json={
            "associate_users": [uid],
            "display_order": {"creators": [], "associates": ["%d_u" % uid]},
        },
    )
    assert rsp.status_code == status.HTTP_200_OK, rsp.text
    assert _get(fastapi, coll_id, auth).status_code == 404


def test_collections_are_decided_by_access_control(fastapi, coll, monkeypatch):
    coll_id, _title, auths = coll
    monkeypatch.setattr(
        access_control.AccessControl,
        "_decide_collection",
        lambda self, subject, action, resource: access_control.Decision(
            False, reason=access_control.NOT_AUTHORIZED
        ),
    )
    assert _get(fastapi, coll_id, auths["manager"]).status_code == 404
    rsp = fastapi.post(
        DWC_EXPORT_URL,
        headers=auths["manager"],
        json={"collection_id": coll_id, "dry_run": True},
    )
    assert rsp.status_code == status.HTTP_403_FORBIDDEN
