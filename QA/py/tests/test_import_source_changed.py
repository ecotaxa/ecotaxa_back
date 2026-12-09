#
# The import source folder changes while the job waits for an answer (ecotaxa/ecotaxa#43):
# only what was validated gets imported.
#
import base64
import shutil

import pytest
from PIL import Image as PILImage
from sqlalchemy import text

from API_operations.CRUD.Jobs import JobCRUDService
from API_operations.imports.Import import FileImport
from BO.Job import JobBO
from DB.Job import DBJobStateEnum
from FS.UserFilesDir import UserFilesDirectory, import_locks
from helpers.httpexception import DETAIL_IMPORT_IN_PROGRESS
from tests.api_wrappers import (
    api_create_user_file,
    api_move_user_file,
    api_remove_user_file,
    api_file_import,
    api_wait_for_stable_job,
    api_get_log_file,
)
from tests.consts import SHARED_DIR
from tests.credentials import ADMIN_AUTH, ADMIN_USER_ID
from tests.jobs import api_reply_to_waiting_job
from tests.test_import import create_project

SRC = "import_source_changed"
# An unknown annotator makes the job ask, i.e. pause between validation and import
TSV = (
    "img_file_name\tobject_id\tsample_id\tacq_id\tobject_annotation_person_name\n"
    "[t]\t[t]\t[t]\t[t]\t[t]\n"
    + "".join(f"{{n}}_{i}.png\t{{n}}_{i}\tsmp_{{n}}\tacq_{{n}}\tunknown annotator\n" for i in range(3))
)
REPLY = {"users": {"unknown annotator": ADMIN_USER_ID}, "taxa": {}}


def _write_tsv(src_dir, name):
    (src_dir / f"ecotaxa_{name}.tsv").write_text(TSV.format(n=name))
    for i in range(3):
        PILImage.new("RGB", (10, 10)).save(src_dir / f"{name}_{i}.png")


@pytest.fixture
def src_dir():
    a_dir = SHARED_DIR / SRC
    shutil.rmtree(a_dir, ignore_errors=True)
    a_dir.mkdir()
    yield a_dir
    shutil.rmtree(a_dir, ignore_errors=True)


def _import_until_asking(fastapi, title):
    prj_id = create_project(ADMIN_USER_ID, title)
    rsp = api_file_import(fastapi, prj_id, dict(source_path=SRC), ADMIN_AUTH)
    job = api_wait_for_stable_job(fastapi, rsp.json()["job_id"])
    assert job.state == DBJobStateEnum.Asking, job
    return prj_id, job.id


def _nb_objects(prj_id):
    with JobCRUDService() as sce:
        return sce.session.execute(
            text(
                "SELECT COUNT(*) FROM obj_head obh"
                " JOIN acquisitions acq ON acq.acquisid = obh.acquisid"
                " JOIN samples sam ON sam.sampleid = acq.acq_sample_id"
                " WHERE sam.projid = :prj"
            ),
            {"prj": prj_id},
        ).scalar()


def test_added_file_is_not_imported(fastapi, src_dir):
    _write_tsv(src_dir, "a")
    prj_id, job_id = _import_until_asking(fastapi, "Source changed: added")
    _write_tsv(src_dir, "b")
    api_reply_to_waiting_job(fastapi, job_id, REPLY)
    job = api_wait_for_stable_job(fastapi, job_id)
    assert job.state == DBJobStateEnum.Finished, job
    assert job.result["rowcount"] == 3
    assert _nb_objects(prj_id) == 3
    assert any(
        "Not validated, skipped: ['ecotaxa_b.tsv']" in a_line
        for a_line in api_get_log_file(fastapi, job_id)
    )


def test_missing_file_stops_before_import(fastapi, src_dir):
    _write_tsv(src_dir, "a")
    _write_tsv(src_dir, "b")
    prj_id, job_id = _import_until_asking(fastapi, "Source changed: missing")
    (src_dir / "ecotaxa_b.tsv").unlink()
    api_reply_to_waiting_job(fastapi, job_id, REPLY)
    job = api_wait_for_stable_job(fastapi, job_id)
    assert job.state == DBJobStateEnum.Error
    assert (
        job.progress_msg
        == "Source folder changed since validation, missing: ecotaxa_b.tsv"
    )
    assert _nb_objects(prj_id) == 0


