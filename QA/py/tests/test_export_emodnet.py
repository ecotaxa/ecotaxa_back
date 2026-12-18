import datetime
import json
import logging

# noinspection PyPackageRequirements
from io import BytesIO
from typing import Any, Dict, List, Union
from zipfile import ZipFile

import pytest
from starlette import status
from starlette.testclient import TestClient
from DB.TaxoRecast import RecastOperation
from tests.api_wrappers import (
    api_wait_for_stable_job,
    api_check_job_failed,
    api_check_job_ok,
)
from tests.credentials import (
    ADMIN_AUTH,
    REAL_USER_ID,
    CREATOR_AUTH,
    ORDINARY_USER3_USER_ID,
)
from tests.emodnet_ref import (
    ref_zip,
    with_absent_zip,
    no_computations_zip,
    with_recast_zip,
    with_recast_zip2,
)
from tests.export_shared import JOB_DOWNLOAD_URL
from tests.formulae import uvp_formulae
from tests.test_classification import query_all_objects, OBJECT_SET_CLASSIFY_URL
from tests.test_collections import (
    COLLECTION_CREATE_URL,
    COLLECTION_UPDATE_URL,
    COLLECTION_QUERY_URL,
    regrant_if_needed,
)
from tests.test_fastapi import PROJECT_QUERY_URL
from tests.test_import import do_test_import, do_import_a_bit_more_skipping
from tests.test_update import ACQUISITION_SET_UPDATE_URL, SAMPLE_SET_UPDATE_URL
from tests.test_update_prj import PROJECT_UPDATE_URL
from tests.api_wrappers import JOB_QUERY_URL

COLLECTION_EXPORT_EMODNET_URL = "/collections/export/darwin_core"
TAXORECAST_URL = "/taxo_recast"

_req_tmpl = {
    "collection_id": None,
    "dry_run": False,
    "include_predicted": True,
    "with_absent": False,
    "with_computations": [],
    "extra_xml": [
        """<creator><organizationName>My extra creator org (EXTR)</organizationName><address/></creator>"""
    ],
}

COLLECTION_QUERY_BY_TITLE_URL = "/collections/by_title/?q={title}"

PROJECT_SEARCH_SAMPLES_URL = "/api/samples/search?project_ids={project_id}&id_pattern="
PROJECT_SEARCH_ACQUIS_URL = "/acquisitions/search?project_id={project_id}"


@pytest.fixture()
def fixed_date(monkeypatch):
    fixed_date = datetime.datetime(2021, 7, 10, 11, 22, 33)
    monkeypatch.setattr("helpers.DateTime._now_time", lambda: fixed_date)


@pytest.fixture(params=[ADMIN_AUTH, CREATOR_AUTH])
def admin_or_creator(request):
    yield request.param


all_colls = {}


