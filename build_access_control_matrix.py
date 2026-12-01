#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2026  Picheral, Colin, Irisson (UPMC-CNRS)
#
"""
Build the *target* access control matrix — what each entry point will ask
``AccessControl`` (``py/BO/AccessControl.py``) — from the audit of today's checks,
``permissions_matrix.tsv`` (produced by ``audit_permissions.py``).

The target policy is ACCESS_CONTROL_INTEGRATION.md §2, plus two decisions:

- ``CREATE_PROJECT`` is just "any active user": ``require_user``.
- ``PROJECT_MANAGER_ANY`` (taxon creation) becomes "any active user" too: anyone can
  create a project and so become a manager, the rule added no security.

Usage::

    python build_access_control_matrix.py        # writes access_control_matrix.tsv + ACCESS_CONTROL_MATRIX.md
"""
import argparse
import csv
import os
import re
import sys
from typing import Dict, List, Optional, Tuple

ANYONE = "anyone"
ACTIVE = "any active user"
VIEW = "View"
ANNOTATE = "Annotate"
MANAGE = "Manage"
NA = ""

# §2 matrix: action -> (PRIVATE, PUBLIC, OPEN). OPEN READ is "anyone" only when the
# endpoint accepts anonymous callers, see _cells().
ACCESS_MATRIX: Dict[str, Tuple[str, str, str]] = {
    "READ": (VIEW, ACTIVE, ANYONE),
    "ANNOTATE": (ANNOTATE, ANNOTATE, ANNOTATE),
    "ADMINISTRATE": (MANAGE, MANAGE, MANAGE),
    "EXPORT": (ANNOTATE, ANNOTATE, ACTIVE),
    "EXPORT_FULL": (MANAGE, MANAGE, ACTIVE),
}

CLASS_TO_ACTION = {
    "PROJECT_VIEW": "READ",
    "PROJECT_ANNOTATE": "ANNOTATE",
    "PROJECT_MANAGE": "ADMINISTRATE",
}

# Export service class -> target action (exports/ForProject.py:139)
EXPORT_ACTIONS = {
    "BackupProjectExport": "EXPORT_FULL",
    "GeneralProjectExport": "EXPORT|EXPORT_FULL",  # EXPORT_FULL if with_images
    "SummaryProjectExport": "EXPORT",
    "ProjectExport": "EXPORT",
}

# (path regex, Resource) for project-level entry points; first match wins
RESOURCE_RULES: List[Tuple[str, str]] = [
    (r"^/collections|^/project_set/|^/taxo_recast", "projects"),
    (r"^/object_set/export", "projects"),
    (r"^/object_set/\{project_id", "project"),
    (r"^/object_set/predict$", "project"),
    (r"^/object_set/", "object_set"),
    (r"^/(acquisition|sample|process)_set/update", "projects (of the parents)"),
    (r"^/(samples|acquisitions)/search|^/samples/map_points|^/sample_set/", "projects"),
    (r"^/(object|sample|acquisition|process)/\{", "project (of the entity)"),
]
JOB_RESOURCES = {"DarwinCoreExport": "projects"}

# Entry points touching two projects with different actions
# The helper picks its action from a boolean the caller passes as a literal, which
# audit_permissions.py does not follow: TaxoRecastBO.query_recast uses ADMINISTRATE if
# for_update else READ, and the GET always passes for_update=False. Without this, the
# GET looks like a READ|ADMINISTRATE entry point with a "when managing" variant.
CALLER_FIXED_ACTION = {
    "get_taxonomy_recast": "READ",
}

MULTI_RESOURCE_NOTES = {
    "project_merge": "ADMINISTRATE on target and on source project",
    "project_subset": "READ on source + ADMINISTRATE on destination project",
    "SubsetServiceOnProject": "READ on source + ADMINISTRATE on destination project",
}

OUT_COLS = [
    "kind",
    "operation_id",
    "http_method",
    "path",
    "auth_dependency",
    "current_class",
    "call",
    "action",
    "resource",
    "requirement",
    "if_PRIVATE",
    "if_PUBLIC",
    "if_OPEN",
    "mode",
    "change",
    "notes",
]


def _resource(row: Dict[str, str]) -> str:
    if row["kind"] == "job":
        return JOB_RESOURCES.get(row["path"], "projects" if "Export" in row["path"] else "project")
    for rx, res in RESOURCE_RULES:
        if re.search(rx, row["path"]):
            return res
    return "project"


def _cells(action: str, anon_ok: bool) -> Tuple[str, str, str]:
    """Requirement per access level for one (possibly `A|B`) action."""
    parts = [ACCESS_MATRIX[a] for a in action.split("|")]
    cells = []
    for i in range(3):
        vals = list(dict.fromkeys(p[i] for p in parts))
        cells.append(" / ".join(vals))
    if not anon_ok:  # login required by the endpoint itself
        cells = [c.replace(ANYONE, ACTIVE) for c in cells]
    return cells[0], cells[1], cells[2]


