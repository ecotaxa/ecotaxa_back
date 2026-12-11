import logging

# noinspection PyPackageRequirements
import pytest
from starlette import status

from tests.credentials import (
    ADMIN_AUTH,
    CREATOR_AUTH,
    ORDINARY_USER2_USER_ID,
    ORDINARY_USER3_USER_ID,
    REAL_USER_ID,
)
from tests.test_export import OBJECT_SET_GENERAL_EXPORT_URL
from tests.test_fastapi import PROJECT_QUERY_URL, USER_ME_URL
from tests.jobs import get_job_and_wait_until_ok
from tests.test_import import do_test_import
from tests.test_update_prj import PROJECT_UPDATE_URL

PROJECT_EXPORT_EMODNET_URL = "/export/darwin_core?dry_run=False"

COLLECTION_LIST_URL = "/collections"
COLLECTION_CREATE_URL = "/collections/create"
COLLECTION_QUERY_URL = "/collections/{collection_id}"
COLLECTION_SEARCH_URL = "/collections/search?title={title}"
COLLECTION_EXACT_QUERY_URL = "/collections/by_short_title?q={short_title}"
COLLECTION_UPDATE_URL = "/collections/{collection_id}"
COLLECTION_DELETE_URL = "/collections/{collection_id}"
PROJECT_COLLECTIONS_URL = "/projects/{project_id}/collections"

INSTRUMENT_QUERY_URL = "/instruments/?project_ids={project_id}"


