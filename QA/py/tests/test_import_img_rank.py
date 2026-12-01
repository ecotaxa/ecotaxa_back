# -*- coding: utf-8 -*-
import shutil
from pathlib import Path

import pytest
from PIL import Image as PILImage

from tests.api_wrappers import api_file_import, api_wait_for_stable_job
from tests.consts import SHARED_DIR
from tests.credentials import ADMIN_AUTH, ADMIN_USER_ID
from tests.jobs import check_job_ok, check_job_errors
from tests.test_import import create_project


def _create_dummy_image(path: Path):
    img = PILImage.new("RGB", (10, 10), color=(128, 128, 128))
    img.save(path)


@pytest.mark.parametrize(
    "bad_rank",
    [
        "32768",
        "100000",
        "-1",
        "-32769",
        "1.5",
        "inf",
        "-inf",
        "-nan",
        "1e10",
        "abc",
    ],
)
def test_import_invalid_img_rank(fastapi, bad_rank: str):
    """
    Validation must fail when img_rank is not a valid non-negative SMALLINT (0..32767).
    """
    import_dir = SHARED_DIR / "import_test_invalid_img_rank"
    if import_dir.exists():
        shutil.rmtree(import_dir)
    import_dir.mkdir(parents=True, exist_ok=True)

    try:
        _create_dummy_image(import_dir / "img1.jpg")

        tsv_content = (
            "img_file_name\tobject_id\timg_rank\tsample_id\tacq_id\tobject_lat\tobject_lon\tobject_date\tobject_time\n"
            "[t]\t[t]\t[f]\t[t]\t[t]\t[f]\t[f]\t[f]\t[f]\n"
            f"img1.jpg\tobj_bad_rank\t{bad_rank}\tsmp1\tacq1\t10.0\t20.0\t20200101\t120000\n"
        )
        (import_dir / "ecotaxa_test.tsv").write_text(tsv_content)

        prj_id = create_project(ADMIN_USER_ID, f"Test Invalid img_rank {bad_rank}")
        params = dict(
            source_path="import_test_invalid_img_rank", skip_existing_objects=False
        )
        rsp = api_file_import(fastapi, prj_id, params, ADMIN_AUTH)
        job = api_wait_for_stable_job(fastapi, rsp.json()["job_id"])
        errors = check_job_errors(job)

        expected_error = (
            f"line 3: Invalid Image Rank value '{bad_rank}' for field 'img_rank'. "
            "Correct range is integer 0..32767."
        )
        assert any(
            expected_error in err for err in errors
        ), f"Expected error '{expected_error}' not found in: {errors}"
    finally:
        if import_dir.exists():
            shutil.rmtree(import_dir)


def test_import_valid_boundary_img_ranks(fastapi):
    """
    Boundary valid img_rank values (0, 1.0, 32767) and empty/NaN (generated) must succeed.
    """
    import_dir = SHARED_DIR / "import_test_valid_boundary_ranks"
    if import_dir.exists():
        shutil.rmtree(import_dir)
    import_dir.mkdir(parents=True, exist_ok=True)

    try:
        _create_dummy_image(import_dir / "img1.jpg")
        _create_dummy_image(import_dir / "img2.jpg")
        _create_dummy_image(import_dir / "img3.jpg")
        _create_dummy_image(import_dir / "img4.jpg")
        _create_dummy_image(import_dir / "img5.jpg")

        tsv_content = (
            "img_file_name\tobject_id\timg_rank\tsample_id\tacq_id\tobject_lat\tobject_lon\tobject_date\tobject_time\n"
            "[t]\t[t]\t[f]\t[t]\t[t]\t[f]\t[f]\t[f]\t[f]\n"
            "img1.jpg\tobj_valid_rank\t0\tsmp1\tacq1\t10.0\t20.0\t20200101\t120000\n"
            "img2.jpg\tobj_valid_rank\t1.0\tsmp1\tacq1\t10.0\t20.0\t20200101\t120000\n"
            "img3.jpg\tobj_valid_rank\t32767\tsmp1\tacq1\t10.0\t20.0\t20200101\t120000\n"
            "img4.jpg\tobj_valid_rank\t\tsmp1\tacq1\t10.0\t20.0\t20200101\t120000\n"
            "img5.jpg\tobj_valid_rank\tNaN\tsmp1\tacq1\t10.0\t20.0\t20200101\t120000\n"
        )
        (import_dir / "ecotaxa_test.tsv").write_text(tsv_content)

        prj_id = create_project(ADMIN_USER_ID, "Test Valid Boundary img_rank")
        params = dict(
            source_path="import_test_valid_boundary_ranks", skip_existing_objects=False
        )
        rsp = api_file_import(fastapi, prj_id, params, ADMIN_AUTH)
        job = api_wait_for_stable_job(fastapi, rsp.json()["job_id"])
        check_job_ok(job)
        assert job.result["rowcount"] == 5
    finally:
        if import_dir.exists():
            shutil.rmtree(import_dir)
