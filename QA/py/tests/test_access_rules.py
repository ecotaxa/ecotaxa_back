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
    Rule,
    Rules,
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
    Rules.PUBLIC: ("G2", "anon ✓ · user ✓ · uadm ✓ · admin ✓"),
    Rules.LOGGED_IN: ("G1", "anon nt · user ✓ · uadm ✓ · admin ✓"),
    Rules.LOGGED_IN_OPT: ("G18", "anon ✗ · user ✓ · uadm ✓ · admin ✓"),
    Rules.APP_ADMIN: ("G13", "anon nt · user ✗ · uadm ✗ · admin ✓"),
    Rules.USERS_ADMIN: ("G16", "anon nt · user ✗ · uadm ✓ · admin ✓"),
    Rules.USERS_ADMIN_OPT: ("G17", "anon ✗ · user ✗ · uadm ✓ · admin ✓"),
    Rules.USERS_ADMIN_FILTER: ("G35", "anon nt · user filt · uadm ✓ · admin ✓"),
    Rules.JOB_OWNER: (
        "G9",
        "anon nt · user:owner ✓ · user:other ✗ · uadm:owner ✓ · uadm:other ✗ · admin ✓",
    ),
    Rules.PROJECT_READ: (
        "G6",
        "anon ✗✗✓ · user:none ✗✓✓ · user:View ✓ · user:Annotate ✓ · user:Manage ✓ · uadm:none ✗✓✓ · admin ✓",
    ),
    Rules.PROJECT_READ_LOGGED: (
        "G26",
        "anon nt · user:none ✗✓✓ · user:View ✓ · user:Annotate ✓ · user:Manage ✓ · uadm:none ✗✓✓ · admin ✓",
    ),
    Rules.PROJECT_ANNOTATE: (
        "G5",
        "anon nt · user:none ✗ · user:View ✗ · user:Annotate ✓ · user:Manage ✓ · uadm:none ✗ · admin ✓",
    ),
    Rules.PROJECT_ANNOTATE_OPT: (
        "G33",
        "anon ✗ · user:none ✗ · user:View ✗ · user:Annotate ✓ · user:Manage ✓ · uadm:none ✗ · admin ✓",
    ),
    Rules.PROJECT_MANAGE: (
        "G8",
        "anon nt · user:none ✗ · user:View ✗ · user:Annotate ✗ · user:Manage ✓ · uadm:none ✗ · admin ✓",
    ),
    Rules.PROJECT_MANAGE_OPT: (
        "G37",
        "anon ✗ · user:none ✗ · user:View ✗ · user:Annotate ✗ · user:Manage ✓ · uadm:none ✗ · admin ✓",
    ),
    Rules.PROJECT_MANAGE_HIDE: (
        "G21",
        "anon nt · user:none 404 · user:View 404 · user:Annotate 404 · user:Manage ✓ · uadm:none 404 · admin ✓",
    ),
    Rules.PROJECT_MANAGE_FILTER: (
        "G22",
        "anon nt · user:none filt · user:View filt · user:Annotate filt · user:Manage ✓ · uadm:none filt · admin ✓",
    ),
    # collection rules: not probed yet, the policy of COLLECTION_ACCESS_PLAN.md
    Rules.COLLECTION_READ_HIDE: (
        "-",
        "anon nt · user:none 404 · user:associate ✓ · user:Manage ✓ · uadm:none 404 · admin ✓",
    ),
    Rules.COLLECTION_READ_FILTER: (
        "-",
        "anon nt · user:none filt · user:associate ✓ · user:Manage ✓ · uadm:none filt · admin ✓",
    ),
    Rules.COLLECTION_MANAGE: (
        "-",
        "anon nt · user:none ✗ · user:associate ✗ · user:Manage ✓ · uadm:none ✗ · admin ✓",
    ),
    Rules.COLLECTION_MANAGE_HIDE: (
        "-",
        "anon nt · user:none 404 · user:associate 404 · user:Manage ✓ · uadm:none 404 · admin ✓",
    ),
    Rules.PROJECT_EXPORT: (
        "G10",
        "anon nt · user:none ✗✗✓ · user:View ✗✗✓ · user:Annotate ✓ · user:Manage ✓ · uadm:none ✗✗✓ · admin ✓",
    ),
    # email-token rules: the probed subjects only, the token callers are not probed yet
    Rules.LOGGED_IN_OR_REGISTRANT: ("G31", "anon ✗ · user ✓ · uadm ✓ · admin ✓"),
    Rules.USERS_ADMIN_OR_REGISTRANT: ("G17", "anon ✗ · user ✗ · uadm ✓ · admin ✓"),
    Rules.PASSWORD_RESET: ("-", "anon ✓ · user ✓ · uadm ✓ · admin ✓"),
    Rules.PROJECT_EXPORT_FULL: (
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


def _computed(rul: Rule) -> Dict[str, List[str]]:
    """Same shape as _parse, from the catalog (one decision per access level)."""
    out: Dict[str, List[str]] = {}
    for subject, relation, access in expand(rul):
        key = SHORT[subject] + ("" if relation == NO_RELATION else ":" + relation)
        out.setdefault(key, []).append(expected(rul, subject, relation, access))
    return out


def test_every_rule_is_measured():
    assert set(MEASURED) == set(RULES.values())


@pytest.mark.parametrize("rul", MEASURED, ids=lambda rul: rul.name)
def test_rule_matches_probe(rul):
    group, row = MEASURED[rul]
    measured = _parse(row)
    computed = _computed(rul)
    assert set(computed) == set(measured), group
    for key, decisions in computed.items():
        want = measured[key]
        if len(want) == 1:  # same answer on every access level
            want = want * len(decisions)
        assert decisions == want, (rul.name, group, key)


def test_catalog_entries():
    for name, rul in RULES.items():
        assert rul.name == name
        assert rul.description
        assert (rul.action is None) == (rul.resource in (Res.NONE, Res.JOB) or name.startswith("LOGGED_IN"))
    with pytest.raises(KeyError):
        rule("nope")


def test_multi_project_sets():
    manage = Rules.PROJECT_MANAGE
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

    export = Rules.PROJECT_EXPORT
    mixed_access = [c for c in expand(export, multi=True) if c[2] == MIXED_ACCESS]
    assert [c[1] for c in mixed_access] == ["PRIVATE:Annotate+OPEN:none", "PRIVATE:View+OPEN:none"]
    # OPEN is exportable by anyone: only the PRIVATE privilege decides
    assert [expected(export, *c) for c in mixed_access] == [ALLOW, DENY]

    read = Rules.PROJECT_READ
    mixed_access = [c for c in expand(read, multi=True) if c[2] == MIXED_ACCESS]
    assert [c[1] for c in mixed_access] == ["PRIVATE:View+OPEN:none", "PRIVATE:none+OPEN:none"]
    assert [expected(read, *c) for c in mixed_access] == [ALLOW, DENY]


def test_multi_only_for_projects():
    for rul in (Rules.PUBLIC, Rules.LOGGED_IN, Rules.JOB_OWNER, Rules.USERS_ADMIN):
        assert expand(rul, multi=True) == expand(rul)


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


# --------------------------------------------------------------------------- #
# Truth table of the decision core: every subject x privilege x access level x action
# --------------------------------------------------------------------------- #
from BO.AccessControl import (  # noqa: E402
    ACT_ADMINISTRATE,
    ACT_ADMINISTRATE_APP,
    ACT_ADMINISTRATE_USERS,
    ACT_ANNOTATE,
    ACT_CREATE_PROJECT,
    ACT_CREATE_TAXON,
    ACT_READ,
    GLOBAL_MATRIX,
    decide_global,
)

# subject -> facts; "user:<privilege>" holds that privilege on the project
_SUBJECT_FACTS = {
    "anon": dict(is_anonymous=True, is_active=False, is_app_admin=False, is_users_admin=False),
    "inactive": dict(is_anonymous=False, is_active=False, is_app_admin=False, is_users_admin=False),
    "user:none": dict(is_anonymous=False, is_active=True, is_app_admin=False, is_users_admin=False),
    "user:View": dict(is_anonymous=False, is_active=True, is_app_admin=False, is_users_admin=False),
    "user:Annotate": dict(is_anonymous=False, is_active=True, is_app_admin=False, is_users_admin=False),
    "user:Manage": dict(is_anonymous=False, is_active=True, is_app_admin=False, is_users_admin=False),
    "uadm:none": dict(is_anonymous=False, is_active=True, is_app_admin=False, is_users_admin=True),
    "admin": dict(is_anonymous=False, is_active=True, is_app_admin=True, is_users_admin=False),
}

# action -> subject -> allowed on PRIVATE PUBLIC OPEN (1 allowed, 0 refused)
PROJECT_TRUTH = {
    ACT_READ: {
        "anon": "001", "inactive": "000", "user:none": "011", "user:View": "111",
        "user:Annotate": "111", "user:Manage": "111", "uadm:none": "011", "admin": "111",
    },
    ACT_ANNOTATE: {
        "anon": "000", "inactive": "000", "user:none": "000", "user:View": "000",
        "user:Annotate": "111", "user:Manage": "111", "uadm:none": "000", "admin": "111",
    },
    ACT_ADMINISTRATE: {
        "anon": "000", "inactive": "000", "user:none": "000", "user:View": "000",
        "user:Annotate": "000", "user:Manage": "111", "uadm:none": "000", "admin": "111",
    },
    ACT_EXPORT: {
        "anon": "000", "inactive": "000", "user:none": "001", "user:View": "001",
        "user:Annotate": "111", "user:Manage": "111", "uadm:none": "001", "admin": "111",
    },
    ACT_EXPORT_FULL: {
        "anon": "000", "inactive": "000", "user:none": "001", "user:View": "001",
        "user:Annotate": "001", "user:Manage": "111", "uadm:none": "001", "admin": "111",
    },
}  # fmt: skip


def _subject_facts(subject: str) -> SubjectFacts:
    _, _, privilege = subject.partition(":")
    return SubjectFacts(
        project_privileges=frozenset([privilege] if privilege not in ("", "none") else []),
        # for global actions, "user:Manage" manages a project (CREATE_TAXON)
        manages_a_project=privilege == "Manage",
        **_SUBJECT_FACTS[subject],
    )


@pytest.mark.parametrize("action", sorted(PROJECT_TRUTH))
def test_project_truth_table(action):
    assert set(PROJECT_TRUTH[action]) == set(_SUBJECT_FACTS)
    levels = [AccessLevelEnum.PRIVATE, AccessLevelEnum.PUBLIC, AccessLevelEnum.OPEN]
    for subject, want in PROJECT_TRUTH[action].items():
        got = "".join(
            "1" if decide_project(_subject_facts(subject), lvl.value, action) else "0"
            for lvl in levels
        )
        assert got == want, (action, subject)


def test_project_truth_table_covers_the_catalog():
    # every action used by a project rule is in the truth table
    used = {r.action for r in RULES.values() if r.resource == Res.PROJECT}
    assert used <= set(PROJECT_TRUTH)


# action -> subject -> allowed (1) or refused (0), for global actions. Same answers as
# RightsBO.get_allowed_actions, written independently (GLOBAL_MATRIX).
GLOBAL_TRUTH = {
    ACT_CREATE_PROJECT: {
        "anon": 0, "inactive": 0, "user:none": 1, "user:View": 1,
        "user:Annotate": 1, "user:Manage": 1, "uadm:none": 1, "admin": 1,
    },
    ACT_CREATE_TAXON: {
        "anon": 0, "inactive": 0, "user:none": 0, "user:View": 0,
        "user:Annotate": 0, "user:Manage": 1, "uadm:none": 0, "admin": 1,
    },
    ACT_ADMINISTRATE_USERS: {
        "anon": 0, "inactive": 0, "user:none": 0, "user:View": 0,
        "user:Annotate": 0, "user:Manage": 0, "uadm:none": 1, "admin": 1,
    },
    ACT_ADMINISTRATE_APP: {
        "anon": 0, "inactive": 0, "user:none": 0, "user:View": 0,
        "user:Annotate": 0, "user:Manage": 0, "uadm:none": 0, "admin": 1,
    },
}  # fmt: skip


@pytest.mark.parametrize("action", sorted(GLOBAL_TRUTH))
def test_global_truth_table(action):
    assert set(GLOBAL_TRUTH[action]) == set(_SUBJECT_FACTS)
    for subject, want in GLOBAL_TRUTH[action].items():
        assert decide_global(_subject_facts(subject), action) == bool(want), (action, subject)


def test_global_matrix_covers_every_global_action():
    assert set(GLOBAL_MATRIX) == set(GLOBAL_TRUTH)


# --------------------------------------------------------------------------- #
# Every route declares its rule (openapi_extra=access(...) in main.py / OpenID.py)
# --------------------------------------------------------------------------- #
def test_every_route_declares_a_known_rule(fastapi):
    # Via the fastapi fixture: a valid config, and the startup added the TUS upload routes.
    import main
    from BO.AccessRules import ACCESS_EXTRA_KEY

    main.app.openapi_schema = None  # A schema cached before the startup lacks the TUS routes
    schema = main.app.openapi()
    without, unknown = [], []
    for path, operations in schema["paths"].items():
        for method, operation in operations.items():
            where = "%s %s (%s)" % (method.upper(), path, operation.get("operationId"))
            declared = operation.get(ACCESS_EXTRA_KEY)
            if declared is None:
                without.append(where)
                continue
            names = [declared] if isinstance(declared, str) else list(declared.values())
            unknown += [where + ": " + n for n in names if n not in RULES]
    assert without == [], "routes without access rule"
    assert unknown == [], "routes with an unknown rule"
