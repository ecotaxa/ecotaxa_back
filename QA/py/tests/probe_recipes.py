# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2026  Picheral, Colin, Irisson (UPMC-CNRS)
#
# How to call each entry point of the subject matrix, on the target the world resolved
# for one matrix line (SUBJECT_ACTION_PROBE_PLAN.md §2).
#
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional, Tuple

from tests.credentials import ADMIN_AUTH, ADMIN_USER_ID
from tests.probe_world import Target, World
from tests.test_export import DEPRECATED_GEN_EXPORT_TMPL

Line = Dict[str, str]


@dataclass
class Call:
    method: str
    url: str
    params: Dict[str, Any] = field(default_factory=dict)
    json: Any = None
    data: Optional[Dict[str, Any]] = None
    files: Optional[Dict[str, Any]] = None


@dataclass
class Recipe:
    build: Callable[[World, Target, Line], Call]
    # Changes data: when the line expects an allowed call, it runs on fresh projects / job
    destructive: bool = False
    # The fresh projects need objects
    fresh_objects: bool = False
    # Takes one project although the matrix resource is a set: probed on the first project
    # of the set only, mixed lines are not probed
    single_project: bool = False
    # For "filt" cells: is the target left out of the answer?
    filtered: Optional[Callable[[World, Target, Any], bool]] = None
    # Extra assertions on what an allowed caller gets back (access_scopes.tsv)
    scope_check: Optional[Callable[[World, Target, Line, Any], None]] = None
    # The entry point answers 5xx on purpose
    allow_5xx: bool = False


def _uid() -> str:
    return uuid.uuid4().hex[:8]


def _admin_json(w: World, url: str) -> Any:
    rsp = w.setup_client.get(url, headers=ADMIN_AUTH)
    assert rsp.status_code == 200, rsp.text
    return rsp.json()


def _taxon_id(w: World, other_than: Optional[int] = None) -> int:
    """A taxon used by the world objects, different from other_than if given."""
    prj = w.project("PRIVATE", "Manage")
    for obj_id in prj.obj_ids:
        classif_id = _admin_json(w, f"/object/{obj_id}")["classif_id"]
        if classif_id is not None and classif_id != other_than:
            return classif_id
    raise AssertionError("no other taxon in the world objects")


def get(url: str, **params) -> Call:
    return Call("GET", url, params=params)


def post(url: str, json: Any = None, **params) -> Call:
    return Call("POST", url, params=params, json=json)


# -- scope checks --------------------------------------------------------
def _anonymous_list_has_no_public(w: World, t: Target, line: Line, rsp: Any) -> None:
    if line["subject"] != "ANONYMOUS":
        return
    listed = {p["projid"] for p in rsp.json()}
    public = w.project("PUBLIC", "none").prj_id
    assert public not in listed, "PUBLIC project listed for an anonymous caller"


def _anonymous_view_first_100(w: World, t: Target, line: Line, rsp: Any) -> None:
    if line["subject"] != "ANONYMOUS" or line["access"] != "OPEN":
        return
    seen = rsp.json()["object_ids"]
    first_100 = sorted(t.prj.obj_ids)[:100]
    assert len(seen) <= 100, f"anonymous view returned {len(seen)} objects"
    assert set(seen) <= set(first_100), "anonymous view beyond the 100 lowest object ids"


# -- builders ------------------------------------------------------------
def _exp(request: Dict[str, Any]) -> Callable[[World, Target, Line], Call]:
    def build(w: World, t: Target, line: Line) -> Call:
        req = dict(request)
        req["project_id"] = t.ids
        return post(OBJ_EXPORT[line["operation_id"]], json={"filters": {}, "request": req})

    return build


OBJ_EXPORT = {
    "export_object_set": "/object_set/export",
    "GenExport": "/object_set/export",
    "export_object_set_general": "/object_set/export/general",
    "GeneralExport": "/object_set/export/general",
    "export_object_set_summary": "/object_set/export/summary",
    "SummaryExport": "/object_set/export/summary",
    "export_object_set_backup": "/object_set/export/backup",
    "BackupExport": "/object_set/export/backup",
}


def _update_project(w: World, t: Target, line: Line) -> Call:
    js = _admin_json(w, f"/projects/{t.prj_id}?for_managing=true")
    return Call("PUT", f"/projects/{t.prj_id}", json=js)


