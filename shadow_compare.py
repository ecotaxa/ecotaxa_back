# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2026  Picheral, Colin, Irisson (UPMC-CNRS)
#
"""
Shadow comparison on a real database: for real users x real projects, every RightsBO
check decorated with ``@shadow_check`` (py/BO/AccessShadow.py) is run, and its answer
compared with ``AccessControl.probe()`` on the same question. Same code path as the shadow
mode in production, but every comparison is recorded, not only the diffs, and no HTTP,
token or container log is needed.

Read-only: the connection is opened read-only (RO_DB_* of the configuration) and the
checks are called with ``update_preference=False`` (no recent-projects update).

Subjects: every active app admin, users admin and "Project creator" (role 3, unknown to
the code), a sample of plain active users, every non-active user (blocked / inactive /
pending), a user id that does not exist, and anonymous.
Projects, per user: the projects they hold a privilege on (capped), some projects of each
access level they hold none on, and a project id that does not exist.

Run from py/ (for config.ini):
    myvenv/bin/python3.14 ../shadow_compare.py [--plain 300] [--others 3] [--out ../SHADOW_COMPARE]
Writes SHADOW_COMPARE.md (summary, diffs grouped) and SHADOW_COMPARE.csv (one row per diff,
or per comparison with --all-rows).
"""
import argparse
import csv
import random
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO_ROOT / "py"))

import BO.AccessShadow as access_shadow  # noqa: E402
from API_operations.helpers.Service import Service  # noqa: E402
from BO.AccessControl import NOT_AUTHORIZED, AccessControl, Subject  # noqa: E402
from BO.Rights import Action, RightsBO  # noqa: E402
from DB.User import Role  # noqa: E402
from DB.helpers.ORM import text  # noqa: E402
from helpers.AppConfig import Config  # noqa: E402

ACCESS_NAMES = {"0": "PRIVATE", "1": "PUBLIC", "2": "OPEN"}
# Only the questions the code asks (grep the callers when they change):
PROJECT_ACTIONS = (Action.READ, Action.ANNOTATE, Action.ADMINISTRATE)
# exports/ForProject.py: ANNOTATE, or ADMINISTRATE for backup / with images
EXPORT_ACTIONS = (Action.ANNOTATE, Action.ADMINISTRATE)
# API_operations/admin/*: only the app admin role is checked this way
ROLE_CHECKS = (Role.APP_ADMINISTRATOR,)
STATUS_NAMES = {1: "active", 0: "inactive", -1: "blocked", 2: "pending"}
MISSING_PROJECT = 2_000_000_000


@dataclass
class Comparison:
    method: str
    user_id: Optional[int]
    category: str
    action: str
    resource: str
    access: str
    privilege: str
    old: str
    new: str


class Recorder:
    """Replaces BO.AccessShadow.compare: the same question to AccessControl, every answer kept."""

    def __init__(self) -> None:
        self.rows: List[Comparison] = []
        self.context: Dict[str, str] = {}

    def compare(self, method: str, question, old: str) -> None:
        if question is None:
            return
        session, user_id, action, spec = question
        try:
            decision = AccessControl(session).probe(
                Subject(user_id), action, access_shadow._resource(spec)
            )
            new = (
                access_shadow.ALLOW
                if decision.allowed
                else (decision.reason or NOT_AUTHORIZED)
            )
        except Exception as exc:
            new = "ERROR %r" % exc
        self.rows.append(
            Comparison(
                method=method,
                user_id=user_id,
                category=self.context.get("category", ""),
                action=access_shadow._action_name(action),
                resource=access_shadow._spec_text(spec),
                access=self.context.get("access", ""),
                privilege=self.context.get("privilege", ""),
                old=old,
                new=new,
            )
        )


# -- picking real subjects and projects ----------------------------------------------------
def pick_users(session, plain: int, seed: str) -> List[Tuple[int, str]]:
    """(user id, category) of the subjects."""
    rows = session.execute(
        text(
            "SELECT u.id, u.status, coalesce(array_agg(ur.role_id) FILTER (WHERE ur.role_id IS NOT NULL), '{}') "
            "FROM users u LEFT JOIN users_roles ur ON ur.user_id = u.id GROUP BY u.id, u.status"
        )
    ).all()
    chosen: List[Tuple[int, str]] = []
    plain_pool = []
    for user_id, status, roles in rows:
        roles = set(roles)
        if status != 1:
            chosen.append((user_id, STATUS_NAMES.get(status, "status %s" % status)))
        elif 1 in roles:
            chosen.append((user_id, "app_admin"))
        elif 2 in roles:
            chosen.append((user_id, "users_admin"))
        elif 3 in roles:
            chosen.append((user_id, "project_creator"))
        else:
            plain_pool.append(user_id)
    rnd = random.Random(seed)
    rnd.shuffle(plain_pool)
    chosen += [(uid, "plain") for uid in plain_pool[:plain]]
    max_id = max(r[0] for r in rows)
    chosen.append((max_id + 1000, "no_such_user"))
    return chosen


