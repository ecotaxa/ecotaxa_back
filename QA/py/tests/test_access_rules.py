# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2026  Picheral, Colin, Irisson (UPMC-CNRS)
#
# The access rule catalog (py/BO/AccessRules.py), without DB.
#
# Each rule must give, for every probed case, the answer measured on the API by the
# subject x action probe. The expected rows below are copied from the "rule" column of
# PROBE_RESULTS_GROUPED.md (notation: ✓ allow, ✗ 403, nt 403 no token, 404, filt
# filtered; three symbols = PRIVATE PUBLIC OPEN).
import re
from typing import Dict, List

import pytest

from BO.AccessControl import (
    ACT_EXPORT,
    ACT_EXPORT_FULL,
    SubjectFacts,
    decide_project,
)
from BO.AccessRules import (
    ALLOW,
    APP_ADMIN,
    ANONYMOUS,
    DENY,
    FILTERED,
    MIXED,
    MIXED_ACCESS,
    NO_RELATION,
    NO_TOKEN,
    NOT_FOUND,
    RULES,
    USER,
    USERS_ADMIN,
    Res,
    expand,
    expected,
    rule,
)
from BO.DataLicense import AccessLevelEnum

# rule -> (probe group, measured row)
MEASURED = {
    "PUBLIC": ("G2", "anon ✓ · user ✓ · uadm ✓ · admin ✓"),
    "LOGGED_IN": ("G1", "anon nt · user ✓ · uadm ✓ · admin ✓"),
    "LOGGED_IN_OPT": ("G18", "anon ✗ · user ✓ · uadm ✓ · admin ✓"),
    "APP_ADMIN": ("G13", "anon nt · user ✗ · uadm ✗ · admin ✓"),
    "USERS_ADMIN": ("G16", "anon nt · user ✗ · uadm ✓ · admin ✓"),
    "USERS_ADMIN_OPT": ("G17", "anon ✗ · user ✗ · uadm ✓ · admin ✓"),
    "USERS_ADMIN_FILTER": ("G35", "anon nt · user filt · uadm ✓ · admin ✓"),
    "JOB_OWNER": (
        "G9",
        "anon nt · user:owner ✓ · user:other ✗ · uadm:owner ✓ · uadm:other ✗ · admin ✓",
    ),
    "PROJECT_READ": (
        "G6",
        "anon ✗✗✓ · user:none ✗✓✓ · user:View ✓ · user:Annotate ✓ · user:Manage ✓ · uadm:none ✗✓✓ · admin ✓",
    ),
    "PROJECT_READ_LOGGED": (
        "G26",
        "anon nt · user:none ✗✓✓ · user:View ✓ · user:Annotate ✓ · user:Manage ✓ · uadm:none ✗✓✓ · admin ✓",
    ),
    "PROJECT_ANNOTATE": (
        "G5",
        "anon nt · user:none ✗ · user:View ✗ · user:Annotate ✓ · user:Manage ✓ · uadm:none ✗ · admin ✓",
    ),
    "PROJECT_ANNOTATE_OPT": (
        "G33",
        "anon ✗ · user:none ✗ · user:View ✗ · user:Annotate ✓ · user:Manage ✓ · uadm:none ✗ · admin ✓",
    ),
    "PROJECT_MANAGE": (
        "G8",
        "anon nt · user:none ✗ · user:View ✗ · user:Annotate ✗ · user:Manage ✓ · uadm:none ✗ · admin ✓",
    ),
    "PROJECT_MANAGE_OPT": (
        "G37",
        "anon ✗ · user:none ✗ · user:View ✗ · user:Annotate ✗ · user:Manage ✓ · uadm:none ✗ · admin ✓",
    ),
    "PROJECT_MANAGE_HIDE": (
        "G21",
        "anon nt · user:none 404 · user:View 404 · user:Annotate 404 · user:Manage ✓ · uadm:none 404 · admin ✓",
    ),
    "PROJECT_MANAGE_FILTER": (
        "G22",
        "anon nt · user:none filt · user:View filt · user:Annotate filt · user:Manage ✓ · uadm:none filt · admin ✓",
    ),
    "PROJECT_EXPORT": (
        "G10",
        "anon nt · user:none ✗✗✓ · user:View ✗✗✓ · user:Annotate ✓ · user:Manage ✓ · uadm:none ✗✗✓ · admin ✓",
    ),
    "PROJECT_EXPORT_FULL": (
        "G12",
        "anon nt · user:none ✗✗✓ · user:View ✗✗✓ · user:Annotate ✗✗✓ · user:Manage ✓ · uadm:none ✗✗✓ · admin ✓",
    ),
}