def _service_classes(row: Dict[str, str]) -> List[str]:
    return [sc.split(".")[0] for sc in row["service_calls"].split()]


def map_row(row: Dict[str, str]) -> Dict[str, str]:
    cls = row["permission_class"]
    flags = row["flags"].split(",") if row["flags"] else []
    anon_ok = row["auth_dependency"] in ("none", "get_optional_current_user")
    out = {c: "" for c in OUT_COLS}
    out.update(
        kind=row["kind"],
        operation_id=row["operation_id"],
        http_method=row["http_method"],
        path=row["path"],
        auth_dependency=row["auth_dependency"],
        current_class=cls,
        mode="enforce",
        change="same",
    )
    notes: List[str] = []

    if cls in CLASS_TO_ACTION:
        action = CLASS_TO_ACTION[cls]
        evidence = row["evidence"]
        if row["variant"] == "export":
            action = next(
                (EXPORT_ACTIONS[c] for c in _service_classes(row) if c in EXPORT_ACTIONS),
                "EXPORT|EXPORT_FULL",
            )
            if action == "EXPORT|EXPORT_FULL":
                notes.append("EXPORT_FULL if with_images")
            out["change"] = "label (export ladder -> EXPORT / EXPORT_FULL)"
        elif row["operation_id"] in CALLER_FIXED_ACTION:
            action = CALLER_FIXED_ACTION[row["operation_id"]]
        elif "conditional-gate(depends on request args)" in flags and row["http_method"] == "GET":
            # `ADMINISTRATE if for_managing/for_update else READ`: the caller picks
            action = "READ|ADMINISTRATE"
            notes.append("ADMINISTRATE only if the request asks to manage/update")
        if "multiple-gates:CREATE_PROJECT,PROJECT_MANAGE" in row["flags"]:
            out.update(
                call="require_user + enforce (clone)",
                action="ADMINISTRATE (clone source only)",
                resource="project",
                requirement=ACTIVE,
                change="label (CREATE_PROJECT -> AUTH_ANY)",
            )
            notes.append("plain creation: any active user; clone: Manage on the source")
            out["notes"] = "; ".join(notes)
            return out
        pri, pub, opn = _cells(action, anon_ok)
        out.update(
            call="enforce",
            action=action,
            resource=_resource(row),
            requirement="per access level",
            if_PRIVATE=pri,
            if_PUBLIC=pub,
            if_OPEN=opn,
        )
        key = row["operation_id"] if row["kind"] != "job" else row["path"]
        if key in MULTI_RESOURCE_NOTES:
            notes.append(MULTI_RESOURCE_NOTES[key])
        if "soft-gate(result-filtered)" in flags:
            out["mode"] = "probe (filter / 404)"
        if row["auth_dependency"] == "get_optional_current_user" and action != "READ" and "READ" not in action.split("|"):
            notes.append("accepts anonymous callers but the action needs a privilege: anonymous always denied")
    elif cls == "PUBLIC":
        out.update(call="none", resource="none", requirement=ANYONE)
    elif cls == "OPTIONAL_AUTH":
        out.update(call="none (Subject may be anonymous)", resource="none", requirement=ANYONE)
        notes.append("login only widens the result")
    elif cls in ("AUTH_ANY", "CREATE_PROJECT", "PROJECT_MANAGER_ANY"):
        out.update(call="require_user", resource="none", requirement=ACTIVE)
        if cls == "CREATE_PROJECT":
            out["change"] = "label (CREATE_PROJECT -> AUTH_ANY)"
        elif cls == "PROJECT_MANAGER_ANY":
            out["change"] = "POLICY: was Manage on >= 1 project (CREATE_TAXON)"
        if row["owner_check"] == "yes":
            if row["path"].startswith("/jobs"):
                out.update(call="enforce", action="READ", resource="job", requirement="owner or app admin")
            else:
                out.update(requirement="owner (own files)")
        if "advisory-check(no-gate)" in flags:
            out["mode"] = "probe (flag only)"
            notes.append("rights only computed for a can_be_administered flag")
    elif cls == "USERS_ADMIN":
        out.update(
            call="enforce",
            action="ADMINISTRATE_USERS",
            resource="global",
            requirement="users admin or app admin",
        )
        if "soft-gate(result-filtered)" in flags:
            out["mode"] = "probe (filter / 404)"
    elif cls == "APP_ADMIN":
        out.update(call="enforce", action="ADMINISTRATE_APP", resource="global", requirement="app admin")
    else:
        out.update(call="TODO", change="TODO")

    if "unresolved" in flags:
        out["change"] = "TODO: no check found, decide the rule"
    if any(f.startswith("admin-bypass") or f.startswith("also-app_admin") for f in flags) and cls not in (
        "APP_ADMIN",
    ):
        notes.append("app admin passes / sees all")
    out["notes"] = "; ".join(notes)
    return out