class Projects:
    def __init__(self, session, seed: str):
        self.access: Dict[int, str] = {
            pid: acc for pid, acc in session.execute(text("SELECT projid, access FROM projects")).all()
        }
        self.by_access: Dict[str, List[int]] = defaultdict(list)
        for pid, acc in self.access.items():
            self.by_access[acc].append(pid)
        self.privs: Dict[int, Dict[int, str]] = defaultdict(dict)
        for member, projid, privilege in session.execute(
            text("SELECT member, projid, privilege FROM projectspriv")
        ).all():
            self.privs[member][projid] = privilege
        self.rnd = random.Random(seed)

    def for_user(self, user_id: Optional[int], own_cap: int, others: int) -> List[int]:
        own = sorted(self.privs.get(user_id, {})) if user_id is not None else []
        if len(own) > own_cap:
            own = self.rnd.sample(own, own_cap)
        ret = list(own)
        for acc in sorted(self.by_access):
            pool = [p for p in self.rnd.sample(self.by_access[acc], min(len(self.by_access[acc]), others * 4))
                    if p not in self.privs.get(user_id, {})]
            ret += pool[:others]
        return ret + [MISSING_PROJECT]

    def describe(self, user_id: Optional[int], prj_id: int) -> Tuple[str, str]:
        access = ACCESS_NAMES.get(self.access.get(prj_id, ""), "missing")
        privilege = self.privs.get(user_id, {}).get(prj_id, "none") if user_id is not None else "-"
        return access, privilege


# -- the checks ----------------------------------------------------------------------------
def run_check(rec: Recorder, func, *args, **kwargs) -> None:
    """Call a decorated RightsBO check, keep going whatever it answers."""
    try:
        func(*args, **kwargs)
    except AssertionError:
        pass


def check_user(conn, rec: Recorder, prjs: Projects, user_id: int, category: str, own_cap: int, others: int) -> None:
    session = conn.get_session()
    try:
        rec.context = {"category": category, "access": "-", "privilege": "-"}
        run_check(rec, RightsBO.user_wants_create_project, session, user_id)
        run_check(rec, RightsBO.user_can_add_taxonomy, session, user_id)
        for role in ROLE_CHECKS:
            run_check(rec, RightsBO.user_has_role, session, user_id, role)
        projects = prjs.for_user(user_id, own_cap, others)
        for prj_id in projects:
            access, privilege = prjs.describe(user_id, prj_id)
            rec.context = {"category": category, "access": access, "privilege": privilege}
            for action in PROJECT_ACTIONS:
                run_check(rec, RightsBO.user_wants, session, user_id, action, prj_id, update_preference=False)
            for action in EXPORT_ACTIONS:
                run_check(rec, RightsBO.user_wants_export, session, user_id, action, prj_id, update_preference=False)
        # sets: own projects, own + others, with a missing one at the end
        own = [p for p in projects if p in prjs.privs.get(user_id, {})]
        sets = {"own": own, "all": projects[:-1], "all+missing": projects}
        for label, prj_set in sets.items():
            rec.context = {"category": category, "access": "set:" + label, "privilege": "-"}
            run_check(rec, RightsBO.user_wants_read_all, session, user_id, prj_set)
    finally:
        session.rollback()
        session.close()


def check_anonymous(conn, rec: Recorder, prjs: Projects, others: int) -> None:
    session = conn.get_session()
    try:
        projects = prjs.for_user(None, 0, others)
        for prj_id in projects:
            access, privilege = prjs.describe(None, prj_id)
            rec.context = {"category": "anonymous", "access": access, "privilege": privilege}
            for action in PROJECT_ACTIONS:
                run_check(rec, RightsBO.anonymous_wants, session, action, prj_id)
        open_ones = [p for p in projects if prjs.access.get(p) == "2"]
        sets = {"open": open_ones, "all": projects[:-1], "all+missing": projects}
        for label, prj_set in sets.items():
            rec.context = {"category": "anonymous", "access": "set:" + label, "privilege": "-"}
            run_check(rec, RightsBO.anonymous_wants_read_all, session, prj_set)
    finally:
        session.rollback()
        session.close()


