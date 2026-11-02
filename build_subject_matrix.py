#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2026  Picheral, Colin, Irisson (UPMC-CNRS)
#
"""
Expand the access control rules into the subject / relation / gate / scope model:
for every entry point, every *subject* (who calls, the same for every resource),
every *relation* of that subject to the resource (privilege on a project,
ownership of a job) and every project access level, the *gate* decision (allowed
or not, and how a refusal shows) and the *scope* (what an allowed caller gets back).

Nothing here is a source of truth. The rules live in three small tables:

- the policy: ``ACCESS_MATRIX`` (action x access level), in
  ``build_access_control_matrix.py`` (mirrors ``py/BO/AccessControl.py``);
- the endpoint mapping: ``access_control_matrix.tsv`` (generated);
- the scopes: ``access_scopes.tsv`` (hand-written, only where the answer
  depends on the subject or the relation). Keys: ``SUBJECT:relation``,
  ``*:relation``, ``SUBJECT``, ``*`` (first match wins).

The output is a view for review and the base of the subject x action probe
(SUBJECT_ACTION_PROBE_PLAN.md).

Usage::

    python audit_permissions.py && python build_access_control_matrix.py
    python build_subject_matrix.py      # writes subject_matrix.tsv + SUBJECT_MATRIX.md
"""
import argparse
import csv
import os
import sys
from typing import Dict, List, Optional, Tuple

from build_access_control_matrix import ACCESS_MATRIX, ANYONE, ACTIVE, VIEW, ANNOTATE, MANAGE

# Who calls: the same for every resource
SUBJECTS = ["ANONYMOUS", "USER", "USERS_ADMIN", "APP_ADMIN"]
# Subjects for which the relation to the resource matters (APP_ADMIN bypasses it,
# ANONYMOUS has none)
RELATED_SUBJECTS = ("USER", "USERS_ADMIN")
# Relation of a subject to one project: its privilege there
NO_PRIV = "none"
PRIV_RELATIONS = [NO_PRIV, VIEW, ANNOTATE, MANAGE]
PRIV_RANK = {NO_PRIV: 0, VIEW: 1, ANNOTATE: 2, MANAGE: 3}
# Relation of a subject to one job
OWNER, OTHER = "owner", "other"
OWNER_RELATIONS = [OWNER, OTHER]
NO_RELATION = "-"
# A set made of one project the subject manages and one where it has no privilege
MIXED = "mixed"
# A set made of a PRIVATE project and an OPEN one where the user has no privilege.
# On the PRIVATE one the user holds exactly the privilege the action needs there
# (NEEDED), or one level less (SHORT).
MIXED_ACCESS = "PRIVATE+OPEN"
NEEDED, SHORT = "needed", "short"

ACCESS_LEVELS = ["PRIVATE", "PUBLIC", "OPEN"]
PROJECT_RESOURCES = ("project", "projects", "object_set")

# Alternatives inside one entry point: action -> condition
VARIANT_CONDITIONS = {
    "READ|ADMINISTRATE": [("READ", "default"), ("ADMINISTRATE", "when managing / updating")],
    "EXPORT|EXPORT_FULL": [("EXPORT", "without images"), ("EXPORT_FULL", "with images")],
}

ALLOW, DENY, NO_TOKEN, NOT_FOUND, FILTERED = "allow", "403", "no_token", "404", "filtered"

OUT_COLS = [
    "kind",
    "operation_id",
    "http_method",
    "path",
    "variant",
    "action",
    "resource",
    "multi",
    "subject",
    "relation",
    "access",
    "decision",
    "scope",
    "change",
]


def _variants(row: Dict[str, str]) -> List[Tuple[str, str]]:
    """(action, condition) alternatives of one entry point."""
    if row["call"].startswith("require_user +"):  # project creation, or clone
        return [("", "create"), ("ADMINISTRATE", "clone (on the source project)")]
    return VARIANT_CONDITIONS.get(row["action"], [(row["action"], "")])


def _is_project(row: Dict[str, str], action: str) -> bool:
    return action in ACCESS_MATRIX and row["resource"].split(" ")[0] in PROJECT_RESOURCES


def _is_multi(row: Dict[str, str]) -> bool:
    return row["resource"].split(" ")[0] != "project"