@pytest.fixture
def exportable_collection(fastapi, admin_or_creator):
    if str(admin_or_creator) in all_colls:
        yield all_colls[str(admin_or_creator)]
        return

    coll_id, coll_title, prj_id = create_test_collection(
        fastapi, "exp", admin_or_creator, with_formulae=True
    )

    # before exporting at least a worms taxonomy renames is made
    recast = {
        "from_to": {
            "45072": 45072,
            "78418": 78418,
            "56693": 56693,
            "84963": 1,
            "85011": 1,
            "85012": 1,
            "85078": 1,
            "92731": 56693,
        },
        "doc": {},
    }
    recastreq = {
        "target_id": coll_id,
        "operation": RecastOperation.dwca_export_occurrence.value,
        "recast": recast,
        "is_collection": True,
    }
    rsp = fastapi.put(TAXORECAST_URL, json=recastreq, headers=ADMIN_AUTH)
    assert rsp.status_code == status.HTTP_200_OK
    # Admin exports it
    # First attempt with LOTS of missing data
    # req params
    req = _req_tmpl.copy()
    req.update(
        {
            "collection_id": coll_id,
            "with_absent": True,
            "with_computations": ["ABO", "CNC", "BIV"],
        }
    )
    job_id = export_collection(fastapi, req, admin_or_creator)
    rsp = api_check_job_failed(fastapi, job_id, "6 error(s) during run")
    json = rsp.json()
    assert json["errors"] == [
        "No valid data creator (user or organisation) found for EML metadata.",
        "No valid contact user found for EML metadata.",
        "No valid metadata provider user found for EML metadata.",
        "Collection 'abstract' field is empty",
        "Collection 'citation' field is empty",
        "Collection license should be one of [<LicenseEnum.CC0: 'CC0 1.0'>, "
        "<LicenseEnum.CC_BY: 'CC BY 4.0'>, <LicenseEnum.CC_BY_NC: 'CC BY-NC 4.0'>] to be "
        "accepted, not .",
    ]
    assert "warnings" not in json

    # Validate nearly everything, otherwise no export.
    obj_ids = query_all_objects(fastapi, CREATOR_AUTH, prj_id)
    assert len(obj_ids) == 20
    # The first Actinopterygii<egg<small object in m106_mn01_n3_sml remains Predicted, the second one is imported Validated
    actinopters = query_all_objects(fastapi, CREATOR_AUTH, prj_id, taxo="92731")
    assert len(actinopters) == 2
    for an_objid in actinopters:  # No need to validate any of them
        obj_ids.remove(an_objid)
    url = OBJECT_SET_CLASSIFY_URL
    classifications = [-1 for _obj in obj_ids]  # Keep current
    rsp = fastapi.post(
        url,
        headers=admin_or_creator,
        json={
            "target_ids": obj_ids,
            "classifications": classifications,
            "wanted_qualification": "V",
        },
    )
    assert rsp.status_code == status.HTTP_200_OK

    make_project_exportable(prj_id, fastapi, admin_or_creator)

    add_concentration_data(fastapi, prj_id, "mn04")

    # Update the collection to fill in missing data
    def update_cb(the_coll):
        the_coll["abstract"] = """
This series is part of the long term planktonic monitoring of
    # Villefranche-sur-mer, which is one of the oldest and richest in the world.
    # The data collection and processing has been funded by several projects
    # over its lifetime. It is currently supported directly by the Institut de la Mer
    # de Villefranche (IMEV), as part of its long term monitoring effort.
    """
        the_coll["license"] = (
            "CC BY 4.0"  # Would do nothing as the license comes from the underlying project
        )
        user_doing_all = {
            "id": REAL_USER_ID,
            # TODO: below is redundant with ID and ignored, but fails validation (http 422) if not set
            "email": "creator",
            "name": "User Creating Projects",
            "organisation": "OrgTest",
        }
        the_coll["creator_users"] = [user_doing_all]
        the_coll["creator_organisations"] = [
            "Institut de la Mer de Villefranche (IMEV)"
        ]
        the_coll["contact_user"] = {
            "id": ORDINARY_USER3_USER_ID,
            # TODO: below is redundant with ID and ignored, but fails validation (http 422) if not set
            "email": "?",
            "name": ".",
            "organisation": "OrgTest",
        }
        the_coll["provider_user"] = user_doing_all
        the_coll["description"] = "additional infos of the collection"
        the_coll["citation"] = "Citation of the collection"

    the_coll = update_collection(fastapi, coll_id, admin_or_creator, update_cb)

    # Read-back for org Ids, we cannot fix creators order without them
    def update_cb2(read):
        station_id = read["creator_organisations"][0]["id"]
        real_user_id = read["creator_users"][0]["id"]
        read["display_order"] = {  # This is EML order
            "creators": [f"{real_user_id}_u", f"{station_id}_o"],
        }

    update_collection(fastapi, coll_id, admin_or_creator, update_cb2)

    # Store in ref
    all_colls[str(admin_or_creator)] = the_coll
    yield the_coll


def export_collection(
    fastapi: TestClient,
    req: Dict[str, Union[None, bool, List[Any], Dict[str, str], List[str]]],
    admin_or_creator,
) -> Any:
    rsp = fastapi.post(
        COLLECTION_EXPORT_EMODNET_URL, headers=admin_or_creator, json=req
    )
    assert rsp.status_code == status.HTTP_200_OK
    job_id = rsp.json()["job_id"]
    assert rsp.json()["errors"] == []
    api_wait_for_stable_job(fastapi, job_id)
    return job_id


def update_collection(fastapi, coll_id, who, callback):
    # Query
    url = COLLECTION_QUERY_URL.format(collection_id=coll_id)
    rsp = fastapi.get(url, headers=who)
    assert rsp.status_code == status.HTTP_200_OK
    the_coll = rsp.json()
    # Update
    callback(the_coll)
    # Put
    url = COLLECTION_UPDATE_URL.format(collection_id=coll_id)
    rsp = fastapi.put(url, headers=who, json=the_coll)
    assert rsp.status_code == status.HTTP_200_OK
    return the_coll


def make_project_exportable(prj_id, fastapi, who):
    # Update underlying project license
    url = PROJECT_QUERY_URL.format(project_id=prj_id, manage=True)
    rsp = fastapi.get(url, headers=who)
    prj_json = rsp.json()
    url = PROJECT_UPDATE_URL.format(project_id=prj_id)
    prj_json["license"] = "CC BY 4.0"
    # And give a contact who is now mandatory
    prj_json["contact"] = prj_json["managers"][0]
    rsp = fastapi.put(url, headers=who, json=prj_json)
    assert rsp.status_code == status.HTTP_200_OK