# -- report --------------------------------------------------------------------------------
def write_reports(out: Path, rows: List[Comparison], meta: Dict[str, Any], all_rows: bool) -> None:
    diffs = [r for r in rows if r.old != r.new]
    fields = list(Comparison.__dataclass_fields__)
    with open(out.with_suffix(".csv"), "w", encoding="utf-8", newline="") as fh:
        wrt = csv.writer(fh)
        wrt.writerow(fields)
        for r in rows if all_rows else diffs:
            wrt.writerow([getattr(r, f) for f in fields])

    md: List[str] = ["# Shadow comparison on a real database\n",
                     "_Written by `shadow_compare.py`: each `@shadow_check` RightsBO check (old) "
                     "against `AccessControl.probe()` (new), same question._\n", "## Run\n"]
    md += [f"- {k}: {v}" for k, v in meta.items()]
    md += ["", "## Totals\n", f"- comparisons: {len(rows)}", f"- agree: {len(rows) - len(diffs)}",
           f"- disagree: {len(diffs)}", ""]
    md += ["| method | comparisons | disagree |", "|---|---|---|"]
    per_method = Counter(r.method for r in rows)
    diff_method = Counter(r.method for r in diffs)
    md += [f"| {m} | {n} | {diff_method.get(m, 0)} |" for m, n in sorted(per_method.items())]
    md += ["", "| subject category | comparisons | users | disagree |", "|---|---|---|---|"]
    per_cat = Counter(r.category for r in rows)
    users_cat: Dict[str, set] = defaultdict(set)
    for r in rows:
        users_cat[r.category].add(r.user_id)
    diff_cat = Counter(r.category for r in diffs)
    md += [f"| {c} | {n} | {len(users_cat[c])} | {diff_cat.get(c, 0)} |" for c, n in sorted(per_cat.items())]
    md += ["", "## Disagreements, grouped\n"]
    if not diffs:
        md.append("None.")
    else:
        groups: Dict[Tuple, List[Comparison]] = defaultdict(list)
        for r in diffs:
            groups[(r.method, r.action, r.category, r.access, r.privilege, r.old, r.new)].append(r)
        md += ["| method | action | subject | access | privilege | old | new | count | example user / resource |",
               "|---|---|---|---|---|---|---|---|---|"]
        for key, lst in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0])):
            ex = lst[0]
            md.append("| " + " | ".join(str(k) for k in key) + f" | {len(lst)} | {ex.user_id} / {ex.resource} |")
    md.append("")
    out.with_suffix(".md").write_text("\n".join(md), encoding="utf-8")


def main() -> None:
    par = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    par.add_argument("--plain", type=int, default=300, help="plain active users sampled")
    par.add_argument("--own-cap", type=int, default=40, help="max own projects per user")
    par.add_argument("--others", type=int, default=3, help="projects per access level without privilege")
    par.add_argument("--seed", default="shadow")
    par.add_argument("--all-rows", action="store_true", help="CSV with every comparison, not only diffs")
    par.add_argument("--out", default=str(REPO_ROOT / "SHADOW_COMPARE"))
    args = par.parse_args()

    config = Config()
    if not config.get_access_shadow():
        sys.exit("ACCESS_SHADOW is off in this configuration: the checks would not be compared")
    conn = Service.build_connection(config, read_only=True)
    host, port, db_name = config.get_db_address(read_only=True)

    rec = Recorder()
    access_shadow.compare = rec.compare  # the decorated checks look it up at each call
    started = datetime.now()
    t0 = time.monotonic()
    with conn.get_session() as session:
        users = pick_users(session, args.plain, args.seed)
        prjs = Projects(session, args.seed)
    check_anonymous(conn, rec, prjs, args.others)
    for num, (user_id, category) in enumerate(users, 1):
        check_user(conn, rec, prjs, user_id, category, args.own_cap, args.others)
        if num % 50 == 0:
            n_diff = sum(1 for r in rec.rows if r.old != r.new)
            print(f"{num}/{len(users)} users, {len(rec.rows)} comparisons, {n_diff} diffs", flush=True)
    meta = {
        "database": f"{host}:{port}/{db_name} (read-only)",
        "started": started.strftime("%Y-%m-%d %H:%M"),
        "duration": "%d s" % (time.monotonic() - t0),
        "subjects": dict(Counter(c for _u, c in users), anonymous=1),
        "per user": f"own projects (max {args.own_cap}) + {args.others} per access level without "
                    f"privilege + 1 missing; sets own / all / all+missing",
        "seed": args.seed,
    }
    out = Path(args.out)
    write_reports(out, rec.rows, meta, args.all_rows)
    n_diff = sum(1 for r in rec.rows if r.old != r.new)
    print(f"{len(rec.rows)} comparisons, {n_diff} diffs: wrote {out.with_suffix('.md')} and .csv")


if __name__ == "__main__":
    main()