SYMBOLS = {"✓": ALLOW, "✗": DENY, "nt": NO_TOKEN, "404": NOT_FOUND, "filt": FILTERED}
SHORT = {ANONYMOUS: "anon", USER: "user", USERS_ADMIN: "uadm", APP_ADMIN: "admin"}


def _parse(row: str) -> Dict[str, List[str]]:
    """'anon ✗✗✓ · user:none ✗' -> {'anon': [403, 403, allow], 'user:none': [403]}"""
    out = {}
    for cell in row.split(" · "):
        key, syms = cell.split(" ")
        out[key] = [SYMBOLS[s] for s in re.findall(r"✓|✗|nt|404|filt", syms)]
    return out


def _computed(name: str) -> Dict[str, List[str]]:
    """Same shape as _parse, from the catalog (one decision per access level)."""
    rul = rule(name)
    out: Dict[str, List[str]] = {}
    for subject, relation, access in expand(rul):
        key = SHORT[subject] + ("" if relation == NO_RELATION else ":" + relation)
        out.setdefault(key, []).append(expected(rul, subject, relation, access))
    return out


def test_every_rule_is_measured():
    assert set(MEASURED) == set(RULES)


@pytest.mark.parametrize("name", sorted(MEASURED))
def test_rule_matches_probe(name):
    group, row = MEASURED[name]
    measured = _parse(row)
    computed = _computed(name)
    assert set(computed) == set(measured), group
    for key, decisions in computed.items():
        want = measured[key]
        if len(want) == 1:  # same answer on every access level
            want = want * len(decisions)
        assert decisions == want, (name, group, key)


def test_catalog_entries():
    for name, rul in RULES.items():
        assert rul.name == name
        assert rul.description
        assert (rul.action is None) == (rul.resource in (Res.NONE, Res.JOB) or name.startswith("LOGGED_IN"))
    with pytest.raises(KeyError):
        rule("nope")


def test_multi_project_sets():
    manage = rule("PROJECT_MANAGE")
    cases = expand(manage, multi=True)
    # one project managed, one not: refused
    mixed = [c for c in cases if c[1] == MIXED]
    assert len(mixed) == 3
    assert {expected(manage, *c) for c in mixed} == {DENY}
    # PRIVATE project with exactly the needed privilege + OPEN one without: refused,
    # Manage is needed on the OPEN one too
    mixed_access = [c for c in cases if c[2] == MIXED_ACCESS]
    assert [c[1] for c in mixed_access] == ["PRIVATE:Manage+OPEN:none", "PRIVATE:Annotate+OPEN:none"]
    assert [expected(manage, *c) for c in mixed_access] == [DENY, DENY]

    export = rule("PROJECT_EXPORT")
    mixed_access = [c for c in expand(export, multi=True) if c[2] == MIXED_ACCESS]
    assert [c[1] for c in mixed_access] == ["PRIVATE:Annotate+OPEN:none", "PRIVATE:View+OPEN:none"]
    # OPEN is exportable by anyone: only the PRIVATE privilege decides
    assert [expected(export, *c) for c in mixed_access] == [ALLOW, DENY]

    read = rule("PROJECT_READ")
    mixed_access = [c for c in expand(read, multi=True) if c[2] == MIXED_ACCESS]
    assert [c[1] for c in mixed_access] == ["PRIVATE:View+OPEN:none", "PRIVATE:none+OPEN:none"]
    assert [expected(read, *c) for c in mixed_access] == [ALLOW, DENY]


def test_multi_only_for_projects():
    for name in ("PUBLIC", "LOGGED_IN", "JOB_OWNER", "USERS_ADMIN"):
        assert expand(rule(name), multi=True) == expand(rule(name))


@pytest.mark.parametrize(
    "action, privilege, decisions",
    [
        # PRIVATE PUBLIC OPEN
        (ACT_EXPORT, "", [False, False, True]),
        (ACT_EXPORT, "View", [False, False, True]),
        (ACT_EXPORT, "Annotate", [True, True, True]),
        (ACT_EXPORT_FULL, "Annotate", [False, False, True]),
        (ACT_EXPORT_FULL, "Manage", [True, True, True]),
    ],
)
def test_export_policy(action, privilege, decisions):
    facts = SubjectFacts(
        is_anonymous=False,
        is_active=True,
        is_app_admin=False,
        is_users_admin=False,
        project_privileges=frozenset([privilege] if privilege else []),
    )
    levels = [AccessLevelEnum.PRIVATE, AccessLevelEnum.PUBLIC, AccessLevelEnum.OPEN]
    assert [decide_project(facts, lvl.value, action) for lvl in levels] == decisions
    anonymous = SubjectFacts(
        is_anonymous=True, is_active=False, is_app_admin=False, is_users_admin=False
    )
    assert not any(decide_project(anonymous, lvl.value, action) for lvl in levels)