def set_project_formulae(fastapi, prj_id, formulae, who=ADMIN_AUTH):
    # Computation formulae now live on the project itself (no more request-level override)
    url = PROJECT_QUERY_URL.format(project_id=prj_id, manage=True)
    rsp = fastapi.get(url, headers=who)
    prj_json = rsp.json()
    url = PROJECT_UPDATE_URL.format(project_id=prj_id)
    prj_json["formulae"] = json.dumps(formulae)
    rsp = fastapi.put(url, headers=who, json=prj_json)
    assert rsp.status_code == status.HTTP_200_OK


def test_emodnet_export(fastapi, exportable_collection, admin_or_creator, fixed_date):
    coll_id = exportable_collection["id"]
    prj_id, prj_id2 = sorted(exportable_collection["project_ids"])
    req = _req_tmpl.copy()
    req.update({"collection_id": coll_id, "with_computations": ["ABO", "CNC", "BIV"]})
    job_id = export_collection(fastapi, req, admin_or_creator)
    api_wait_for_stable_job(fastapi, job_id)
    job_status = api_check_job_ok(fastapi, job_id)
    assert "wrns" in job_status["result"], job_status
    warns = job_status["result"]["wrns"]
    ref_warns = [
        "Could not extract sampling net name and features from sample 'm106_mn01_n1_sml' (in #%d): at least one of ['net_type', 'net_mesh', 'net_surf'] free column is absent."
        % prj_id,
        "Could not extract sampling net name and features from sample 'm106_mn01_n2_sml' (in #%d): at least one of ['net_type', 'net_mesh', 'net_surf'] free column is absent."
        % prj_id,
        "Could not extract sampling net name and features from sample 'm106_mn01_n3_sml' (in #%d): at least one of ['net_type', 'net_mesh', 'net_surf'] free column is absent."
        % prj_id,
        "Could not extract sampling net name and features from sample 'm106_mn04_n4_sml' (in #%d): at least one of ['net_type', 'net_mesh', 'net_surf'] free column is absent."
        % prj_id,
        "Sample 'm106_mn04_n4_sml' (in #%d) taxo(s) #[1, 78418]: Computed concentration is NaN, input data is missing or incorrect"
        % prj_id,
        "Sample 'm106_mn04_n4_sml' (in #%d) taxo(s) #[1, 78418]: Computed biovolume is NaN, input data is missing or incorrect"
        % prj_id,
        "Could not extract sampling net name and features from sample 'm106_mn04_n5_sml' (in #%d): at least one of ['net_type', 'net_mesh', 'net_surf'] free column is absent."
        % prj_id,
        "Some values could not be converted to float in {'sql_count': 1, 'sam_tot_vol': 'foo', 'ssm_sub_part': '8'}",
        "Some values could not be converted to float in {'sql_count': 1, 'sam_tot_vol': 'foo', 'ssm_sub_part': '8'}",
        "Sample 'm106_mn04_n5_sml' (in #%d) taxo(s) #[1, 78418]: Computed concentration is NaN, input data is missing or incorrect"
        % prj_id,
        "Some values could not be converted to float in {'obj_area': 1511.0, 'sam_tot_vol': 'foo', 'ssm_pixel': '10.6', 'ssm_sub_part': '8'}",
        "Some values could not be converted to float in {'obj_area': 1583.0, 'sam_tot_vol': 'foo', 'ssm_pixel': '10.6', 'ssm_sub_part': '8'}",
        "Sample 'm106_mn04_n5_sml' (in #%d) taxo(s) #[1, 78418]: Computed biovolume is NaN, input data is missing or incorrect"
        % prj_id,
        "Could not extract sampling net name and features from sample 'm106_mn04_n6_sml' (in #%d): at least one of ['net_type', 'net_mesh', 'net_surf'] free column is absent."
        % prj_id,
        "Some values could not be converted to float in {'sql_count': 1, 'sam_tot_vol': '2000', 'ssm_sub_part': 'hi'}",
        "Some values could not be converted to float in {'sql_count': 1, 'sam_tot_vol': '2000', 'ssm_sub_part': 'hi'}",
        "Some values could not be converted to float in {'sql_count': 1, 'sam_tot_vol': '2000', 'ssm_sub_part': 'hi'}",
        "Sample 'm106_mn04_n6_sml' (in #%d) taxo(s) #[1, 45072, 78418]: Computed concentration is NaN, input data is missing or incorrect"
        % prj_id,
        "Some values could not be converted to float in {'obj_area': 1583.0, 'sam_tot_vol': '2000', 'ssm_pixel': '10.6', 'ssm_sub_part': 'hi'}",
        "Some values could not be converted to float in {'obj_area': 1583.0, 'sam_tot_vol': '2000', 'ssm_pixel': '10.6', 'ssm_sub_part': 'hi'}",
        "Some values could not be converted to float in {'obj_area': 1583.0, 'sam_tot_vol': '2000', 'ssm_pixel': '10.6', 'ssm_sub_part': 'hi'}",
        "Sample 'm106_mn04_n6_sml' (in #%d) taxo(s) #[1, 45072, 78418]: Computed biovolume is NaN, input data is missing or incorrect"
        % prj_id,
        "Could not extract sampling net name and features from sample 'm106_mn04_n4_sml' (in #%d): at least one of ['net_type', 'net_mesh', 'net_surf'] free column is absent."
        % prj_id2,
        "Stats: predicted:2 validated:19 produced to zip:21 not produced (M):0 not produced (P):0",
    ]
    assert warns == ref_warns
    # Download the result zip
    url = JOB_DOWNLOAD_URL.format(job_id=job_id)
    # Ensure it's not public
    rsp = fastapi.get(url)
    assert rsp.status_code == status.HTTP_403_FORBIDDEN

    # Admin/owner can get it
    rsp = fastapi.get(url, headers=admin_or_creator)
    assert rsp.status_code == status.HTTP_200_OK
    unzip_and_check(rsp.content, ref_zip(prj_id, prj_id2), admin_or_creator)


