# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2026  Picheral, Colin, Irisson (UPMC-CNRS)
#
# The project-set checks are decided by BO.AccessControl on Resource.projects, all the
# projects at once, the first refused one giving the answer (403, or 404 if missing):
# - collections (CRUD/Collections.py): ADMINISTRATE on every project, to create/update;
#   probed (no error, no recent projects) to list a collection or aggregate properties,
# - object sets (ObjectManager.py): READ for parents/predictions, ADMINISTRATE to erase,
# - taxo recast (BO/TaxoRecast.py): READ or ADMINISTRATE, recent projects untouched.
# They replace PermissionConsistentProjectSet.can_be_administered_by and the
# RightsBO.user_wants loops, with the same HTTP answers.
import uuid

from starlette import status

import BO.AccessControl as access_control
from API_operations.CRUD.Projects import ProjectsService
from DB.Collection import Collection
from DB.Project import Project
from DB.ProjectPrivilege import ProjectPrivilege
from DB.TaxoRecast import RecastOperation
from DB.helpers.ORM import func, select
from tests.credentials import ADMIN_AUTH, ADMIN_USER_ID
from tests.test_classification import query_all_objects
from tests.test_import import create_project, do_test_import

COLLECTION_CREATE_URL = "/collections/create"
COLLECTION_QUERY_URL = "/collections/{collection_id}"
AGGREGATED_URL = "/collections/aggregated_projects_properties?project_ids={ids}"
PARENTS_URL = "/object_set/parents"
PREDICTIONS_URL = "/object_set/predictions"
ERASE_URL = "/object_set/"
TAXORECAST_URL = "/taxo_recast"
PRIVATE, PUBLIC, OPEN = "0", "1", "2"
FORBIDDEN = {"detail": "You can't do this."}


def _tag() -> str:
    return uuid.uuid4().hex[:8]


def _user(privileges=()):
    """A new active user, auth headers and id, with (project id, privilege) pairs."""
    from tests.test_users_with_validation import create_db_user

    tag = _tag()
    user_id = create_db_user(email="pset_%s@test.org" % tag, name="Pset %s" % tag)
    with ProjectsService() as sce:
        for prj_id, privilege in privileges:
            priv = ProjectPrivilege()
            priv.projid, priv.member, priv.privilege = prj_id, user_id, privilege
            sce.session.add(priv)
        sce.session.commit()
    return {"Authorization": "Bearer %d" % user_id}, user_id


def _empty_project(access: str = PRIVATE) -> int:
    return create_project(ADMIN_USER_ID, "Pset %s" % _tag(), access=access)


def _imported_project(fastapi, access: str = PRIVATE) -> int:
    """A project with samples and objects (a collection needs samples)."""
    prj_id = do_test_import(fastapi, "Pset import %s" % _tag())
    with ProjectsService() as sce:
        prj = sce.session.get(Project, prj_id)
        prj.access = access
        sce.session.commit()
    return prj_id


def _recent(fastapi, auth):
    me = fastapi.get("/users/me", headers=auth).json()
    return {p["projid"] for p in me["last_used_projects"]}


def _collection_count() -> int:
    with ProjectsService() as sce:
        return sce.session.scalar(select(func.count(Collection.id)))


def _create_collection(fastapi, auth, prj_ids):
    return fastapi.post(
        COLLECTION_CREATE_URL,
        headers=auth,
        json={"title": "Pset coll %s" % _tag(), "project_ids": prj_ids},
    )


# -- collections -----------------------------------------------------------


def test_collection_create_needs_manage_on_every_project(fastapi):
    managed, annotated = _empty_project(), _empty_project()
    auth, _uid = _user([(managed, "Manage"), (annotated, "Annotate")])
    before = _collection_count()
    rsp = _create_collection(fastapi, auth, [managed, annotated])
    assert rsp.status_code == status.HTTP_403_FORBIDDEN, rsp.text
    assert rsp.json() == FORBIDDEN
    # a missing project, after a managed one, is not found
    rsp = _create_collection(fastapi, auth, [managed, 987654321])
    assert rsp.status_code == status.HTTP_404_NOT_FOUND, rsp.text
    assert _collection_count() == before
    # refused: none of them became recent
    assert managed not in _recent(fastapi, auth)


def test_collection_create_marks_projects_recent(fastapi):
    prj_id = _imported_project(fastapi)
    auth, _uid = _user([(prj_id, "Manage")])
    rsp = _create_collection(fastapi, auth, [prj_id])
    assert rsp.status_code == status.HTTP_200_OK, rsp.text
    assert prj_id in _recent(fastapi, auth)