@pytest.mark.parametrize("who", [ADMIN_AUTH, CREATOR_AUTH])
def test_collection_lifecycle(fastapi, who):

    # Admin (always) imports the project
    prj_id = do_test_import(
        fastapi,
        "Collection project 1 " + who["Authorization"],
        instrument="Other scanner",
    )

    # Small instrument 'list' test
    url = INSTRUMENT_QUERY_URL.format(project_id=prj_id)
    rsp = fastapi.get(url)
    assert rsp.status_code == status.HTTP_200_OK
    assert rsp.json() == ["Other scanner"]

    # All instruments 'list' test
    url = INSTRUMENT_QUERY_URL.format(project_id="all")
    rsp = fastapi.get(url)
    assert rsp.status_code == status.HTTP_200_OK
    assert rsp.json() == [
        "?",
        "AMNIS",
        "CPICS",
        "CytoSense",
        "FastCam",
        "FlowCam",
        "FlowCam macro",
        "IFCB",
        "ISIIS",
        "LISST-Holo",
        "Loki",
        "Other camera",
        "Other flowcytometer",
        "Other microscope",
        "Other scanner",
        "PlanktoScope",
        "Plankton Imager",
        "UVP5HD",
        "UVP5SD",
        "UVP5Z",
        "UVP6",
        "VPR",
        "ZooCam",
        "Zooscan",
        "eHFCM",
    ]

    regrant_if_needed(fastapi, prj_id, who)

    # And creates a collection with it
    url = COLLECTION_CREATE_URL
    rsp = fastapi.post(
        url,
        headers=who,
        json={"title": "Test collection", "project_ids": [prj_id]},
    )
    assert rsp.status_code == status.HTTP_200_OK
    coll_id = rsp.json()

    # Faulty re-read
    url = COLLECTION_QUERY_URL.format(collection_id=-1)
    rsp = fastapi.get(url)
    assert rsp.status_code == status.HTTP_403_FORBIDDEN

    # Re-read
    url = COLLECTION_QUERY_URL.format(collection_id=coll_id)
    rsp = fastapi.get(url)
    # No admin, error
    assert rsp.status_code == status.HTTP_403_FORBIDDEN
    rsp = fastapi.get(url, headers=who)
    assert rsp.status_code == status.HTTP_200_OK
    the_coll = rsp.json()
    assert the_coll == {
        "abstract": None,
        "associate_organisations": [],
        "external_id": "?",
        "external_id_system": "?",
        "associate_users": [],
        "citation": None,
        "contact_user": None,
        "creator_organisations": [],
        "creator_users": [],
        "description": None,
        "id": coll_id,
        "license": "",
        "project_ids": [prj_id],
        "provider_user": None,
        "title": "Test collection",
        "short_title": None,
        "display_order": {"associates": [], "creators": []},
        "is_private": False,
        "can_be_administered": True,
    }

    # Update the abstract
    url = COLLECTION_UPDATE_URL.format(collection_id=coll_id)
    the_coll["abstract"] = """   
    A bit less abstract...
    """
    # short_title only on second round
    if who == CREATOR_AUTH:
        the_coll["short_title"] = "my-tiny-title"
        the_coll["external_id"] = "doi1234"
    the_coll["associate_organisations"] = ["An org"]
    the_coll["creator_organisations"] = ["At least one (ONE)"]
    the_coll["contact_user"] = ORDINARY_USER3_USER_ID
    the_coll["provider_user"] = ORDINARY_USER3_USER_ID
    del the_coll["display_order"]
    rsp = fastapi.put(url, headers=who, json=the_coll)
    assert rsp.status_code == status.HTTP_200_OK

    # Once the DOI is set, title and short_title cannot be modified
    if who == CREATOR_AUTH:
        renamed = dict(the_coll, title="Renamed", short_title="renamed")
        rsp = fastapi.put(url, headers=who, json=renamed)
        assert rsp.status_code == status.HTTP_200_OK
        rsp = fastapi.get(
            COLLECTION_QUERY_URL.format(collection_id=coll_id), headers=who
        )
        assert rsp.json()["title"] == "Test collection"
        assert rsp.json()["short_title"] == "my-tiny-title"

    # Fail updating the project list
    the_coll = {"project_ids": [prj_id, 1236]}
    # with pytest.raises(Exception):
    url = COLLECTION_UPDATE_URL.format(collection_id=coll_id)
    rsp = fastapi.patch(url, headers=who, json=the_coll)
    assert rsp.status_code == status.HTTP_404_NOT_FOUND

    # Search for it
    url = COLLECTION_SEARCH_URL.format(title="%coll%")
    rsp = fastapi.get(url, headers=who)
    assert rsp.status_code == status.HTTP_200_OK
    # Other tests may have left collections matching the search, keep only this one
    found = [a_coll for a_coll in rsp.json() if a_coll["id"] == coll_id]
    assert len(found) == 1
    # Organisations were created by name in the update above, their ids depend on other tests
    creator_org_id = found[0]["creator_organisations"][0]["id"]
    associate_org_id = found[0]["associate_organisations"][0]["id"]
    if who == CREATOR_AUTH:
        short_title = "my-tiny-title"
        external_id = "doi1234"
    else:
        short_title = None
        external_id = "?"
    expected_collection_data = {
        "abstract": """   
    A bit less abstract...
    """,
        "associate_organisations": [
            {"id": associate_org_id, "name": "An org", "directories": None}
        ],
        "associate_users": [],
        "external_id": external_id,
        "external_id_system": "?",
        "citation": None,
        "contact_user": {
            "email": "real2@users.com",
            "id": ORDINARY_USER3_USER_ID,
            "name": "Real User 3",
            "organisation": "Double Dash - Institute - DDORG",
        },
        "creator_organisations": [
            {"id": creator_org_id, "name": "At least one (ONE)", "directories": None}
        ],
        "creator_users": [],
        "description": None,
        "id": coll_id,
        "license": "",
        "project_ids": [prj_id],
        "provider_user": {
            "email": "real2@users.com",
            "id": ORDINARY_USER3_USER_ID,
            "name": "Real User 3",
            "organisation": "Double Dash - Institute - DDORG",
        },
        "title": "Test collection",
        "short_title": short_title,
        "display_order": {
            "creators": ["%d_o" % creator_org_id],
            "associates": ["%d_o" % associate_org_id],
        },
        "is_private": False,
        "can_be_administered": True,
    }
    assert found == [expected_collection_data]

    # List collections (GET /collections)
    # Unauthenticated
    rsp = fastapi.get(COLLECTION_LIST_URL)
    assert rsp.status_code == status.HTTP_403_FORBIDDEN

    # Authenticated without collection_ids parameter
    rsp = fastapi.get(COLLECTION_LIST_URL, headers=who)
    assert rsp.status_code == status.HTTP_200_OK
    colls = rsp.json()
    assert any(c["id"] == coll_id for c in colls)
    matched_coll = next(c for c in colls if c["id"] == coll_id)
    assert matched_coll == expected_collection_data

    # Authenticated with matching collection_ids parameter
    rsp = fastapi.get(f"{COLLECTION_LIST_URL}?collection_ids={coll_id}", headers=who)
    assert rsp.status_code == status.HTTP_200_OK
    assert rsp.json() == [expected_collection_data]

    # Authenticated with multiple collection_ids including non-existent id
    rsp = fastapi.get(
        f"{COLLECTION_LIST_URL}?collection_ids={coll_id},999999", headers=who
    )
    assert rsp.status_code == status.HTTP_200_OK
    assert rsp.json() == [expected_collection_data]

    # Authenticated with only non-existent collection_ids
    rsp = fastapi.get(
        f"{COLLECTION_LIST_URL}?collection_ids=999998,999999", headers=who
    )
    assert rsp.status_code == status.HTTP_200_OK
    assert rsp.json() == []

    # Test project to collection link
    url = PROJECT_COLLECTIONS_URL.format(project_id=prj_id)
    rsp = fastapi.get(url, headers=who)
    assert rsp.status_code == status.HTTP_200_OK
    assert rsp.json() == [
        {
            "contact_user": ORDINARY_USER3_USER_ID,
            "external_id": "doi1234" if who == CREATOR_AUTH else "?",
            "id": coll_id,
            "project_ids": [prj_id],
            "provider_user": ORDINARY_USER3_USER_ID,
            "short_title": "my-tiny-title" if who == CREATOR_AUTH else None,
            "title": "Test collection",
        }
    ]

    # update the project_ids
    url = COLLECTION_UPDATE_URL.format(collection_id=coll_id)
    the_coll = {"project_ids": [-1, prj_id]}
    rsp = fastapi.patch(url, headers=who, json=the_coll)
    assert rsp.status_code == status.HTTP_404_NOT_FOUND
    # reset to previous for compatibility with other tests
    url = COLLECTION_UPDATE_URL.format(collection_id=coll_id)
    the_coll = {"project_ids": [prj_id]}
    rsp = fastapi.patch(url, headers=who, json=the_coll)
    assert rsp.status_code == status.HTTP_200_OK
    if who == CREATOR_AUTH:
        # Search by short title
        url = COLLECTION_EXACT_QUERY_URL.format(short_title="my-tiny-title")
        rsp = fastapi.get(url, headers=who)
        assert rsp.status_code == status.HTTP_200_OK

    # Test export
    req_and_filters = {
        "filters": {},
        "request": {"collection_id": coll_id, "project_id": str(prj_id)},
    }
    rsp = fastapi.post(OBJECT_SET_GENERAL_EXPORT_URL, headers=who, json=req_and_filters)
    assert rsp.status_code == status.HTTP_200_OK
    get_job_and_wait_until_ok(fastapi, rsp)

    # Wrong search by short title
    url = COLLECTION_EXACT_QUERY_URL.format(short_title="my-absent-title")
    rsp = fastapi.get(url, headers=who)
    assert rsp.status_code == status.HTTP_404_NOT_FOUND

    # Empty search test
    url = COLLECTION_SEARCH_URL.format(title="coll%")
    rsp = fastapi.get(url, headers=who)
    assert rsp.status_code == status.HTTP_200_OK
    assert rsp.json() == []

    # Delete the collection. Note: It will cascade errors if a problem prevents it
    url = COLLECTION_DELETE_URL.format(collection_id=coll_id)
    rsp = fastapi.delete(url, headers=who)
    if who == CREATOR_AUTH:
        # collection is published cannot delete
        assert rsp.status_code == 409
    else:
        assert rsp.status_code == status.HTTP_200_OK
        # Ensure it's gone
        url = COLLECTION_QUERY_URL.format(collection_id=coll_id)
        rsp = fastapi.get(url, headers=who)
        assert rsp.status_code == status.HTTP_404_NOT_FOUND


