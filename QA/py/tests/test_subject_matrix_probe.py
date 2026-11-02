# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2026  Picheral, Colin, Irisson (UPMC-CNRS)
#
# The subject x action probe (SUBJECT_ACTION_PROBE_PLAN.md): every line of subject_matrix.tsv
# (entry point x variant x subject x relation x access level) is called on the running API,
# and the HTTP outcome is compared with the gate decision of the matrix.
#
# Run alone with: pytest -m probe [--probe-report]
#
import csv
import time
from collections import Counter
from pathlib import Path
from typing import Dict, List, Tuple

import pytest

from tests.credentials import ADMIN_AUTH
from tests.jobs import clear_all_jobs
from tests.probe_recipes import KNOWN, NO_RECIPE, POLICY_PENDING, RECIPES, Recipe
from tests.probe_world import Target, World

REPO_ROOT = Path(__file__).resolve().parents[3]
MATRIX = REPO_ROOT / "subject_matrix.tsv"
REPORT = REPO_ROOT / "PROBE_REPORT.md"

pytestmark = pytest.mark.probe

# One entry per probed line: (key, line, outcome), outcome "ok" / "mismatch: ..." / skip reason
RESULTS: List[Tuple[str, Dict[str, str], str]] = []


def _key(line: Dict[str, str]) -> str:
    op, variant = line["operation_id"], line["variant"]
    return f"{op}[{variant}]" if variant else op


def _recipe_key(line: Dict[str, str]) -> str:
    key = _key(line)
    return key if key in RECIPES or key in NO_RECIPE else line["operation_id"]


def _is_mixed(line: Dict[str, str]) -> bool:
    return line["relation"] == "mixed" or "+" in line["relation"]


def _lines() -> List:
    if not MATRIX.exists():
        return [pytest.param(None, marks=pytest.mark.skip(reason=f"{MATRIX} missing"))]
    with open(MATRIX, encoding="utf-8", newline="") as fh:
        lines = list(csv.DictReader(fh, delimiter="\t"))
    params = []
    for line in lines:
        pid = f"{_key(line)}-{line['subject']}:{line['relation']}-{line['access']}"
        rkey = _recipe_key(line)
        marks = []
        if rkey not in RECIPES:
            reason = NO_RECIPE.get(rkey, "no recipe")
            marks.append(pytest.mark.xfail(run=False, reason=reason))
        elif RECIPES[rkey].single_project and _is_mixed(line):
            marks.append(pytest.mark.skip(reason="takes one project, mixed sets not probed"))
        elif rkey in KNOWN and line["subject"] in KNOWN[rkey][0]:
            marks.append(pytest.mark.xfail(reason="known: " + KNOWN[rkey][1], strict=False))
        elif (
            line["operation_id"] in POLICY_PENDING
            and line["subject"] == "ANONYMOUS"
            and line["decision"] == "allow"
            and line["access"] in ("-", "OPEN")
        ):
            reason = "POLICY pending: " + POLICY_PENDING[line["operation_id"]]
            marks.append(pytest.mark.xfail(reason=reason, strict=True))
        params.append(pytest.param(line, id=pid, marks=marks))
    return params


@pytest.fixture(scope="module")
def probe_world(fastapi, request):
    world = World(fastapi)
    # The shared projects are built before the first probe, so the checksum covers them all
    for access in ("PRIVATE", "PUBLIC", "OPEN"):
        for relation in ("none", "View", "Annotate", "Manage"):
            world.project(access, relation)
    # The probe user manages the projects of a collection, as it will for the set lines
    world.collection(Target([world.project(acc, "Manage") for acc in ("PRIVATE", "PUBLIC", "OPEN")]))
    before = world.checksum()
    yield world
    if request.config.getoption("--probe-report"):
        _write_report()
    # Only the projects of the start: the second projects of the sets come later
    after = {prj_id: sums for prj_id, sums in world.checksum().items() if prj_id in before}
    # Jobs started by the probe run in the background: let the running ones end, the
    # pending ones (e.g. predictions, which need a worker the tests do not have) are dropped
    _wait_for_jobs(fastapi)
    clear_all_jobs()
    world.cleanup()
    assert before == after, "the probe changed the shared projects"