def _update_collection(w: World, t: Target, line: Line) -> Call:
    cid, _title = w.collection(t)
    js = _admin_json(w, f"/collections/{cid}")
    return Call("PUT", f"/collections/{cid}", json=js)


def _erase_collection(w: World, t: Target, line: Line) -> Call:
    cid, _title = w.collection(t, fresh=line["decision"] == "allow")
    return Call("DELETE", f"/collections/{cid}")


def _darwin_core(w: World, t: Target, line: Line) -> Call:
    cid, _title = w.collection(t)
    return post("/collections/export/darwin_core", json={"collection_id": cid, "dry_run": True})


def _collection_absent(w: World, t: Target, rsp: Any) -> bool:
    cid, _title = w.collection(t)
    return rsp.status_code == 200 and cid not in [c["id"] for c in rsp.json()]


def _user_file(w: World, line: Line, name: str) -> None:
    """A file in the subject's own folder, for the move / remove entry points."""
    w.setup_client.post("/user_files/create/", headers=w.auth[line["subject"]], data={"source_path": name})


def _move_user_file(w: World, t: Target, line: Line) -> Call:
    name = f"probe_{_uid()}"
    _user_file(w, line, name)
    return Call("POST", "/user_files/mv/", data={"source_path": name, "dest_path": name + "_mv"})


def _remove_user_file(w: World, t: Target, line: Line) -> Call:
    name = f"probe_{_uid()}"
    _user_file(w, line, name)
    return Call("POST", "/user_files/rm/", data={"source_path": name})


def _unpack_status(w: World, t: Target, line: Line) -> Call:
    """The status of an unpacked upload owned by the subject: another user's answers 404."""
    from FS.Unpack import UnpackStatus

    owner = {"USER": w.user_id, "USERS_ADMIN": w.users_admin_id, "APP_ADMIN": ADMIN_USER_ID}.get(
        line["subject"], -1
    )
    upload_id = f"probe{_uid()}"
    UnpackStatus(upload_id, owner, "probe.zip").update({"state": "done", "percent": 100})
    return get(f"/user_files/unpack_status/{upload_id}")


# Nothing is that old: the cleanup job runs without deleting anything
_FILES_CLEANUP = Recipe(lambda w, t, l: get("/admin/files_cleanup", older_than=36500))


def _create_user(w: World, t: Target, line: Line) -> Call:
    uid = _uid()
    return post(
        "/users/create",
        json={
            "id": None,
            "email": f"probe_new_{uid}@probe.org",
            "name": f"Probe New {uid}",
            "organisation": "Probe Org",
            "password": "Probe123!x",
            "country": "France",
            "usercreationreason": "probe",
        },
    )


def _update_user(w: World, t: Target, line: Line) -> Call:
    js = _admin_json(w, f"/users/{w.target_user_id}")
    return Call("PUT", f"/users/{w.target_user_id}", json=js)


def _update_guest(w: World, t: Target, line: Line) -> Call:
    gid = w.guest_id()
    js = _admin_json(w, f"/guests/{gid}")
    return Call("PUT", f"/guests/{gid}", json=js)


def _update_organization(w: World, t: Target, line: Line) -> Call:
    oid = w.organization_id()
    js = _admin_json(w, f"/organizations?ids={oid}")[0]
    return Call("PUT", f"/organizations/{oid}", json=js)


def _predict(w: World, t: Target, line: Line) -> Call:
    return post(
        "/object_set/predict",
        json={
            "filters": {},
            "request": {
                "project_id": t.prj_id,
                "source_project_ids": [t.prj_id],
                "features": ["fre.area"],
                "categories": [_taxon_id(w)],
                "pre_mapping": {},
            },
        },
    )


def _classify_auto(multiple: bool) -> Callable[[World, Target, Line], Call]:
    def build(w: World, t: Target, line: Line) -> Call:
        n, cid = len(t.obj_ids), _taxon_id(w)
        classifs = [[cid] if multiple else cid] * n
        scores = [[0.5] if multiple else 0.5] * n
        url = "/object_set/classify_auto_multiple" if multiple else "/object_set/classify_auto"
        return post(
            url,
            json={"target_ids": t.obj_ids, "classifications": classifs, "scores": scores, "keep_log": False},
        )

    return build