def test_emodnet_export_with_absent(
    fastapi, exportable_collection, admin_or_creator, fixed_date
):
    coll_id = exportable_collection["id"]
    prj_id, prj_id2 = sorted(exportable_collection["project_ids"])
    req = _req_tmpl.copy()
    req.update(
        {
            "collection_id": coll_id,
            "with_absent": True,
            "with_computations": ["ABO", "CNC", "BIV"],
        }
    )
    job_id = export_collection(fastapi, req, ADMIN_AUTH)
    api_check_job_ok(fastapi, job_id)
    dl_url = JOB_DOWNLOAD_URL.format(job_id=job_id)
    rsp = fastapi.get(dl_url, headers=ADMIN_AUTH)
    unzip_and_check(rsp.content, with_absent_zip(prj_id, prj_id2), admin_or_creator)


def test_emodnet_export_no_comp(
    fastapi, exportable_collection, admin_or_creator, fixed_date
):
    coll_id = exportable_collection["id"]
    prj_id, prj_id2 = sorted(exportable_collection["project_ids"])
    req = _req_tmpl.copy()
    req.update({"collection_id": coll_id})
    job_id = export_collection(fastapi, req, ADMIN_AUTH)
    api_check_job_ok(fastapi, job_id)
    dl_url = JOB_DOWNLOAD_URL.format(job_id=job_id)
    rsp = fastapi.get(dl_url, headers=ADMIN_AUTH)
    unzip_and_check(rsp.content, no_computations_zip(prj_id, prj_id2), admin_or_creator)


def test_emodnet_export_recast1(
    fastapi, exportable_collection, admin_or_creator, fixed_date
):
    coll_id = exportable_collection["id"]
    # add recast in taxao_recast

    recast = {
        "from_to": {
            "84963": 1,
            "85011": 1,
            "85012": 1,
            "85078": 1,
            "92731": 56693,
            "56693": 56693,
            "45072": 45072,
            "78418": 78418,
        },
        "doc": {},
    }
    # recast for occurrence
    recastreq = {
        "target_id": coll_id,
        "operation": RecastOperation.dwca_export_occurrence.value,
        "recast": recast,
        "is_collection": True,
    }
    rsp = fastapi.put(TAXORECAST_URL, json=recastreq, headers=ADMIN_AUTH)
    assert rsp.status_code == status.HTTP_200_OK
    # recast for computation
    recastreq["operation"] = RecastOperation.dwca_export_emof.value
    recastreq["recast"]["from_to"]["78418"] = 0  # Oncaeidae -> remove"
    recastreq["recast"]["from_to"]["45072"] = 56693  # Cyclopoida -> Actinopterygii
    rsp = fastapi.put(TAXORECAST_URL, json=recastreq, headers=ADMIN_AUTH)
    assert rsp.status_code == status.HTTP_200_OK
    # Re-read
    payload = {
        "target_id": int(coll_id),
        "operation": RecastOperation.dwca_export_emof.value,
        "is_collection": True,
    }
    rsp2 = fastapi.get(TAXORECAST_URL, headers=ADMIN_AUTH, params=payload)
    assert rsp2.status_code == status.HTTP_200_OK
    assert rsp2.json() == recast
    prj_id, prj_id2 = sorted(exportable_collection["project_ids"])
    # Foreseen options for June 2023-like exports
    req = _req_tmpl.copy()
    req.update(
        {
            "collection_id": coll_id,
            "include_predicted": False,
            "with_computations": ["ABO", "CNC", "BIV"],
        }
    )
    job_id = export_collection(fastapi, req, ADMIN_AUTH)
    job_status = api_check_job_ok(fastapi, job_id)
    assert "wrns" in job_status["result"], job_status
    warns = job_status["result"]["wrns"]
    assert "Not produced due to non-match" not in str(warns)
    dl_url = JOB_DOWNLOAD_URL.format(job_id=job_id)
    rsp = fastapi.get(dl_url, headers=ADMIN_AUTH)
    unzip_and_check(rsp.content, with_recast_zip(prj_id, prj_id2), admin_or_creator)