def _wait_for_jobs(fastapi, max_seconds: int = 120) -> None:
    """Until no job is running."""
    for _i in range(max_seconds * 10):
        rsp = fastapi.get("/jobs/", headers=ADMIN_AUTH, params={"for_admin": True})
        if not [job for job in rsp.json() if job["state"] == "R"]:
            return
        time.sleep(0.1)
    raise AssertionError("probe jobs still running after %d s" % max_seconds)


def _http_class(rsp) -> str:
    if rsp.status_code == 403 and '"Not authenticated"' in rsp.text:
        return "no_token"
    if rsp.status_code in (401, 403, 404):
        return str(rsp.status_code)
    return "allow"


def _check(recipe: Recipe, world: World, tgt, line: Dict[str, str], rsp) -> str:
    """'' when the HTTP outcome matches the matrix decision, else the mismatch."""
    expected = line["decision"]
    got = rsp.status_code
    if got >= 500 and not recipe.allow_5xx:
        return f"server error {got}: {rsp.text[-300:]}"
    if expected == "filtered":
        assert recipe.filtered is not None, "no filter check for a 'filtered' cell"
        return "" if recipe.filtered(world, tgt, rsp) else f"not filtered, got {got}: {rsp.text[:200]}"
    actual = _http_class(rsp)
    if actual != expected:
        return f"expected {expected}, got {got}: {rsp.text[:200]}"
    return ""


@pytest.mark.parametrize("line", _lines())
def test_subject_matrix_probe(probe_world, line):
    world = probe_world
    rkey = _recipe_key(line)
    recipe = RECIPES[rkey]
    fresh = recipe.destructive and line["decision"] == "allow"
    tgt = world.target(line, fresh=fresh, with_objects=recipe.fresh_objects)
    if recipe.single_project:
        tgt.projects = tgt.projects[:1]
    call = recipe.build(world, tgt, line)
    rsp = world.fastapi.request(
        call.method,
        call.url,
        params=call.params,
        json=call.json,
        data=call.data,
        files=call.files,
        headers=world.auth[line["subject"]],
    )
    problem = _check(recipe, world, tgt, line, rsp)
    RESULTS.append((_key(line), line, problem or "ok"))
    assert not problem, (
        f"{_key(line)} as {line['subject']}:{line['relation']} on {line['access']}: {problem}"
    )
    if recipe.scope_check is not None and line["decision"] == "allow":
        recipe.scope_check(world, tgt, line, rsp)


def _write_report() -> None:
    with open(MATRIX, encoding="utf-8", newline="") as fh:
        lines = list(csv.DictReader(fh, delimiter="\t"))
    no_recipe = Counter(
        NO_RECIPE.get(_recipe_key(ln), "no recipe") for ln in lines if _recipe_key(ln) not in RECIPES
    )
    probed = Counter(outcome == "ok" for _k, _ln, outcome in RESULTS)
    out = ["# Subject × action probe report\n"]
    out.append("_Written by `test_subject_matrix_probe.py --probe-report`._\n")
    out.append(f"- matrix lines: {len(lines)}")
    out.append(f"- probed: {len(RESULTS)}, matching: {probed[True]}, mismatching: {probed[False]}")
    out.append(f"- not probed: {sum(no_recipe.values())}\n")
    out.append("## Mismatches\n")
    mism = [(k, ln, o) for k, ln, o in RESULTS if o != "ok"]
    if not mism:
        out.append("None.\n")
    for k, ln, o in sorted(mism, key=lambda r: r[0]):
        out.append(f"- `{k}` {ln['subject']}:{ln['relation']} {ln['access']} — {o}")
    out.append("\n## Not probed\n")
    for reason, n in no_recipe.most_common():
        out.append(f"- {reason}: {n} lines")
    out.append("\n## Decided policies not in the code yet (strict xfail)\n")
    for op, reason in POLICY_PENDING.items():
        out.append(f"- `{op}`: {reason}")
    out.append("\n## Known differences (xfail)\n")
    for op, (subjects, reason) in KNOWN.items():
        out.append(f"- `{op}` ({', '.join(subjects)}): {reason}")
    REPORT.write_text("\n".join(out) + "\n", encoding="utf-8")