def _reclassify(w: World, t: Target, line: Line) -> Call:
    """Move the objects of a taxon the project uses to another taxon."""
    source = _admin_json(w, f"/object/{t.prj.obj_ids[0]}")["classif_id"]
    dest = _taxon_id(w, other_than=source)
    return post(
        f"/object_set/{t.prj_id}/reclassify",
        json={"taxo": str(source)},
        forced_id=dest,
        reason="W",
    )


def _recast_target(w: World, t: Target) -> Dict[str, Any]:
    """One project, or for a set the collection over its projects: the recast then
    needs the right on every project of the collection."""
    if len(t.projects) == 1:
        return {"target_id": t.prj_id, "operation": "project_export", "is_collection": False}
    cid, _title = w.collection(t)
    return {"target_id": cid, "operation": "collection_export", "is_collection": True}


GEN_EXPORT_DEPRECATED = {k: v for k, v in DEPRECATED_GEN_EXPORT_TMPL.items()}

RECIPES: Dict[str, Recipe] = {
    # -- one project ----------------------------------------------------
    "project_query[default]": Recipe(lambda w, t, l: get(f"/projects/{t.prj_id}")),
    "project_query[when managing / updating]": Recipe(
        lambda w, t, l: get(f"/projects/{t.prj_id}", for_managing=True)
    ),
    "project_check": Recipe(lambda w, t, l: get(f"/projects/{t.prj_id}/check")),
    "project_stats": Recipe(lambda w, t, l: get(f"/projects/{t.prj_id}/stats")),
    "project_collections": Recipe(lambda w, t, l: get(f"/projects/{t.prj_id}/collections")),
    "reclassif_project_stats": Recipe(
        lambda w, t, l: get(f"/taxa/reclassification_history/{t.prj_id}")
    ),
    "get_object_set": Recipe(
        lambda w, t, l: post(f"/object_set/{t.prj_id}/query", json={}),
        scope_check=_anonymous_view_first_100,
    ),
    "get_object_set_summary": Recipe(
        lambda w, t, l: post(f"/object_set/{t.prj_id}/summary", json={}, only_total=True)
    ),
    "get_object_set_similarity_search": Recipe(
        lambda w, t, l: post(
            f"/object_set/{t.prj_id}/similarity_search/{t.prj.obj_ids[0]}", json={}, size=5
        )
    ),
    "object_query": Recipe(lambda w, t, l: get(f"/object/{t.prj.obj_ids[0]}")),
    "object_query_history": Recipe(lambda w, t, l: get(f"/object/{t.prj.obj_ids[0]}/history")),
    "sample_query": Recipe(lambda w, t, l: get(f"/sample/{t.prj.sample_ids[0]}")),
    "acquisition_query": Recipe(lambda w, t, l: get(f"/acquisition/{t.prj.acquisition_ids[0]}")),
    "process_query": Recipe(lambda w, t, l: get(f"/process/{t.prj.acquisition_ids[0]}")),
    "patch_project": Recipe(lambda w, t, l: Call("PATCH", f"/projects/{t.prj_id}", json={})),
    "update_project": Recipe(_update_project),
    "erase_project": Recipe(
        lambda w, t, l: Call("DELETE", f"/projects/{t.prj_id}", params={"only_objects": False}),
        destructive=True,
    ),
    "project_merge": Recipe(
        lambda w, t, l: post(
            f"/projects/{t.prj_id}/merge",
            source_project_id=w.project(t.prj.access, t.prj.relation, 1).prj_id,
            dry_run=True,
        )
    ),
    "project_recompute_geography": Recipe(lambda w, t, l: post(f"/projects/{t.prj_id}/recompute_geo")),
    "project_recompute_sunpos": Recipe(lambda w, t, l: post(f"/projects/{t.prj_id}/recompute_sunpos")),
    "set_project_predict_settings": Recipe(
        lambda w, t, l: Call("PUT", f"/projects/{t.prj_id}/prediction_settings", params={"settings": ""})
    ),
    "reset_object_set_to_predicted": Recipe(
        lambda w, t, l: post(f"/object_set/{t.prj_id}/reset_to_predicted", json={}),
        destructive=True,
    ),
    "revert_object_set_to_history": Recipe(
        lambda w, t, l: post(f"/object_set/{t.prj_id}/revert_to_history", json={}, dry_run=True)
    ),
    "reclassify_object_set": Recipe(_reclassify, destructive=True, fresh_objects=True),
    "import_file": Recipe(
        lambda w, t, l: post(f"/file_import/{t.prj_id}", json={"source_path": "import_test"}),
        destructive=True,
    ),
    "simple_import": Recipe(
        lambda w, t, l: post(
            f"/simple_import/{t.prj_id}", json={"source_path": "import_test", "values": {}}, dry_run=True
        )
    ),
    "predict_object_set": Recipe(_predict, destructive=True, fresh_objects=True),
    "create_project[create]": Recipe(lambda w, t, l: post("/projects/create", json={"title": f"Probe new {_uid()}"})),
    "create_project[clone (on the source project)]": Recipe(
        lambda w, t, l: post("/projects/create", json={"title": f"Probe clone {_uid()}", "clone_of_id": t.prj_id})
    ),
    "get_current_user_prefs": Recipe(lambda w, t, l: get(f"/users/my_preferences/{t.prj_id}", key="probe")),
    "set_current_user_prefs": Recipe(
        lambda w, t, l: Call("PUT", f"/users/my_preferences/{t.prj_id}", params={"key": "probe", "value": "1"})
    ),
    "project_dump": Recipe(lambda w, t, l: post(f"/projects/{t.prj_id}/dump", json={})),
    "instrument_query": Recipe(lambda w, t, l: get("/instruments/", project_ids=str(t.prj_id))),
    "digest_project_images": Recipe(lambda w, t, l: get(f"/admin/images/{t.prj_id}/digest", max_digests=1)),
    "cleanup_images_1": Recipe(
        lambda w, t, l: get("/admin/images/cleanup1", project_id=t.prj_id), destructive=True
    ),
    "get_migrated_ids": Recipe(lambda w, t, l: get("/migrated_ids", projects=str(t.prj_id))),
    # -- sets of projects -------------------------------------------------
    "acquisitions_search": Recipe(
        lambda w, t, l: get("/acquisitions/search", project_id=t.prj_id), single_project=True
    ),
    "samples_search": Recipe(lambda w, t, l: get("/samples/search", project_ids=t.ids, id_pattern="")),
    "samples_search_post": Recipe(
        lambda w, t, l: post("/samples/search", json={"project_ids": t.ids, "id_pattern": ""})
    ),
    "samples_map_points": Recipe(lambda w, t, l: post("/samples/map_points", json={"project_ids": t.ids})),
    "sample_set_get_stats": Recipe(
        lambda w, t, l: get("/sample_set/taxo_stats", sample_ids=",".join(map(str, t.sample_ids)))
    ),
    "update_samples": Recipe(
        lambda w, t, l: post("/sample_set/update", json={"target_ids": t.sample_ids, "updates": []}),
        single_project=True,
    ),
    "update_acquisitions": Recipe(
        lambda w, t, l: post("/acquisition_set/update", json={"target_ids": t.acquisition_ids, "updates": []}),
        single_project=True,
    ),
    "update_processes": Recipe(
        lambda w, t, l: post("/process_set/update", json={"target_ids": t.acquisition_ids, "updates": []}),
        single_project=True,
    ),
    "project_set_get_user_stats": Recipe(lambda w, t, l: get("/project_set/user_stats", ids=t.ids)),
    "project_set_get_stats": Recipe(lambda w, t, l: get("/project_set/taxo_stats", ids=t.ids)),
    "project_set_get_column_stats": Recipe(
        lambda w, t, l: get("/project_set/column_stats", ids=t.ids, names="fre.area")
    ),
    "get_taxonomy_recast": Recipe(lambda w, t, l: get("/taxo_recast", **_recast_target(w, t))),
    "update_taxonomy_recast": Recipe(
        lambda w, t, l: Call(
            "PUT",
            "/taxo_recast",
            json=dict(_recast_target(w, t), recast={"from_to": {}, "doc": {}}),
        )
    ),
    "search_taxonomy_recast": Recipe(
        lambda w, t, l: get("/taxo_recast/search", project_ids=t.ids, operation="project_export")
    ),
    "create_collection": Recipe(
        lambda w, t, l: post(
            "/collections/create",
            json={"title": f"Probe new coll {_uid()}", "project_ids": [p.prj_id for p in t.projects]},
        )
    ),
    "list_collections": Recipe(
        lambda w, t, l: get("/collections", collection_ids=str(w.collection(t)[0])),
        filtered=_collection_absent,
    ),
    "search_collections": Recipe(
        lambda w, t, l: get("/collections/search", title=w.collection(t)[1]),
        filtered=_collection_absent,
    ),
    "get_collection": Recipe(lambda w, t, l: get(f"/collections/{w.collection(t)[0]}")),
    "patch_collection": Recipe(
        lambda w, t, l: Call("PATCH", f"/collections/{w.collection(t)[0]}", json={})
    ),
    "update_collection": Recipe(_update_collection),
    "erase_collection": Recipe(_erase_collection),
    "darwin_core_format_export": Recipe(_darwin_core),
    "DarwinCoreExport": Recipe(_darwin_core),
    "collection_aggregated_projects_properties": Recipe(
        lambda w, t, l: get("/collections/aggregated_projects_properties", project_ids=t.ids)
    ),
    "collection_by_title": Recipe(lambda w, t, l: get("/collections/by_title", q=w.collection(t)[1])),
    # -- exports (entry points and their jobs) ---------------------------------
    "export_object_set": Recipe(_exp(GEN_EXPORT_DEPRECATED)),
    "GenExport": Recipe(_exp(GEN_EXPORT_DEPRECATED)),
    "export_object_set_general[without images]": Recipe(_exp({})),
    "export_object_set_general[with images]": Recipe(_exp({"with_images": "first"})),
    "GeneralExport[without images]": Recipe(_exp({})),
    "GeneralExport[with images]": Recipe(_exp({"with_images": "first"})),
    "export_object_set_summary": Recipe(_exp({"summarise_by": "none"})),
    "SummaryExport": Recipe(_exp({"summarise_by": "none"})),
    "export_object_set_backup": Recipe(_exp({})),
    "BackupExport": Recipe(_exp({})),
    "FileImport": Recipe(
        lambda w, t, l: post(f"/file_import/{t.prj_id}", json={"source_path": "import_test"}),
        destructive=True,
    ),
    "SimpleImport": Recipe(
        lambda w, t, l: post(
            f"/simple_import/{t.prj_id}", json={"source_path": "import_test", "values": {}}, dry_run=True
        )
    ),
    "Prediction": Recipe(_predict, destructive=True, fresh_objects=True),
    # -- object sets -----------------------------------------------------------
    "classify_object_set": Recipe(
        lambda w, t, l: post(
            "/object_set/classify",
            json={
                "target_ids": t.obj_ids,
                "classifications": [-1] * len(t.obj_ids),
                "wanted_qualification": "V",
            },
        ),
        single_project=True,
    ),
    "classify_auto_object_set": Recipe(_classify_auto(False), destructive=True, fresh_objects=True,
        single_project=True,
    ),
    "classify_auto_mult_object_set": Recipe(_classify_auto(True), destructive=True, fresh_objects=True,
        single_project=True,
    ),
    "erase_object_set": Recipe(
        lambda w, t, l: Call("DELETE", "/object_set/", json=t.obj_ids),
        destructive=True,
        fresh_objects=True,
        single_project=True,
    ),
    "update_object_set": Recipe(
        lambda w, t, l: post("/object_set/update", json={"target_ids": t.obj_ids, "updates": []}),
        single_project=True,
    ),
    "query_object_set_parents": Recipe(lambda w, t, l: post("/object_set/parents", json=t.obj_ids), single_project=True),
    "object_set_predictions": Recipe(lambda w, t, l: post("/object_set/predictions", json=t.obj_ids), single_project=True),
    # -- projects lists ----------------------------------------------------------
    "list_projects": Recipe(lambda w, t, l: get("/projects"), scope_check=_anonymous_list_has_no_public),
    "search_projects": Recipe(lambda w, t, l: get("/projects/search"), scope_check=_anonymous_list_has_no_public),
    # -- jobs ----------------------------------------------------------------------
    "list_jobs": Recipe(lambda w, t, l: get("/jobs/")),
    "get_job": Recipe(lambda w, t, l: get(f"/jobs/{t.job_id}/")),
    "get_job_file": Recipe(lambda w, t, l: get(f"/jobs/{t.job_id}/file")),
    "get_job_log_file": Recipe(lambda w, t, l: get(f"/jobs/{t.job_id}/log")),
    "reply_job_question": Recipe(lambda w, t, l: post(f"/jobs/{t.job_id}/answer", json={})),
    "restart_job": Recipe(lambda w, t, l: get(f"/jobs/{t.job_id}/restart")),
    "erase_job": Recipe(lambda w, t, l: Call("DELETE", f"/jobs/{t.job_id}"), destructive=True),
    # -- users, guests, organizations ---------------------------------------------
    "show_current_user": Recipe(lambda w, t, l: get("/users/me")),
    "get_user": Recipe(lambda w, t, l: get(f"/users/{w.target_user_id}")),
    "get_users": Recipe(
        lambda w, t, l: get("/users", ids=str(w.target_user_id)),
        filtered=lambda w, t, rsp: rsp.status_code == 200 and rsp.json() == [],
    ),
    "search_user": Recipe(lambda w, t, l: get("/users/search", by_name="Probe")),
    "get_users_admins": Recipe(lambda w, t, l: get("/users/admins")),
    "get_admin_users": Recipe(lambda w, t, l: get("/users/user_admins")),
    "create_user": Recipe(_create_user),
    "update_user": Recipe(_update_user),
    "activate_user": Recipe(lambda w, t, l: post(f"/users/activate/{w.target_user_id}/active", json={})),
    "create_guest": Recipe(
        lambda w, t, l: post(
            "/guests/create",
            json={
                "id": -1,
                "email": f"probe_g_{_uid()}@probe.org",
                "name": f"Probe G {_uid()}",
                "organisation": "Probe Guest Org",
                "country": "France",
            },
        )
    ),
    "get_guest": Recipe(lambda w, t, l: get(f"/guests/{w.guest_id()}")),
    "get_guests": Recipe(lambda w, t, l: get("/guests", ids=str(w.guest_id()))),
    "search_guest": Recipe(lambda w, t, l: get("/guests/search", by_name="Probe")),
    "update_guest": Recipe(_update_guest),
    "create_organization": Recipe(
        lambda w, t, l: post("/organizations/create", json={"id": -1, "name": f"Probe O {_uid()}", "directories": None})
    ),
    "get_organizations": Recipe(lambda w, t, l: get("/organizations", ids=str(w.organization_id()))),
    "update_organization": Recipe(_update_organization),
    "search_organizations": Recipe(lambda w, t, l: get("/organizations/search", name="Probe%")),
    # -- user files ------------------------------------------------------------------
    "list_user_files": Recipe(lambda w, t, l: get("/user_files/")),
    "list_common_files": Recipe(lambda w, t, l: get("/common_files/", path="")),
    "create_user_file": Recipe(
        lambda w, t, l: Call("POST", "/user_files/create/", data={"source_path": f"probe_{_uid()}"})
    ),
    "post_user_file": Recipe(
        lambda w, t, l: Call("POST", "/user_files/", data={"path": ""}, files={"file": (f"probe_{_uid()}.txt", b"probe")})
    ),
    "move_user_file": Recipe(_move_user_file),
    "remove_user_file": Recipe(_remove_user_file),
    "get_unpack_status": Recipe(_unpack_status),
    # -- taxonomy (local) ---------------------------------------------------------------
    "query_root_taxa": Recipe(lambda w, t, l: get("/taxa")),
    "taxa_tree_status": Recipe(lambda w, t, l: get("/taxa/status")),
    "query_taxa": Recipe(lambda w, t, l: get(f"/taxon/{_taxon_id(w)}")),
    "query_taxa_usage": Recipe(lambda w, t, l: get(f"/taxon/{_taxon_id(w)}/usage")),
    "query_taxa_set": Recipe(lambda w, t, l: get("/taxon_set/query", ids=str(_taxon_id(w)))),
    "search_taxa": Recipe(lambda w, t, l: get("/taxon_set/search", query="a", project_id=t.prj_id)),
    "reclassif_stats": Recipe(lambda w, t, l: get("/taxa/reclassification_stats", taxa_ids=str(_taxon_id(w)))),
    # -- misc -----------------------------------------------------------------------------
    "system_status": Recipe(lambda w, t, l: get("/status")),
    "system_error": Recipe(lambda w, t, l: get("/error"), allow_5xx=True),
    "do_nothing": Recipe(lambda w, t, l: get("/noop")),
    "used_constants": Recipe(lambda w, t, l: get("/constants")),
    "query_ml_models": Recipe(lambda w, t, l: get("/ml_models")),
    "instrument_cnn_networks": Recipe(lambda w, t, l: get("/instruments/cnn_networks")),
    "activity_monitor": Recipe(lambda w, t, l: get("/admin/monitor")),
    "files_cleanup": _FILES_CLEANUP,
    "FilesCleanup": _FILES_CLEANUP,
    "db_direct_query": Recipe(lambda w, t, l: get("/admin/db/query", q="select 1")),
}