def test_collection_visible_only_to_managers(fastapi):
    prj_id = _imported_project(fastapi)
    rsp = _create_collection(fastapi, ADMIN_AUTH, [prj_id])
    assert rsp.status_code == status.HTTP_200_OK, rsp.text
    coll_url = COLLECTION_QUERY_URL.format(collection_id=rsp.json())
    agg_url = AGGREGATED_URL.format(ids=prj_id)
    viewer, _vid = _user([(prj_id, "View")])
    manager, _mid = _user([(prj_id, "Manage")])
    # a probe: no error raised, the collection is just not found for a viewer
    assert fastapi.get(coll_url, headers=viewer).status_code == 404
    assert fastapi.get(coll_url, headers=manager).status_code == 200
    rsp = fastapi.get(agg_url, headers=viewer)
    assert rsp.status_code == status.HTTP_200_OK, rsp.text
    assert rsp.json()["can_be_administered"] is False
    rsp = fastapi.get(agg_url, headers=manager)
    assert rsp.json()["can_be_administered"] is True
    # probes do not touch the recent projects
    assert prj_id not in _recent(fastapi, manager)


def test_collections_are_decided_by_access_control(fastapi, monkeypatch):
    # a manager of the project is refused once AccessControl says no
    prj_id = _empty_project()
    auth, _uid = _user([(prj_id, "Manage")])
    monkeypatch.setattr(access_control, "decide_project", lambda *a, **k: False)
    rsp = _create_collection(fastapi, auth, [prj_id])
    assert rsp.status_code == status.HTTP_403_FORBIDDEN


# -- object sets -------------------------------------------------------------


def test_object_set_checks(fastapi):
    prj_id = _imported_project(fastapi)
    obj_ids = query_all_objects(fastapi, ADMIN_AUTH, prj_id)
    assert obj_ids
    outsider, _oid = _user()
    viewer, _vid = _user([(prj_id, "View")])
    annotator, _aid = _user([(prj_id, "Annotate")])
    manager, _mid = _user([(prj_id, "Manage")])
    for url in (PARENTS_URL, PREDICTIONS_URL):
        rsp = fastapi.post(url, headers=outsider, json=obj_ids)
        assert rsp.status_code == status.HTTP_403_FORBIDDEN, (url, rsp.text)
        rsp = fastapi.post(url, headers=viewer, json=obj_ids)
        assert rsp.status_code == status.HTTP_200_OK, (url, rsp.text)
    # read through objects: the project becomes recent, as before
    assert prj_id in _recent(fastapi, viewer)
    rsp = fastapi.request("DELETE", ERASE_URL, headers=annotator, json=obj_ids)
    assert rsp.status_code == status.HTTP_403_FORBIDDEN, rsp.text
    assert query_all_objects(fastapi, ADMIN_AUTH, prj_id) == obj_ids
    rsp = fastapi.request("DELETE", ERASE_URL, headers=manager, json=obj_ids)
    assert rsp.status_code == status.HTTP_200_OK, rsp.text
    assert query_all_objects(fastapi, ADMIN_AUTH, prj_id) == []


def test_object_set_of_two_projects_needs_both(fastapi):
    readable = _imported_project(fastapi, access=OPEN)
    private = _imported_project(fastapi)
    obj_ids = query_all_objects(fastapi, ADMIN_AUTH, readable)[:2]
    obj_ids += query_all_objects(fastapi, ADMIN_AUTH, private)[:2]
    auth, _uid = _user()
    rsp = fastapi.post(PARENTS_URL, headers=auth, json=obj_ids)
    assert rsp.status_code == status.HTTP_403_FORBIDDEN, rsp.text
    assert readable not in _recent(fastapi, auth)


def test_no_object_found_is_not_checked(fastapi):
    auth, _uid = _user()
    rsp = fastapi.post(PARENTS_URL, headers=auth, json=[987654321])
    assert rsp.status_code == status.HTTP_200_OK, rsp.text


# -- taxo recast -------------------------------------------------------------


def test_taxo_recast_on_a_project(fastapi):
    prj_id = _empty_project()
    viewer, _vid = _user([(prj_id, "View")])
    outsider, _oid = _user()
    read = {
        "target_id": prj_id,
        "operation": RecastOperation.dwca_export_emof.value,
        "is_collection": False,
    }
    write = dict(read, recast={"from_to": {"6789": 25828}, "doc": {}})
    rsp = fastapi.get(TAXORECAST_URL, headers=outsider, params=read)
    assert rsp.status_code == status.HTTP_403_FORBIDDEN, rsp.text
    rsp = fastapi.get(TAXORECAST_URL, headers=viewer, params=read)
    assert rsp.status_code == status.HTTP_200_OK, rsp.text
    rsp = fastapi.put(TAXORECAST_URL, headers=viewer, json=write)
    assert rsp.status_code == status.HTTP_403_FORBIDDEN, rsp.text
    rsp = fastapi.get(
        TAXORECAST_URL, headers=viewer, params=dict(read, target_id=987654321)
    )
    assert rsp.status_code == status.HTTP_404_NOT_FOUND, rsp.text
    # recast checks never touch the recent projects
    assert prj_id not in _recent(fastapi, viewer)
