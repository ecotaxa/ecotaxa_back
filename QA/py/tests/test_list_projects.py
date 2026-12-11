# -*- coding: utf-8 -*-
from starlette import status

from tests.credentials import ADMIN_AUTH, USER_AUTH, ADMIN_USER_ID
from tests.test_import import create_project

PROJECTS_URL = "/projects"
PROJECTS_SEARCH_URL = "/projects/search"

# TODO: Create some projects first


def test_list_projects_basic(fastapi):
    # Test as regular user
    rsp = fastapi.get(PROJECTS_URL, headers=USER_AUTH)
    assert rsp.status_code == status.HTTP_200_OK
    results = rsp.json()
    assert isinstance(results, list)
    if results:
        project = results[0]
        assert "projid" in project
        assert "title" in project


def test_list_projects_admin(fastapi):
    # Test as admin
    rsp = fastapi.get(PROJECTS_URL, headers=ADMIN_AUTH)
    assert rsp.status_code == status.HTTP_200_OK
    results = rsp.json()
    assert isinstance(results, list)


def test_list_projects_public(fastapi):
    # Public variation
    rsp = fastapi.get(PROJECTS_URL)
    assert rsp.status_code == status.HTTP_200_OK
    results = rsp.json()
    assert isinstance(results, list)


def test_search_projects_public(fastapi):
    # Public variation
    rsp = fastapi.get(PROJECTS_SEARCH_URL)
    assert rsp.status_code == status.HTTP_200_OK
    results = rsp.json()
    assert isinstance(results, list)


def test_search_projects_public_fields(fastapi):
    # Anonymous search returns identification, instrument and counts fields, but no members
    prj_id = create_project(
        ADMIN_USER_ID, "Anonymously visible project", instrument="UVP6", access="2"
    )
    rsp = fastapi.get(
        PROJECTS_SEARCH_URL, params={"title_filter": "Anonymously visible"}
    )
    assert rsp.status_code == status.HTTP_200_OK
    results = rsp.json()
    assert len(results) == 1
    project = results[0]
    assert project["projid"] == prj_id
    assert project["title"] == "Anonymously visible project"
    for field in (
        "access",
        "status",
        "instrument",
        "instrument_url",
        "objcount",
        "pctvalidated",
        "pctclassified",
    ):
        assert field in project, field
    for field in ("managers", "annotators", "viewers", "contact"):
        assert field not in project, field


def test_anonymous_list_projects_by_ids(fastapi):
    # Was a 500: the ids were compared as strings with the integer projid column
    first = create_project(ADMIN_USER_ID, "Anon list by ids 1", access="2")
    second = create_project(ADMIN_USER_ID, "Anon list by ids 2", access="2")
    rsp = fastapi.get(PROJECTS_URL, params={"project_ids": "%d, %d" % (first, second)})
    assert rsp.status_code == status.HTTP_200_OK
    assert {p["projid"] for p in rsp.json()} == {first, second}


def test_anonymous_lists_open_projects_only(fastapi):
    # Anonymous callers may read OPEN projects only, so only those are listed:
    # a PUBLIC project is listed for any logged-in user, not for them.
    public_id = create_project(ADMIN_USER_ID, "Anon listing PUBLIC", access="1")
    open_id = create_project(ADMIN_USER_ID, "Anon listing OPEN", access="2")
    rsp = fastapi.get(PROJECTS_SEARCH_URL, params={"title_filter": "Anon listing"})
    assert rsp.status_code == status.HTTP_200_OK
    assert [p["projid"] for p in rsp.json()] == [open_id]
    # a logged-in user lists both
    rsp = fastapi.get(
        PROJECTS_SEARCH_URL,
        params={"title_filter": "Anon listing", "not_granted": True},
        headers=USER_AUTH,
    )
    assert {p["projid"] for p in rsp.json()} == {public_id, open_id}


def test_list_projects_filtering(fastapi):
    # Get all projects first to get some IDs
    rsp = fastapi.get(PROJECTS_URL, headers=ADMIN_AUTH)
    results = rsp.json()
    if len(results) >= 2:
        ids = [str(results[0]["projid"]), str(results[1]["projid"])]
        ids_str = ",".join(ids)

        params = {"project_ids": ids_str}
        rsp = fastapi.get(PROJECTS_URL, headers=ADMIN_AUTH, params=params)
        assert rsp.status_code == status.HTTP_200_OK
        filtered_results = rsp.json()
        assert len(filtered_results) == 2
        returned_ids = [str(p["projid"]) for p in filtered_results]
        for id_ in ids:
            assert id_ in returned_ids


def test_list_projects_pagination(fastapi):
    # Test with window_size=1
    params = {"window_size": 1}
    rsp = fastapi.get(PROJECTS_URL, headers=ADMIN_AUTH, params=params)
    assert rsp.status_code == status.HTTP_200_OK
    results = rsp.json()
    assert len(results) <= 1

    # Test with window_start
    params = {"window_start": 1, "window_size": 1}
    rsp = fastapi.get(PROJECTS_URL, headers=ADMIN_AUTH, params=params)
    assert rsp.status_code == status.HTTP_200_OK


def test_list_projects_for_managing(fastapi):
    params = {"for_managing": True}
    rsp = fastapi.get(PROJECTS_URL, headers=USER_AUTH, params=params)
    assert rsp.status_code == status.HTTP_200_OK
    results = rsp.json()
    assert isinstance(results, list)