def regrant_if_needed(fastapi, prj_id, who):
    # Grant project to other user if relevant
    if who != ADMIN_AUTH:
        url = PROJECT_QUERY_URL.format(project_id=prj_id, manage=True)
        rsp = fastapi.get(url, headers=ADMIN_AUTH)
        prj_json = rsp.json()
        prj_json["managers"].append(fastapi.get(USER_ME_URL, headers=who).json())
        url = PROJECT_UPDATE_URL.format(project_id=prj_id)
        rsp = fastapi.put(url, headers=ADMIN_AUTH, json=prj_json)
        assert rsp.status_code == status.HTTP_200_OK


def test_collection_remove_project_keeps_other_collections(fastapi):
    """Removing a project from one collection must not unlink it from others."""
    who = ADMIN_AUTH
    prj1 = do_test_import(fastapi, "Coll remove prj 1", instrument="Other scanner")
    prj2 = do_test_import(fastapi, "Coll remove prj 2", instrument="Other scanner")

    coll_ids = []
    for title in ("Coll remove A", "Coll remove B"):
        rsp = fastapi.post(
            COLLECTION_CREATE_URL,
            headers=who,
            json={"title": title, "project_ids": [prj1, prj2]},
        )
        assert rsp.status_code == status.HTTP_200_OK
        coll_ids.append(rsp.json())
    coll_a, coll_b = coll_ids

    # Remove prj1 from A only
    rsp = fastapi.patch(
        COLLECTION_UPDATE_URL.format(collection_id=coll_a),
        headers=who,
        json={"project_ids": [prj2]},
    )
    assert rsp.status_code == status.HTTP_200_OK

    def coll_projects(coll_id):
        rsp = fastapi.get(COLLECTION_QUERY_URL.format(collection_id=coll_id), headers=who)
        assert rsp.status_code == status.HTTP_200_OK
        return rsp.json()["project_ids"]

    assert coll_projects(coll_a) == [prj2]
    assert coll_projects(coll_b) == sorted([prj1, prj2])
    rsp = fastapi.get(PROJECT_COLLECTIONS_URL.format(project_id=prj1), headers=who)
    assert [c["id"] for c in rsp.json()] == [coll_b]

    for coll_id in coll_ids:
        rsp = fastapi.delete(COLLECTION_DELETE_URL.format(collection_id=coll_id), headers=who)
        assert rsp.status_code == status.HTTP_200_OK