def test_emodnet_export_recast2(
    fastapi, exportable_collection, admin_or_creator, fixed_date
):
    coll_id = exportable_collection["id"]
    recast = {
        "from_to": {
            "84963": 1,
            "85011": 1,
            "85012": 1,
            "85078": 1,
            "92731": 56693,
            "45072": 45072,
            "56693": 56693,
            # vs previous test, 56693 is not anymore a recast target
            "78418": 45072,  # Oncaeidae -> Cyclopoida, inside sample 1 there are both
            # "25928": 25828,  # Gnathostomata-> Copepoda, not in dataset but to ensure it doesn't hurt
        },
        "doc": {},
    }
    recastreq = {
        "target_id": coll_id,
        "operation": RecastOperation.dwca_export_emof.value,
        "recast": recast,
        "is_collection": True,
    }
    rsp = fastapi.put(TAXORECAST_URL, json=recastreq, headers=ADMIN_AUTH)
    assert rsp.status_code == status.HTTP_200_OK
    # Re-read
    payload = {
        "target_id": int(coll_id),
        "operation": RecastOperation.dwca_export_emof.value,
        "is_collection": True,
    }
    rsp2 = fastapi.get(TAXORECAST_URL, headers=ADMIN_AUTH, params=payload)
    assert rsp2.status_code == status.HTTP_200_OK
    assert rsp2.json() == recast
    prj_id, prj_id2 = sorted(exportable_collection["project_ids"])
    # Options for June 2023-like exports with intra-sample aggregation
    req = _req_tmpl.copy()
    req.update(
        {
            "collection_id": coll_id,
            "include_predicted": False,
            "with_computations": ["ABO", "CNC", "BIV"],
        }
    )
    job_id = export_collection(fastapi, req, ADMIN_AUTH)
    job_status = api_check_job_ok(fastapi, job_id)
    warns = job_status["result"]["wrns"]
    assert "Not produced due to non-match" not in str(warns)
    dl_url = JOB_DOWNLOAD_URL.format(job_id=job_id)
    rsp = fastapi.get(dl_url, headers=ADMIN_AUTH)
    unzip_and_check(rsp.content, with_recast_zip2(prj_id, prj_id2), admin_or_creator)


def _read_tsv(zip_content: bytes, name: str) -> List[Dict[str, str]]:
    with ZipFile(BytesIO(zip_content)).open(name) as fd:
        lines = fd.read().decode("utf-8").splitlines()
    hdr = lines[0].split("\t")
    return [dict(zip(hdr, a_line.split("\t"))) for a_line in lines[1:]]


def test_emodnet_export_recast_occurrence_only(
    fastapi, exportable_collection, admin_or_creator, fixed_date
):
    """
    A taxon recast for occurrences but not for eMoFs: the eMoFs must point to the
    occurrence of the same WoRMS taxon, and no extra occurrence must be created.
    """
    coll_id = exportable_collection["id"]
    occ_recast = {
        "from_to": {
            "84963": 1,
            "85011": 1,
            "85012": 1,
            "85078": 1,
            "92731": 56693,
            "45072": 45072,
            "56693": 56693,
            "78418": 45072,  # Oncaeidae -> Cyclopoida, for occurrences only
        },
        "doc": {},
    }
    emof_recast = {
        "from_to": dict(occ_recast["from_to"], **{"78418": 78418}),
        "doc": {},
    }

    def put_recast(operation: RecastOperation, recast: Dict) -> None:
        recastreq = {
            "target_id": coll_id,
            "operation": operation.value,
            "recast": recast,
            "is_collection": True,
        }
        rsp = fastapi.put(TAXORECAST_URL, json=recastreq, headers=ADMIN_AUTH)
        assert rsp.status_code == status.HTTP_200_OK

    def get_recast(operation: RecastOperation) -> Dict:
        payload = {
            "target_id": int(coll_id),
            "operation": operation.value,
            "is_collection": True,
        }
        rsp = fastapi.get(TAXORECAST_URL, headers=ADMIN_AUTH, params=payload)
        assert rsp.status_code == status.HTTP_200_OK
        return rsp.json()

    # The collection is shared b/w tests, restore its recasts afterward
    prev_occ = get_recast(RecastOperation.dwca_export_occurrence)
    prev_emof = get_recast(RecastOperation.dwca_export_emof)
    put_recast(RecastOperation.dwca_export_occurrence, occ_recast)
    put_recast(RecastOperation.dwca_export_emof, emof_recast)
    try:
        req = _req_tmpl.copy()
        req.update(
            {
                "collection_id": coll_id,
                "include_predicted": True,
                "with_computations": ["ABO"],
            }
        )
        job_id = export_collection(fastapi, req, ADMIN_AUTH)
        api_check_job_ok(fastapi, job_id)
        dl_url = JOB_DOWNLOAD_URL.format(job_id=job_id)
        rsp = fastapi.get(dl_url, headers=ADMIN_AUTH)
    finally:
        put_recast(RecastOperation.dwca_export_occurrence, prev_occ)
        # No eMoF recast means the occurrence one is used, so it's equivalent
        put_recast(RecastOperation.dwca_export_emof, prev_emof or prev_occ)

    occurrences = _read_tsv(rsp.content, "occurrence.txt")
    emofs = _read_tsv(rsp.content, "extendedmeasurementorfact.txt")
    # Oncaeidae is recast away for occurrences
    assert not [o for o in occurrences if o["scientificName"] == "Oncaeidae"]
    # A single occurrence per (event, WoRMS taxon, validation status)
    occ_keys = [
        (o["eventID"], o["scientificNameID"], o["identificationVerificationStatus"])
        for o in occurrences
    ]
    assert len(occ_keys) == len(set(occ_keys)), occurrences
    # No occurrence created only for covering eMoFs, i.e. without validation status
    assert all(o["identificationVerificationStatus"] for o in occurrences)
    # Each taxon-level eMoF points to an occurrence, and each occurrence has a count
    occ_ids = {o["occurrenceID"] for o in occurrences}
    counts = [
        e
        for e in emofs
        if e["occurrenceID"] and e["measurementType"].startswith("Count")
    ]
    assert {e["occurrenceID"] for e in counts} == occ_ids
    # Sample n1 has both Oncaeidae (2) and Cyclopoida (1), n5 only Oncaeidae
    by_occ = {e["occurrenceID"]: e["measurementValue"] for e in counts}
    assert by_occ["m106_mn01_n1_sml_45072"] == "3"
    assert "m106_mn04_n5_sml_45072" in by_occ