def _is_owned_one(row: Dict[str, str]) -> bool:
    """One job, designated in the path: the owner relation decides."""
    return row["resource"] == "job" and "{" in row["path"]


def _relations_for(row: Dict[str, str], project: bool, subject: str) -> List[str]:
    if subject not in RELATED_SUBJECTS:
        return [NO_RELATION]
    if project:
        if subject == "USERS_ADMIN":
            # the role could only wrongly grant something where the user has no privilege
            return [NO_PRIV]
        return PRIV_RELATIONS + ([MIXED] if _is_multi(row) else [])
    if _is_owned_one(row):
        return OWNER_RELATIONS
    return [NO_RELATION]


def _refused(row: Dict[str, str]) -> str:
    """How a refusal shows: soft gates filter or answer 404 instead of 403."""
    if row["mode"].startswith("probe (filter"):
        return NOT_FOUND if "{" in row["path"] else FILTERED
    return DENY


def gate(
    row: Dict[str, str],
    action: str,
    subject: str,
    relation: str,
    access: str,
    anon_branch: bool,
) -> str:
    """`anon_branch`: the scopes declare an answer for ANONYMOUS, i.e. the service
    has a public branch taken before its logged-in check (e.g. project lists)."""
    if relation == MIXED:
        # one project with Manage, one with no privilege: every project of the set
        # must pass, so the call is decided as for the weakest one
        return gate(row, action, subject, NO_PRIV, access, anon_branch)
    anonymous = subject == "ANONYMOUS"
    if anonymous and row["auth_dependency"] == "get_current_user":
        return NO_TOKEN  # refused by the FastAPI dependency, before any check
    call = row["call"]
    project = access in ACCESS_LEVELS
    # on a project the anonymous branch is still gated (anonymous_wants), below
    if call.startswith("none") or (anonymous and anon_branch and not project):
        return ALLOW
    if subject == "APP_ADMIN":
        return ALLOW
    req = ACCESS_MATRIX[action][ACCESS_LEVELS.index(access)] if project else ""
    if req == ANYONE:
        return ALLOW
    if anonymous:
        return DENY
    if not action or call == "require_user":
        return ALLOW
    if row["resource"] == "job":
        if not _is_owned_one(row):
            return ALLOW  # a list of jobs: the scope says which ones
        return ALLOW if relation == OWNER else DENY
    if action == "ADMINISTRATE_USERS":
        return ALLOW if subject == "USERS_ADMIN" else _refused(row)
    if action == "ADMINISTRATE_APP":
        return DENY
    if req == ACTIVE:
        return ALLOW
    return ALLOW if PRIV_RANK[relation] >= PRIV_RANK[req] else _refused(row)


def load_scopes(path: str) -> Dict[str, Dict[str, str]]:
    scopes: Dict[str, Dict[str, str]] = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8", newline="") as fh:
            for r in csv.DictReader(fh, delimiter="\t"):
                scopes.setdefault(r["operation_id"], {})[r["subject"]] = r["scope"]
    return scopes


def _scope(scopes: Dict[str, Dict[str, str]], op: str, subject: str, relation: str) -> str:
    per = scopes.get(op, {})
    for key in (f"{subject}:{relation}", f"*:{relation}", subject, "*"):
        if key in per:
            return per[key]
    return ""


def expand(rows: List[Dict[str, str]], scopes: Dict[str, Dict[str, str]]) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    for row in rows:
        anon_branch = "ANONYMOUS" in scopes.get(row["operation_id"], {})
        for action, condition in _variants(row):
            project = _is_project(row, action)
            multi = "ALL" if project and _is_multi(row) else ""
            label = action or ("none" if row["call"].startswith("none") else "require_user")
            for subject in SUBJECTS:
                for relation in _relations_for(row, project, subject):
                    for access in ACCESS_LEVELS if project else ["-"]:
                        decision = gate(row, action, subject, relation, access, anon_branch)
                        out.append(
                            dict(
                                kind=row["kind"],
                                operation_id=row["operation_id"],
                                http_method=row["http_method"],
                                path=row["path"],
                                variant=condition,
                                action=label,
                                resource=row["resource"] if project or action else "none",
                                multi=multi,
                                subject=subject,
                                relation=relation,
                                access=access,
                                decision=decision,
                                scope=_scope(scopes, row["operation_id"], subject, relation)
                                if decision == ALLOW
                                else "",
                                change=row["change"],
                            )
                        )
            if project and multi:
                for case in (NEEDED, SHORT):
                    relation, decision, scope = _mixed_access(row, action, case, anon_branch, scopes)
                    out.append(
                        dict(
                            kind=row["kind"],
                            operation_id=row["operation_id"],
                            http_method=row["http_method"],
                            path=row["path"],
                            variant=condition,
                            action=label,
                            resource=row["resource"],
                            multi=multi,
                            subject="USER",
                            relation=relation,
                            access=MIXED_ACCESS,
                            decision=decision,
                            scope=scope if decision == ALLOW else "",
                            change=row["change"],
                        )
                    )
    return out