def _gui_patch(fastapi, coll_id, **changes):
    """PATCH like the GUI collection settings: the whole collection as read, with some fields changed."""
    url = COLLECTION_QUERY_URL.format(collection_id=coll_id)
    the_coll = fastapi.get(url, headers=ADMIN_AUTH).json()
    the_coll.update(changes)
    return fastapi.patch(
        COLLECTION_UPDATE_URL.format(collection_id=coll_id),
        headers=ADMIN_AUTH,
        json=the_coll,
    )


def test_collection_patch_like_gui(fastapi):
    """The GUI sends back the whole collection with persons changed: never a 500."""
    prj_id = do_test_import(fastapi, "Coll patch gui prj", instrument="Other scanner")
    coll_ids = []
    for title in ("Coll patch gui A", "Coll patch gui B"):
        rsp = fastapi.post(
            COLLECTION_CREATE_URL,
            headers=ADMIN_AUTH,
            json={"title": title, "project_ids": [prj_id]},
        )
        assert rsp.status_code == status.HTTP_200_OK
        coll_ids.append(rsp.json())
    coll_id = coll_ids[0]
    persons = dict(
        contact_user=ORDINARY_USER3_USER_ID,
        provider_user=ORDINARY_USER3_USER_ID,
        creator_users=[REAL_USER_ID],
        associate_users=[ORDINARY_USER2_USER_ID],
        creator_organisations=["Coll patch org 1"],
        associate_organisations=["Coll patch org 2"],
        display_order={
            "creators": ["%d_u" % REAL_USER_ID],
            "associates": ["%d_u" % ORDINARY_USER2_USER_ID],
        },
    )
    variants = {
        "persons set": persons,
        "unchanged": {},
        "persons changed": dict(
            persons,
            creator_users=[ORDINARY_USER2_USER_ID],
            associate_users=[REAL_USER_ID],
        ),
        "same org creator and associate": dict(
            persons,
            creator_organisations=["Coll patch org 1"],
            associate_organisations=["Coll patch org 1"],
        ),
        "same org twice": dict(
            persons, creator_organisations=["Coll patch org 1", "Coll patch org 1"]
        ),
        "same user twice": dict(
            persons, creator_users=[REAL_USER_ID, REAL_USER_ID]
        ),
    }
    for name, changes in variants.items():
        rsp = _gui_patch(fastapi, coll_id, **changes)
        assert rsp.status_code == status.HTTP_200_OK, (name, rsp.text)
    # Persons listed twice are stored once
    coll = fastapi.get(
        COLLECTION_QUERY_URL.format(collection_id=coll_id), headers=ADMIN_AUTH
    ).json()
    assert [u["id"] for u in coll["creator_users"]] == [REAL_USER_ID]
    # What the DB would refuse gets a clear message, not a 500
    refused = {
        "Coll patch gui B": dict(persons, title="Coll patch gui B"),
        "at most 64 characters (it has 80)": dict(persons, short_title="x" * 80),
    }
    for message, changes in refused.items():
        rsp = _gui_patch(fastapi, coll_id, **changes)
        assert rsp.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
        assert message in rsp.json()["detail"]
    rsp = _gui_patch(fastapi, coll_ids[1], short_title="coll-b")
    assert rsp.status_code == status.HTTP_200_OK
    rsp = _gui_patch(fastapi, coll_id, **dict(persons, short_title="coll-b"))
    assert rsp.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    assert rsp.json()["detail"] == (
        "The short title 'coll-b' is already used by another collection"
    )