def test_permalink_query(fastapi, exportable_collection, admin_or_creator):
    coll_title = exportable_collection["title"]
    url_query_back = COLLECTION_QUERY_BY_TITLE_URL.format(title=coll_title)
    rsp = fastapi.get(url_query_back)
    assert rsp.status_code == status.HTTP_200_OK
    coll_desc = rsp.json()
    assert coll_desc["title"] == coll_title


def create_test_collection(fastapi, suffix, who=ADMIN_AUTH, with_formulae=False):
    # In these TSVs, we have: object_major, object_minor, object_area, process_pixel
    # Admin imports the project
    from tests.test_import import (
        BAD_FREE_DIR,
        JUST_PREDICTED_DIR,
        MIX_OF_STATES,
        PLAIN_FILE,
        do_import,
    )

    suffix += "" if who == ADMIN_AUTH else who["Authorization"][-1:]

    prj_title = "EMODNET project " + suffix
    prj_id = do_test_import(fastapi, prj_title, str(PLAIN_FILE), "UVP6")
    # Add a sample spanning 2 days (m106_mn01_n3_sml) for testing date ranges in event.txt
    # this sample contains 2 'detritus' at load time and 1 small<egg (92731) which resolves to nearest Phylo Actinopterygii (56693)
    do_import_a_bit_more_skipping(fastapi, prj_title)
    # Add a similar but predicted object into same sample m106_mn01_n3_sml
    do_import_a_bit_more_skipping(fastapi, prj_title, str(MIX_OF_STATES))
    # Add a sample with corrupted or absent needed free columns, for provoking calculation warnings
    do_import(fastapi, prj_id, BAD_FREE_DIR, ADMIN_AUTH)

    if with_formulae:
        # Set early: some tests deliberately check for other missing data (license,
        # contact...) before make_project_exportable() runs, so formulae readiness
        # must not be tangled with that later step.
        set_project_formulae(fastapi, prj_id, uvp_formulae, ADMIN_AUTH)

    regrant_if_needed(fastapi, prj_id, who)

    # Add another project with same data, only a "temporary" object there.
    prj_title2 = "EMODNET project2 " + suffix
    prj_id2 = do_test_import(fastapi, prj_title2, str(JUST_PREDICTED_DIR), "UVP6")
    make_project_exportable(prj_id2, fastapi, ADMIN_AUTH)
    if with_formulae:
        set_project_formulae(fastapi, prj_id2, uvp_formulae, ADMIN_AUTH)
    add_concentration_data(fastapi, prj_id2)

    regrant_if_needed(fastapi, prj_id2, who)

    coll_title = "EMODNET test collection " + suffix
    # Create a small collection with these projects
    url = COLLECTION_CREATE_URL
    rsp = fastapi.post(
        url,
        headers=who,
        json={
            "title": coll_title,
            "project_ids": [prj_id, prj_id2],
        },
    )
    assert rsp.status_code == status.HTTP_200_OK
    coll_id = rsp.json()
    url = COLLECTION_UPDATE_URL.format(collection_id=coll_id)
    rsp = fastapi.patch(url, headers=who, json={"license": ""})
    assert rsp.status_code == status.HTTP_200_OK

    return coll_id, coll_title, prj_id