def _mixed_access(
    row: Dict[str, str],
    action: str,
    case: str,
    anon_branch: bool,
    scopes: Dict[str, Dict[str, str]],
) -> Tuple[str, str, str]:
    """USER on {PRIVATE project, OPEN project}: each project decided by its own access
    level and relation, the call needs all of them. Returns (relation, decision, scope)."""
    needed = ACCESS_MATRIX[action][ACCESS_LEVELS.index("PRIVATE")]
    rank = PRIV_RANK[needed] - (0 if case == NEEDED else 1)
    priv = next(r for r, k in PRIV_RANK.items() if k == rank)
    per_project = [("PRIVATE", priv), ("OPEN", NO_PRIV)]
    decisions = [gate(row, action, "USER", rel, acc, anon_branch) for acc, rel in per_project]
    refused = [d for d in decisions if d != ALLOW]
    decision = refused[0] if refused else ALLOW
    op = row["operation_id"]
    scope_of = {acc: _scope(scopes, op, "USER", rel) for acc, rel in per_project}
    if len(set(scope_of.values())) == 1:
        scope = scope_of["PRIVATE"]
    else:
        scope = "; ".join(f"{acc}: {sc or 'as usual'}" for acc, sc in scope_of.items())
    relation = "+".join(f"{acc}:{rel}" for acc, rel in per_project)
    return relation, decision, scope


def write_tsv(lines: List[Dict[str, str]], path: str) -> None:
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=OUT_COLS, delimiter="\t", lineterminator="\n")
        w.writeheader()
        w.writerows(lines)


SYMBOL = {
    ALLOW: "✓",
    DENY: "✗",
    NO_TOKEN: "403·nt",
    NOT_FOUND: "404",
    FILTERED: "filt",
}


def _cell(decisions: List[str]) -> str:
    if not decisions:
        return "–"
    syms = [SYMBOL[d] for d in decisions]
    return syms[0] if len(set(syms)) == 1 else " ".join(syms)


def _md(s: str) -> str:
    return s.replace("|", "\\|")


def _decisions(lns: List[Dict[str, str]], subject: str, relation: Optional[str] = None) -> List[str]:
    return [
        ln["decision"]
        for ln in lns
        if ln["subject"] == subject and (relation is None or ln["relation"] == relation)
    ]


def _by_relation(lns: List[Dict[str, str]], subject: str) -> str:
    """One cell for a subject over its relations, e.g. `owner ✓ · other ✗`."""
    rels = list(dict.fromkeys(ln["relation"] for ln in lns if ln["subject"] == subject))
    if rels == [NO_RELATION]:
        return _cell(_decisions(lns, subject))
    return " · ".join(f"{r} {_cell(_decisions(lns, subject, r))}" for r in rels)


def _same_as_user(lns: List[Dict[str, str]], subject: str) -> bool:
    """Same decision as USER for every relation and access level the subject is expanded on."""
    user = {(ln["relation"], ln["access"]): ln["decision"] for ln in lns if ln["subject"] == "USER"}
    return all(
        user.get((ln["relation"], ln["access"])) == ln["decision"]
        for ln in lns
        if ln["subject"] == subject
    )


PROJECT_COLS = (
    ["ANONYMOUS"]
    + [f"USER:{r}" for r in PRIV_RELATIONS]
    + ["USERS_ADMIN", "APP_ADMIN", MIXED, f"mixed access {NEEDED}", f"mixed access {SHORT}"]
)
OTHER_COLS = SUBJECTS