BAD_TITLES = (" Leading space", "Trailing space ", "Tab\there", "\tLeading tab", "Trailing tab\t")
TITLE_ERROR = "Collection title must not contain tabs or leading/trailing spaces."


def test_collection_create_invalid_title(fastapi):
    prj_id = do_test_import(fastapi, "Coll bad title create prj", instrument="Other scanner")
    for bad_title in BAD_TITLES:
        rsp = fastapi.post(
            COLLECTION_CREATE_URL,
            headers=ADMIN_AUTH,
            json={"title": bad_title, "project_ids": [prj_id]},
        )
        assert rsp.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, rsp.text
        assert TITLE_ERROR in rsp.text


def test_collection_update_invalid_title(fastapi):
    prj_id = do_test_import(fastapi, "Coll bad title update prj", instrument="Other scanner")
    rsp = fastapi.post(
        COLLECTION_CREATE_URL,
        headers=ADMIN_AUTH,
        json={"title": "Coll bad title update", "project_ids": [prj_id]},
    )
    assert rsp.status_code == status.HTTP_200_OK
    coll_id = rsp.json()
    for bad_title in BAD_TITLES:
        rsp = _gui_patch(fastapi, coll_id, title=bad_title)
        assert rsp.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, rsp.text
        assert TITLE_ERROR in rsp.text
        the_coll = fastapi.get(
            COLLECTION_QUERY_URL.format(collection_id=coll_id), headers=ADMIN_AUTH
        ).json()
        the_coll["title"] = bad_title
        rsp = fastapi.put(
            COLLECTION_UPDATE_URL.format(collection_id=coll_id),
            headers=ADMIN_AUTH,
            json=the_coll,
        )
        assert rsp.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, rsp.text
        assert TITLE_ERROR in rsp.text
    # A valid title still goes through
    rsp = _gui_patch(fastapi, coll_id, title="Coll bad title update ok")
    assert rsp.status_code == status.HTTP_200_OK, rsp.text
    rsp = fastapi.delete(COLLECTION_DELETE_URL.format(collection_id=coll_id), headers=ADMIN_AUTH)
    assert rsp.status_code == status.HTTP_200_OK