def test_emodnet_export_no_formulae(fastapi):
    """Concentration/biovolume must fail the job fast, with a clear message, when a
    project has no formulae configured at all. Uses a fresh collection, with no
    formula configured on either underlying project, so both are reported as
    having no formulae."""
    coll_id, _coll_title, _prj_id = create_test_collection(
        fastapi, "no-formulae", ADMIN_AUTH, with_formulae=False
    )
    coll = fastapi.get(
        COLLECTION_QUERY_URL.format(collection_id=coll_id), headers=ADMIN_AUTH
    ).json()
    project_ids = coll["project_ids"]
    assert len(project_ids) == 2

    req = _req_tmpl.copy()
    req.update(
        {
            "collection_id": coll_id,
            "with_computations": ["CNC", "BIV"],
        }
    )
    job_id = export_collection(fastapi, req, ADMIN_AUTH)
    url = JOB_QUERY_URL.format(job_id=job_id)
    rsp = fastapi.get(url, headers=ADMIN_AUTH)
    job_dict = rsp.json()
    assert job_dict["state"] == "E", job_dict
    msg = job_dict["progress_msg"]
    assert "Incomplete formulae" in msg
    for a_prj_id in project_ids:
        assert "project %d: no formulae configured" % a_prj_id in msg


def test_emodnet_export_incomplete_formulae(fastapi):
    """Concentration/biovolume must fail the job fast, with a clear message, when a
    project's own formulae don't cover what the requested quantities need. Uses a
    fresh collection, with a partial formula (missing keys) set on both underlying
    projects, so both are reported missing subsample_coef/total_water_volume/
    individual_volume."""
    coll_id, _coll_title, _prj_id = create_test_collection(
        fastapi, "incomplete-formulae", ADMIN_AUTH, with_formulae=False
    )
    coll = fastapi.get(
        COLLECTION_QUERY_URL.format(collection_id=coll_id), headers=ADMIN_AUTH
    ).json()
    project_ids = coll["project_ids"]
    assert len(project_ids) == 2
    for a_prj_id in project_ids:
        set_project_formulae(
            fastapi, a_prj_id, {"subsample_coef": "1/ssm.sub_part"}, ADMIN_AUTH
        )

    req = _req_tmpl.copy()
    req.update(
        {
            "collection_id": coll_id,
            "with_computations": ["CNC", "BIV"],
        }
    )
    job_id = export_collection(fastapi, req, ADMIN_AUTH)
    url = JOB_QUERY_URL.format(job_id=job_id)
    rsp = fastapi.get(url, headers=ADMIN_AUTH)
    job_dict = rsp.json()
    assert job_dict["state"] == "E", job_dict
    msg = job_dict["progress_msg"]
    assert "Incomplete formulae" in msg
    for a_prj_id in project_ids:
        assert "project %d" % a_prj_id in msg
    assert "concentration" in msg
    assert "biovolume" in msg
    assert "total_water_volume" in msg
    assert "individual_volume" in msg


def test_emodnet_invalid_req(fastapi):

    recast = {
        "from_to": {"45072": 78418, "78418": 45072},
        "doc": {},
    }
    recastreq = {
        "target_id": 5,
        "operation": RecastOperation.dwca_export_occurrence.value,
        "recast": recast,
        "is_collection": True,
    }
    rsp = fastapi.put(TAXORECAST_URL, json=recastreq, headers=ADMIN_AUTH)
    assert rsp.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    assert "inconsistent" in str(rsp.content)


def unzip_and_check(zip_content, ref_content, who):
    pseudo_file = BytesIO(zip_content)
    zip = ZipFile(pseudo_file)
    all_in_one = {}
    for a_file in zip.filelist:
        name = a_file.filename
        with zip.open(name) as myfile:
            content_bin = myfile.read()
            file_content = content_bin.decode("utf-8")
            if who != ADMIN_AUTH:
                # The unique name is present in the produced text
                file_content = file_content.replace("exp3", "exp")
            # Add CRs before and after for readability of the py version
            file_content = "\n" + file_content + "\n"
            all_in_one[name] = file_content
            assert file_content == ref_content[name]
    assert all_in_one == ref_content