# Entry points the probe does not call, and why
NO_RECIPE: Dict[str, str] = {
    "openid_login": "authentication flow",
    "openid_callback": "authentication flow",
    "openid_logout": "authentication flow",
    "login": "authentication flow",
    "token": "authentication flow",
    "refresh_token": "authentication flow",
    "revoke_token": "authentication flow",
    "reset_user_password": "email token flow, see EMAIL_TOKEN_SUBJECTS_PLAN.md",
    "add_taxon_in_central": "external service (taxonomy server)",
    "get_taxon_in_central": "external service (taxonomy server)",
    "pull_taxa_update_from_central": "external service (taxonomy server)",
    "push_taxa_stats_in_central": "external service (taxonomy server)",
    "add_worms_taxon": "external service (WoRMS)",
    "get_taxonomy_worms": "external service (WoRMS)",
    "search_worms_name": "external service (WoRMS)",
    "query_taxa_in_worms": "external service (WoRMS)",
    "wormsification_taxa_set": "external service (WoRMS)",
    "search_edmo_organizations": "external service (EDMO)",
    "nightly_maintenance": "heavy maintenance job",
    "NightlyMaintenance": "heavy maintenance job",
    "get_image": "needs a vault image path",
    "user_files_upload": "TUS resumable upload protocol",
    "collection_by_short_title": "needs a collection with a short title",
    "project_subset": "source / destination projects not separated in the matrix",
    "Subset": "source / destination projects not separated in the matrix",
}