def test_job_saved_before_the_fix(fastapi, src_dir):
    _write_tsv(src_dir, "a")
    prj_id, job_id = _import_until_asking(fastapi, "Source changed: old job")
    with JobCRUDService() as sce:
        with JobBO.get_for_update(sce.session, job_id) as job_bo:
            del job_bo.inside[FileImport.VALIDATED_KEY]
            job_bo.update_inside({})
    _write_tsv(src_dir, "b")
    api_reply_to_waiting_job(fastapi, job_id, REPLY)
    job = api_wait_for_stable_job(fastapi, job_id)
    assert job.state == DBJobStateEnum.Finished, job
    # As before the fix: all that is there now
    assert _nb_objects(prj_id) == 6


# The source folder is in My Files: locked from validation to the end of the job
LOCKED = "parent/src"


@pytest.fixture
def my_src():
    root = UserFilesDirectory(ADMIN_USER_ID)._root_path
    shutil.rmtree(root / "parent", ignore_errors=True)
    (root / LOCKED).mkdir(parents=True)
    _write_tsv(root / LOCKED, "a")
    yield
    shutil.rmtree(root / "parent", ignore_errors=True)
    shutil.rmtree(root / "free", ignore_errors=True)


def _asking_on_my_files(fastapi):
    prj_id = create_project(ADMIN_USER_ID, "Source locked")
    rsp = api_file_import(fastapi, prj_id, dict(source_path=LOCKED), ADMIN_AUTH)
    job = api_wait_for_stable_job(fastapi, rsp.json()["job_id"])
    assert job.state == DBJobStateEnum.Asking, job
    return prj_id, job.id


def _tus_create(fastapi, path):
    meta = ", ".join(
        f"{k} {base64.b64encode(v.encode()).decode()}"
        for k, v in {"filename": "x.zip", "path": path}.items()
    )
    headers = {"Tus-Resumable": "1.0.0", "Upload-Length": "10", "Upload-Metadata": meta}
    return fastapi.post("/user_files/upload/", headers={**headers, **ADMIN_AUTH})


def _changes(fastapi, prj_id):
    return (
        api_create_user_file(fastapi, LOCKED + "/new", ADMIN_AUTH),
        api_remove_user_file(fastapi, LOCKED + "/ecotaxa_a.tsv", ADMIN_AUTH),
        api_remove_user_file(fastapi, "parent", ADMIN_AUTH),
        api_move_user_file(fastapi, "parent", "renamed", ADMIN_AUTH),
        api_move_user_file(fastapi, "free", LOCKED + "/free", ADMIN_AUTH),
        _tus_create(fastapi, LOCKED + "/x.zip"),
        _tus_create(fastapi, "parent/x.zip"),
        api_file_import(fastapi, prj_id, dict(source_path=LOCKED), ADMIN_AUTH),
    )


def test_source_locked_while_importing(fastapi, my_src):
    assert api_create_user_file(fastapi, "free", ADMIN_AUTH).status_code == 200
    prj_id, job_id = _asking_on_my_files(fastapi)
    for rsp in _changes(fastapi, prj_id):
        assert rsp.status_code == 422, rsp.text
        assert DETAIL_IMPORT_IN_PROGRESS in rsp.text
    # A sibling stays free
    assert api_create_user_file(fastapi, "parent/other", ADMIN_AUTH).status_code == 200
    api_reply_to_waiting_job(fastapi, job_id, REPLY)
    job = api_wait_for_stable_job(fastapi, job_id)
    assert job.state == DBJobStateEnum.Finished, job
    assert job_id not in import_locks()


def test_source_unlocked_when_job_deleted(fastapi, my_src):
    _prj_id, job_id = _asking_on_my_files(fastapi)
    assert job_id in import_locks()
    assert fastapi.delete(f"/jobs/{job_id}", headers=ADMIN_AUTH).status_code == 200
    assert job_id not in import_locks()
    assert api_remove_user_file(fastapi, "parent", ADMIN_AUTH).status_code == 200