def add_concentration_data(fastapi, prj_id, but_not="XXXXXX"):
    # Update Acquisitions & Samples so that there can be a concentration,
    # only some of them so that on-purpose erroneous data survives
    url = PROJECT_SEARCH_SAMPLES_URL.format(project_id=prj_id)
    rsp = fastapi.get(url, headers=ADMIN_AUTH)
    assert rsp.status_code == status.HTTP_200_OK
    sample_ids = [r["sampleid"] for r in rsp.json() if but_not not in r["orig_id"]]
    url = SAMPLE_SET_UPDATE_URL.format(project_id=prj_id)
    req = {"target_ids": sample_ids, "updates": [{"ucol": "tot_vol", "uval": "100"}]}
    rsp = fastapi.post(url, headers=ADMIN_AUTH, json=req)
    assert rsp.status_code == status.HTTP_200_OK
    assert rsp.json() == len(
        sample_ids
    ), "Sample update failed, could be that there is no tot_vol column to update"
    url = PROJECT_SEARCH_ACQUIS_URL.format(project_id=prj_id)
    rsp = fastapi.get(url, headers=ADMIN_AUTH)
    assert rsp.status_code == status.HTTP_200_OK
    acquis_ids = [r["acquisid"] for r in rsp.json() if but_not not in r["orig_id"]]
    url = ACQUISITION_SET_UPDATE_URL.format(project_id=prj_id)
    req = {"target_ids": acquis_ids, "updates": [{"ucol": "sub_part", "uval": "2"}]}
    rsp = fastapi.post(url, headers=ADMIN_AUTH, json=req)
    assert rsp.status_code == status.HTTP_200_OK
    assert rsp.json() == len(acquis_ids)


@pytest.fixture(autouse=True)
def mock_nerc(mocker):
    lookup = {
        "http://vocab.nerc.ac.uk/collection/L22/current/TOOL1578/": "Hydroptic Underwater Vision Profiler 6 LP {UVP6} imaging sensor",
    }

    def side_effect(vocab_url: str) -> str:
        return lookup.get(vocab_url, "Unknown " + vocab_url)

    mocker.patch(
        "providers.NERC.NERCFetcher.get_preferred_name", side_effect=side_effect
    )


def test_names():
    from API_operations.exports.DarwinCore import DarwinCoreExport

    assert DarwinCoreExport.capitalize_name("JEAN") == "Jean"
    assert DarwinCoreExport.capitalize_name("JEAN-MARC") == "Jean-Marc"
    assert DarwinCoreExport.capitalize_name("FOo--BAR") == "Foo--Bar"
    assert DarwinCoreExport.capitalize_name("FOo-- 1 BAR") == "Foo-- 1 Bar"



@pytest.mark.parametrize(
    "full_name, expected",
    [
        ("JEAN DUPONT", ("Jean", "Dupont")),
        ("  jean   de la fontaine ", ("Jean", "De La Fontaine")),
        # a single word: the surname, required by EML, no given name
        ("Dupont", (None, "Dupont")),
        (" Takuvik ", (None, "Takuvik")),
        # no name at all
        ("", (None, "")),
        ("   ", (None, "")),
        (None, (None, "")),
    ],
)
def test_split_person_name(full_name, expected):
    from API_operations.exports.DarwinCore import DarwinCoreExport

    assert DarwinCoreExport.split_person_name(full_name) == expected


@pytest.mark.parametrize(
    "net_type,net_mesh,net_surf,expected_val,expected_id",
    [
        (
            "bongo",
            200,
            0.25,
            "Bongo net",
            "http://vocab.nerc.ac.uk/collection/L22/current/NETT0176/",
        ),
        (
            "wp2",
            200,
            0.25,
            "WP-2 net",
            "http://vocab.nerc.ac.uk/collection/L22/current/TOOL0979/",
        ),
        (
            "wp2",
            100,
            0.25,
            "WP-2-style net",
            "http://vocab.nerc.ac.uk/collection/L22/current/TOOL0980/",
        ),
        (
            "wp2",
            200,
            0.5,
            "WP-2-style net",
            "http://vocab.nerc.ac.uk/collection/L22/current/TOOL0980/",
        ),
        (
            "wp2",
            None,
            None,
            "WP-2-style net",
            "http://vocab.nerc.ac.uk/collection/L22/current/TOOL0980/",
        ),
        (
            "multinet",
            200,
            0.25,
            "multinet",
            "http://vocab.nerc.ac.uk/collection/L05/current/68/",
        ),
        ("jb", None, None, "Juday-Bogorov net", ""),
        ("regent", None, None, "Regent net", ""),
        ("rg", None, None, "Regent net", ""),
        ("unknown", 200, 0.25, None, None),
        (None, 200, 0.25, None, None),
        ("", None, None, None, None),
    ],
)
def test_instrument_from_sample_fields(
    net_type, net_mesh, net_surf, expected_val, expected_id
):
    from API_operations.exports.DarwinCore import DarwinCoreExport
    from formats.DarwinCore.MoF import SamplingInstrumentName

    ins = DarwinCoreExport.instrument_from_sample_fields(
        net_type, net_mesh, net_surf, "event_1"
    )
    if expected_val is None:
        assert ins is None
    else:
        assert isinstance(ins, SamplingInstrumentName)
        assert ins.eventID == "event_1"
        assert ins.measurementValue == expected_val
        assert ins.measurementValueID == expected_id
        assert ins.measurementType == "Name of sampling instrument"
        assert (
            ins.measurementTypeID
            == "http://vocab.nerc.ac.uk/collection/P01/current/NMSPINST/"
        )