def write_md(lines: List[Dict[str, str]], scopes: Dict[str, Dict[str, str]], path: str) -> None:
    # group lines back into (entry point, variant) rows
    keyed: Dict[Tuple[str, str, str, str], List[Dict[str, str]]] = {}
    for ln in lines:
        keyed.setdefault((ln["kind"], ln["operation_id"], ln["http_method"], ln["variant"]), []).append(ln)

    sections: Dict[str, List[str]] = {}
    todos: List[str] = []
    differs: List[str] = []
    for (kind, op, meth, variant), lns in keyed.items():
        first = lns[0]
        label = f"`{op}`" + (f" ({_md(variant)})" if variant else "")
        project = first["access"] in ACCESS_LEVELS
        same = _same_as_user(lns, "USERS_ADMIN")
        if project and not same:
            differs.append(f"- {label} `{meth} {_md(first['path'])}`")
        if project:
            cells = [_cell(_decisions(lns, "ANONYMOUS"))]
            cells += [_cell(_decisions(lns, "USER", r)) for r in PRIV_RELATIONS]
            cells.append("= USER" if same else _by_relation(lns, "USERS_ADMIN"))
            cells.append(_cell(_decisions(lns, "APP_ADMIN")))
            cells.append(_cell(_decisions(lns, "USER", MIXED)))
            for nth in (0, 1):  # NEEDED then SHORT, in expand order
                mixed_acc = [ln for ln in lns if ln["access"] == MIXED_ACCESS]
                cells.append(
                    f"{SYMBOL[mixed_acc[nth]['decision']]} ({mixed_acc[nth]['relation']})"
                    if mixed_acc
                    else "–"
                )
        else:
            cells = [_by_relation(lns, s) for s in OTHER_COLS]
        per = scopes.get(op, {})
        scope = "; ".join(
            f"**{'others' if s == '*' else s.replace('*:', 'any:')}**: {_md(v)}"
            for s, v in per.items()
        )
        res = first["resource"] + (" (set)" if first["multi"] else "")
        line = (
            f"| {label} | `{meth} {_md(first['path'])}` | {_md(first['action'])} | {_md(res)} | "
            + " | ".join(cells)
            + f" | {scope} |"
        )
        if project:
            section = "Project resources"
        elif first["resource"] == "job":
            section = "Jobs"
        elif first["action"] in ("ADMINISTRATE_USERS", "ADMINISTRATE_APP"):
            section = "Administration"
        elif first["action"] == "require_user" and lns[0]["decision"] != ALLOW:
            section = "Any active user"
        elif first["action"] == "require_user":
            section = "Any active user (+ anonymous branch)"
        else:
            section = "No check"
        sections.setdefault(section, []).append(line)
        if "TODO" in first["change"] or any("TODO" in v for v in per.values()):
            todos.append(f"- `{op}` `{meth} {first['path']}` — {_md(first['change'])}")

    out: List[str] = []
    w = out.append
    w("# Subject matrix — who can call what\n")
    w(
        "_Generated by `build_subject_matrix.py` from `access_control_matrix.tsv` and "
        "`access_scopes.tsv` — do not hand-edit. The rules live in the policy "
        "(`ACCESS_MATRIX`), the endpoint mapping and the scopes; this is a view._\n"
    )
    w("## Model\n")
    w("- **Subject** — who calls, the same whatever the resource:")
    w("  - `ANONYMOUS`: no token.")
    w("  - `USER`: active account.")
    w("  - `USERS_ADMIN`, `APP_ADMIN`: active account with that global role.")
    w("  - An inactive account is refused wherever a check runs, like `ANONYMOUS` but with a plain 403.")
    w("  - Planned (`EMAIL_TOKEN_SUBJECTS_PLAN.md`): `REGISTRANT`, `PASSWORD_RESETTER`.")
    w("- **Relation** — how a `USER` / `USERS_ADMIN` is linked to *one* resource (`APP_ADMIN` bypasses it):")
    w(f"  - to a project: its privilege there, `{NO_PRIV}` / `{VIEW}` / `{ANNOTATE}` / `{MANAGE}` (a higher one includes the lower ones);")
    w(f"  - to a job: `{OWNER}` / `{OTHER}`.")
    w("  - A call on a **set** of projects (resource `(set)`) is decided project by project, and every project must pass.")
    w(f"    Column `mixed`: a `USER` on a set with one project at `{MANAGE}` and one at `{NO_PRIV}`, same access level.")
    w("    The answer is for the whole call; scopes (e.g. the 100-object limit) still apply project by project.")
    w(f"    Columns `mixed access {NEEDED}` / `mixed access {SHORT}`: a `USER` on a set with a PRIVATE project and an OPEN one")
    w(f"    where it has no privilege. On the PRIVATE one it holds exactly the privilege the action needs there ({NEEDED}),")
    w(f"    or one level less ({SHORT}); the cell shows the relations used. Each project is decided by its own access level")
    w("    and relation, so one call can give different scopes per project (e.g. only the OPEN one limited to 100 objects).")
    w(f"  - On project rows `USERS_ADMIN` is only expanded with relation `{NO_PRIV}`: the role could only wrongly grant something")
    w("    where the user has no privilege. `= USER` in its column: same answer as `USER:none` (checked for every project row).")
    w("- **Gate** — allowed or refused, per project access level PRIVATE / PUBLIC / OPEN:")
    w("  - `✓` allowed, `✗` 403, `403·nt` no token: 403 `Not authenticated` from the FastAPI dependency, before any check, `404` / `filt` soft gate (not found, or silently left out of a list).")
    w("  - Three symbols = PRIVATE PUBLIC OPEN; one symbol = the same for all three. `–` = not applicable.")
    w(
        "- **Scope** — what an allowed caller gets back, from `access_scopes.tsv`. Keys: `SUBJECT:relation`, "
        "`any:relation` (`*:relation` in the file), `SUBJECT`, `others` (`*`); the first match wins.\n"
    )
    w("## Policy\n")
    w("| action \\ access | PRIVATE | PUBLIC | OPEN |")
    w("|---|---|---|---|")
    for act, (pri, pub, opn) in ACCESS_MATRIX.items():
        w(f"| `{act}` | {pri} | {pub} | {opn} |")
    w("")
    w(f"**{len(keyed)} rows** (entry points × variants), **{len(lines)} decisions**.\n")
    if todos:
        w("## TODO — rule to decide\n")
        out.extend(dict.fromkeys(todos))
        w("")
    if differs:
        w("## USERS_ADMIN differs from USER\n")
        w("On these project rows the users-admin role changes the answer; check it is wanted.\n")
        out.extend(differs)
        w("")
    for section in [
        "Project resources",
        "Any active user",
        "Any active user (+ anonymous branch)",
        "Jobs",
        "Administration",
        "No check",
    ]:
        if section not in sections:
            continue
        cols = PROJECT_COLS if section == "Project resources" else OTHER_COLS
        w(f"## {section}  ({len(sections[section])})\n")
        w("| entry point | path | action | resource | " + " | ".join(cols) + " | scope |")
        w("|" + "---|" * (len(cols) + 5))
        out.extend(sorted(sections[section]))
        w("")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(out))


def main(argv: Optional[List[str]] = None) -> int:
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description="Build the subject / relation / gate / scope matrix.")
    ap.add_argument("--src", default=os.path.join(here, "access_control_matrix.tsv"))
    ap.add_argument("--scopes", default=os.path.join(here, "access_scopes.tsv"))
    ap.add_argument("--tsv", default=os.path.join(here, "subject_matrix.tsv"))
    ap.add_argument("--md", default=os.path.join(here, "SUBJECT_MATRIX.md"))
    args = ap.parse_args(argv)

    with open(args.src, encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh, delimiter="\t"))
    scopes = load_scopes(args.scopes)
    unknown = sorted(set(scopes) - {r["operation_id"] for r in rows})
    lines = expand(rows, scopes)
    write_tsv(lines, args.tsv)
    write_md(lines, scopes, args.md)
    print(f"{len(rows)} entry points -> {len(lines)} decisions")
    print(f"wrote {args.tsv}")
    print(f"wrote {args.md}")
    if unknown:
        print("scopes for unknown operation_ids: " + ", ".join(unknown))
    return 0


if __name__ == "__main__":
    sys.exit(main())