def test_collection_patch_persons_without_display_order(fastapi):
    """Persons sent without display_order: no 500, the present order is kept."""
    prj_id = do_test_import(fastapi, "Coll no order prj", instrument="Other scanner")
    rsp = fastapi.post(
        COLLECTION_CREATE_URL,
        headers=ADMIN_AUTH,
        json={"title": "Coll no order", "project_ids": [prj_id]},
    )
    assert rsp.status_code == status.HTTP_200_OK, rsp.text
    url = COLLECTION_UPDATE_URL.format(collection_id=rsp.json())
    order = {
        "creators": ["%d_u" % ORDINARY_USER3_USER_ID, "%d_u" % REAL_USER_ID],
        "associates": [],
    }
    persons = {
        "creator_users": [REAL_USER_ID, ORDINARY_USER3_USER_ID],
        "associate_users": [ORDINARY_USER2_USER_ID],
    }
    rsp = fastapi.patch(url, headers=ADMIN_AUTH, json=dict(persons, display_order=order))
    assert rsp.status_code == status.HTTP_200_OK, rsp.text
    for changes in (
        persons,
        dict(persons, display_order={"creators": order["creators"]}),
    ):
        rsp = fastapi.patch(url, headers=ADMIN_AUTH, json=changes)
        assert rsp.status_code == status.HTTP_200_OK, (changes, rsp.text)
        coll = fastapi.get(url, headers=ADMIN_AUTH).json()
        assert coll["display_order"]["creators"] == order["creators"], changes
        assert {u["id"] for u in coll["creator_users"]} == {
            REAL_USER_ID,
            ORDINARY_USER3_USER_ID,
        }
    assert [u["id"] for u in coll["associate_users"]] == [ORDINARY_USER2_USER_ID]


def test_collection_patch_one_role_keeps_the_other(fastapi):
    """Sending only the creators keeps the associates, and the other way round;
    members come back in their display order."""
    prj_id = do_test_import(fastapi, "Coll one role prj", instrument="Other scanner")
    rsp = fastapi.post(
        COLLECTION_CREATE_URL,
        headers=ADMIN_AUTH,
        json={"title": "Coll one role", "project_ids": [prj_id]},
    )
    assert rsp.status_code == status.HTTP_200_OK, rsp.text
    url = COLLECTION_UPDATE_URL.format(collection_id=rsp.json())

    def _get():
        return fastapi.get(url, headers=ADMIN_AUTH).json()

    def _ids(coll, key):
        return [m["id"] for m in coll[key]]

    # creators listed in the reverse of their display order
    rsp = fastapi.patch(
        url,
        headers=ADMIN_AUTH,
        json={
            "creator_users": [REAL_USER_ID, ORDINARY_USER3_USER_ID],
            "associate_users": [ORDINARY_USER2_USER_ID],
            "creator_organisations": ["Coll one role org C"],
            "associate_organisations": ["Coll one role org A"],
            "display_order": {
                "creators": ["%d_u" % ORDINARY_USER3_USER_ID, "%d_u" % REAL_USER_ID],
                "associates": ["%d_u" % ORDINARY_USER2_USER_ID],
            },
        },
    )
    assert rsp.status_code == status.HTTP_200_OK, rsp.text
    coll = _get()
    assert _ids(coll, "creator_users") == [ORDINARY_USER3_USER_ID, REAL_USER_ID]
    assert _ids(coll, "associate_users") == [ORDINARY_USER2_USER_ID]
    creator_orgs = _ids(coll, "creator_organisations")
    associate_orgs = _ids(coll, "associate_organisations")
    assert len(creator_orgs) == len(associate_orgs) == 1
    # only the creators: associates kept
    rsp = fastapi.patch(
        url,
        headers=ADMIN_AUTH,
        json={
            "creator_users": [REAL_USER_ID],
            "creator_organisations": [],
        },
    )
    assert rsp.status_code == status.HTTP_200_OK, rsp.text
    coll = _get()
    assert _ids(coll, "creator_users") == [REAL_USER_ID]
    assert _ids(coll, "creator_organisations") == []
    assert _ids(coll, "associate_users") == [ORDINARY_USER2_USER_ID]
    assert _ids(coll, "associate_organisations") == associate_orgs
    # a stored creator cannot become associate by sending only the associates
    rsp = fastapi.patch(url, headers=ADMIN_AUTH, json={"associate_users": [REAL_USER_ID]})
    assert rsp.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, rsp.text
    assert _ids(_get(), "associate_users") == [ORDINARY_USER2_USER_ID]
    # only the associates: creators kept
    rsp = fastapi.patch(
        url,
        headers=ADMIN_AUTH,
        json={"associate_users": [], "associate_organisations": []},
    )
    assert rsp.status_code == status.HTTP_200_OK, rsp.text
    coll = _get()
    assert _ids(coll, "creator_users") == [REAL_USER_ID]
    assert _ids(coll, "associate_users") == []
    assert _ids(coll, "associate_organisations") == []