# Known differences between the matrix and today's code, found by the probe: expected
# failures (not strict) for these subjects, until the matrix or the code is fixed.
# key -> (subjects, reason)
KNOWN: Dict[str, Tuple[Tuple[str, ...], str]] = {
    "create_user": (
        ("ANONYMOUS",),
        "anonymous registration flow (captcha / email token), see EMAIL_TOKEN_SUBJECTS_PLAN.md",
    ),
    "activate_user": (("ANONYMOUS",), "anonymous activation flow (captcha / email token)"),
    "create_guest": (("USER",), "a collection manager passes the users-admin check (fallback, not in the matrix)"),
    "get_guest": (("USER",), "a collection manager passes the users-admin check (fallback, not in the matrix)"),
    "get_guests": (("USER",), "a collection manager passes the users-admin check (fallback, not in the matrix)"),
    "search_guest": (("USER",), "a collection manager passes the users-admin check (fallback, not in the matrix)"),
    "get_organizations": (("USER",), "a collection manager passes the users-admin check (fallback, not in the matrix)"),
    "classify_auto_object_set": (
        ("USER", "USERS_ADMIN"),
        "the code checks Annotate on the project; audit_permissions.py saw only a logged-in check",
    ),
    "patch_collection": (("USER", "USERS_ADMIN"), "refused with 404 (soft gate), the matrix says 403"),
    "project_query[when managing / updating]": (
        ("ANONYMOUS",),
        "anonymous for_managing=true on an OPEN project is answered (public fields), the matrix says 403",
    ),
}

# Decided policies not yet in the code: their scope check is expected to fail (strict)
POLICY_PENDING: Dict[str, str] = {
    "list_projects": "anonymous list must not show PUBLIC projects",
    "search_projects": "anonymous list must not show PUBLIC projects",
    "get_object_set": "anonymous view limited to the 100 lowest object ids",
}