def write_tsv(rows: List[Dict[str, str]], path: str) -> None:
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=OUT_COLS, delimiter="\t", lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def _md_cell(s: str) -> str:
    return s.replace("|", "\\|") if s else ""


def write_md(rows: List[Dict[str, str]], path: str) -> None:
    lines: List[str] = []
    w = lines.append
    w("# Access control matrix — target for `AccessControl`\n")
    w(
        "_Generated by `build_access_control_matrix.py` from `permissions_matrix.tsv` — "
        "do not hand-edit; re-run `audit_permissions.py` then this script._\n"
    )
    w("## Policy (per project, after the subject check and app-admin bypass)\n")
    w("| action \\ access | PRIVATE (`\"0\"`) | PUBLIC (`\"1\"`) | OPEN (`\"2\"`) |")
    w("|---|---|---|---|")
    for act, (pri, pub, opn) in ACCESS_MATRIX.items():
        w(f"| `{act}` | {pri} | {pub} | {opn} |")
    w("")
    w(
        "A higher privilege satisfies a lower one (`Manage ⊇ Annotate ⊇ View`). On "
        "OPEN, `anyone` includes anonymous callers only where the endpoint accepts "
        "them; elsewhere it is `any active user`.\n"
    )
    w(
        "Global actions: `require_user` (any active user — includes project and "
        "taxon creation), `ADMINISTRATE_USERS` (users admin or app admin), "
        "`ADMINISTRATE_APP` (app admin). Jobs: owner or app admin.\n"
    )
    w(
        "`mode`: `enforce` raises (403/404); `probe (filter / 404)` keeps today's "
        "silent filtering; `probe (flag only)` protects nothing. `change`: `same`, "
        "`label` (same allow/deny, new name) or `POLICY` (behaviour changes).\n"
    )

    w("## Summary\n")
    counts: Dict[Tuple[str, str], int] = {}
    for r in rows:
        k = (r["call"], r["action"] or "-")
        counts[k] = counts.get(k, 0) + 1
    w("| call | action | entry points |")
    w("|---|---|---|")
    for (call, act), n in sorted(counts.items()):
        w(f"| {_md_cell(call)} | {_md_cell(act)} | {n} |")
    w("")
    changes = [r for r in rows if r["change"] not in ("same",) and not r["change"].startswith("label")]
    w(f"**{len(rows)} entry points** — {len(changes)} with a policy change or a TODO.\n")
    if changes:
        w("## Policy changes and TODOs\n")
        w("| operation_id | path | current | change |")
        w("|---|---|---|---|")
        for r in changes:
            w(
                f"| `{r['operation_id']}` | `{r['http_method']} {r['path']}` | "
                f"`{r['current_class']}` | {_md_cell(r['change'])} |"
            )
        w("")

    groups: Dict[str, List[Dict[str, str]]] = {}
    for r in rows:
        groups.setdefault(r["call"] if r["call"] != "enforce" else f"enforce {r['action']}", []).append(r)
    w("## Entry points\n")
    for g in sorted(groups):
        w(f"### {_md_cell(g)}  ({len(groups[g])})\n")
        w("| operation_id | path | resource | PRIVATE | PUBLIC | OPEN | requirement | mode | change | notes |")
        w("|---|---|---|---|---|---|---|---|---|---|")
        for r in sorted(groups[g], key=lambda x: (x["kind"], x["path"])):
            w(
                f"| `{r['operation_id']}` | `{r['http_method']} {_md_cell(r['path'])}` | "
                f"{_md_cell(r['resource'])} | {r['if_PRIVATE']} | {r['if_PUBLIC']} | "
                f"{r['if_OPEN']} | {_md_cell(r['requirement'])} | {_md_cell(r['mode'])} | "
                f"{_md_cell(r['change'])} | {_md_cell(r['notes'])} |"
            )
        w("")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))


def main(argv: Optional[List[str]] = None) -> int:
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description="Build the target access control matrix.")
    ap.add_argument("--src", default=os.path.join(here, "permissions_matrix.tsv"))
    ap.add_argument("--tsv", default=os.path.join(here, "access_control_matrix.tsv"))
    ap.add_argument("--md", default=os.path.join(here, "ACCESS_CONTROL_MATRIX.md"))
    args = ap.parse_args(argv)

    with open(args.src, encoding="utf-8", newline="") as fh:
        src = list(csv.DictReader(fh, delimiter="\t"))
    rows = [map_row(r) for r in src]
    write_tsv(rows, args.tsv)
    write_md(rows, args.md)
    print(f"{len(rows)} entry points")
    print(f"wrote {args.tsv}")
    print(f"wrote {args.md}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
