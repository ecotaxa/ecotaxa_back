# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2026  Picheral, Colin, Irisson (UPMC-CNRS)
#
"""
Catalog of named access rules (draft -- not yet wired into the app).

Each entry point will declare one :class:`Rule` (``x-access-rule`` in OpenAPI, see
``ACCESS_RULES_PLAN.md``). A rule says *which action* is checked, *on what kind
of resource*, whether a token is *required* by the route, and how a *refusal*
shows to the caller.

The policy itself (what PRIVATE / PUBLIC / OPEN grant) is not repeated here:
:func:`expected` calls the DB-free decision core of :mod:`BO.AccessControl`.

:func:`expand` lists the (subject, relation, access level) cases to probe for a
rule, and :func:`expected` gives the answer the API must return for each. The
strings are the ones of the subject x action probe.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple, Union

from BO.AccessControl import (
    ACT_ADMINISTRATE,
    ACT_ADMINISTRATE_APP,
    ACT_ADMINISTRATE_USERS,
    ACT_ANNOTATE,
    ACT_EXPORT,
    ACT_EXPORT_FULL,
    ACT_READ,
    Requirement,
    SubjectFacts,
    decide_global,
    decide_project,
    required_for,
)
from BO.DataLicense import AccessLevelEnum
from BO.ProjectPrivilege import ProjectPrivilegeBO


class Res(Enum):
    """The kind of resource a rule is checked on."""

    NONE = "none"  # no check at all
    GLOBAL = "global"  # the application (roles, being logged in)
    PROJECT = "project"  # one project, or a set of projects / objects
    JOB = "job"  # one job, decided by ownership
    COLLECTION = "collection"  # one collection, decided by its projects and associates


class Token(Enum):
    """What the route's FastAPI dependency does with a caller without a token."""

    REQUIRED = "required"  # refused before any check: 403 "Not authenticated"
    OPTIONAL = "optional"  # let through, the rights check answers


class Refusal(Enum):
    """How a refusal shows to a logged-in caller."""

    DENY = "403"
    HIDE = "404"  # the resource is reported as not found
    FILTER = "filtered"  # 200, the rows the caller may not see are left out


@dataclass(frozen=True)
class Rule:
    name: str
    action: Optional[int]  # ACT_* of BO.AccessControl; None: no action checked
    resource: Res
    token: Token
    refusal: Refusal
    description: str
    # The email token the route also accepts from a caller without account:
    # "registration" or "reset" (EMAIL_TOKEN_SUBJECTS_PLAN.md). The probe has no such
    # subject yet: for the probed subjects, the rule answers as without it.
    email_token: str = ""


# --------------------------------------------------------------------------- #
# Probe vocabulary
# --------------------------------------------------------------------------- #
ANONYMOUS, USER, USERS_ADMIN, APP_ADMIN = "ANONYMOUS", "USER", "USERS_ADMIN", "APP_ADMIN"
SUBJECTS = (ANONYMOUS, USER, USERS_ADMIN, APP_ADMIN)

NO_RELATION = "-"
NO_PRIV = "none"
VIEW, ANNOTATE, MANAGE = (
    ProjectPrivilegeBO.VIEW,
    ProjectPrivilegeBO.ANNOTATE,
    ProjectPrivilegeBO.MANAGE,
)
PRIV_RELATIONS = (NO_PRIV, VIEW, ANNOTATE, MANAGE)
# A set made of one project the subject manages and one where it has no privilege
MIXED = "mixed"
OWNER, OTHER = "owner", "other"
# On a collection: associate user of it (role A), no privilege on its projects
ASSOCIATE = "associate"
COLLECTION_RELATIONS = (NO_PRIV, ASSOCIATE, MANAGE)

NO_ACCESS = "-"
PRIVATE, PUBLIC, OPEN = "PRIVATE", "PUBLIC", "OPEN"
ACCESS_LEVELS = (PRIVATE, PUBLIC, OPEN)
# A set made of a PRIVATE project and an OPEN one. The relation is written
# "PRIVATE:<privilege>+OPEN:<privilege>".
MIXED_ACCESS = "PRIVATE+OPEN"

ALLOW, DENY, NO_TOKEN, NOT_FOUND, FILTERED = "allow", "403", "no_token", "404", "filtered"

Case = Tuple[str, str, str]  # (subject, relation, access)


# --------------------------------------------------------------------------- #
# The catalog
# --------------------------------------------------------------------------- #
_R, _T, _F = Res, Token, Refusal
# fmt: off
class Rules:
    """The catalog. A route declares its rule with ``access(Rules.PROJECT_READ)``:
    a symbol, so the IDE finds the definition and every usage."""

    PUBLIC = Rule("PUBLIC", None, _R.NONE, _T.OPTIONAL, _F.DENY,
        "Anyone, including anonymous callers.")
    LOGGED_IN = Rule("LOGGED_IN", None, _R.GLOBAL, _T.REQUIRED, _F.DENY,
        "Any active user.")
    LOGGED_IN_OPT = Rule("LOGGED_IN_OPT", None, _R.GLOBAL, _T.OPTIONAL, _F.DENY,
        "Any active user; the route accepts no token but the check refuses anonymous callers.")
    APP_ADMIN = Rule("APP_ADMIN", ACT_ADMINISTRATE_APP, _R.GLOBAL, _T.REQUIRED, _F.DENY,
        "Application administrators only.")
    USERS_ADMIN = Rule("USERS_ADMIN", ACT_ADMINISTRATE_USERS, _R.GLOBAL, _T.REQUIRED, _F.DENY,
        "Users administrators (and application administrators).")
    USERS_ADMIN_OPT = Rule("USERS_ADMIN_OPT", ACT_ADMINISTRATE_USERS, _R.GLOBAL, _T.OPTIONAL, _F.DENY,
        "Users administrators; the route accepts no token but the check refuses anonymous callers.")
    USERS_ADMIN_FILTER = Rule("USERS_ADMIN_FILTER", ACT_ADMINISTRATE_USERS, _R.GLOBAL, _T.REQUIRED, _F.FILTER,
        "Users administrators see everything, other users a filtered answer.")
    JOB_OWNER = Rule("JOB_OWNER", None, _R.JOB, _T.REQUIRED, _F.DENY,
        "The owner of the job (and application administrators).")
    PROJECT_READ = Rule("PROJECT_READ", ACT_READ, _R.PROJECT, _T.OPTIONAL, _F.DENY,
        "Read a project: members if PRIVATE, any user if PUBLIC, anyone if OPEN.")
    PROJECT_READ_LOGGED = Rule("PROJECT_READ_LOGGED", ACT_READ, _R.PROJECT, _T.REQUIRED, _F.DENY,
        "Read a project, logged-in callers only: members if PRIVATE, any user otherwise.")
    PROJECT_ANNOTATE = Rule("PROJECT_ANNOTATE", ACT_ANNOTATE, _R.PROJECT, _T.REQUIRED, _F.DENY,
        "Annotate or Manage privilege on the project.")
    PROJECT_ANNOTATE_OPT = Rule("PROJECT_ANNOTATE_OPT", ACT_ANNOTATE, _R.PROJECT, _T.OPTIONAL, _F.DENY,
        "Annotate or Manage privilege; the route accepts no token but the check refuses anonymous callers.")
    PROJECT_MANAGE = Rule("PROJECT_MANAGE", ACT_ADMINISTRATE, _R.PROJECT, _T.REQUIRED, _F.DENY,
        "Manage privilege on the project.")
    PROJECT_MANAGE_OPT = Rule("PROJECT_MANAGE_OPT", ACT_ADMINISTRATE, _R.PROJECT, _T.OPTIONAL, _F.DENY,
        "Manage privilege; the route accepts no token but the check refuses anonymous callers.")
    PROJECT_MANAGE_HIDE = Rule("PROJECT_MANAGE_HIDE", ACT_ADMINISTRATE, _R.PROJECT, _T.REQUIRED, _F.HIDE,
        "Manage privilege on the project; others get 404.")
    PROJECT_MANAGE_FILTER = Rule("PROJECT_MANAGE_FILTER", ACT_ADMINISTRATE, _R.PROJECT, _T.REQUIRED, _F.FILTER,
        "Only the projects the caller manages are returned.")
    COLLECTION_READ_HIDE = Rule("COLLECTION_READ_HIDE", ACT_READ, _R.COLLECTION, _T.REQUIRED, _F.HIDE,
        "Read a collection: Manage privilege on every project, or associate user of the collection; others get 404.")
    COLLECTION_READ_FILTER = Rule("COLLECTION_READ_FILTER", ACT_READ, _R.COLLECTION, _T.REQUIRED, _F.FILTER,
        "Only the collections the caller manages (every project) or is an associate user of are returned.")
    COLLECTION_MANAGE = Rule("COLLECTION_MANAGE", ACT_ADMINISTRATE, _R.COLLECTION, _T.REQUIRED, _F.DENY,
        "Manage privilege on every project of the collection.")
    COLLECTION_MANAGE_HIDE = Rule("COLLECTION_MANAGE_HIDE", ACT_ADMINISTRATE, _R.COLLECTION, _T.REQUIRED, _F.HIDE,
        "Manage privilege on every project of the collection; others get 404.")
    PROJECT_EXPORT = Rule("PROJECT_EXPORT", ACT_EXPORT, _R.PROJECT, _T.REQUIRED, _F.DENY,
        "Export without images: Annotate privilege, or any user if the project is OPEN.")
    PROJECT_EXPORT_FULL = Rule("PROJECT_EXPORT_FULL", ACT_EXPORT_FULL, _R.PROJECT, _T.REQUIRED, _F.DENY,
        "Export with images / backup: Manage privilege, or any user if the project is OPEN.")
    # Callers with an email token instead of an account (EMAIL_TOKEN_SUBJECTS_PLAN.md)
    LOGGED_IN_OR_REGISTRANT = Rule("LOGGED_IN_OR_REGISTRANT", None, _R.GLOBAL, _T.OPTIONAL, _F.DENY,
        "Any active user, or a caller with a valid registration token.", "registration")
    USERS_ADMIN_OR_REGISTRANT = Rule("USERS_ADMIN_OR_REGISTRANT", ACT_ADMINISTRATE_USERS, _R.GLOBAL, _T.OPTIONAL, _F.DENY,
        "Users administrators, or a caller with a valid registration token (own account).", "registration")
    PASSWORD_RESET = Rule("PASSWORD_RESET", None, _R.NONE, _T.OPTIONAL, _F.DENY,
        "Anyone asks for a reset (captcha), a caller with a valid reset token sets the password; "
        "logged-in callers get 422.", "reset")
# fmt: on


_CATALOG: Tuple[Rule, ...] = tuple(v for v in vars(Rules).values() if isinstance(v, Rule))
for _attr, _rule in vars(Rules).items():
    if isinstance(_rule, Rule):
        assert _attr == _rule.name, "Rules.%s is named %s" % (_attr, _rule.name)

RULES: Dict[str, Rule] = {r.name: r for r in _CATALOG}


def rule(name: str) -> Rule:
    """The rule named ``name``, for names read from data (OpenAPI ``x-access-rule``, TSV).
    Code uses ``Rules.NAME``. ``KeyError`` if there is none."""
    return RULES[name]


ACCESS_EXTRA_KEY = "x-access-rule"


def access(rules: Union[Rule, Dict[str, Rule]]) -> Dict[str, Any]:
    """The ``openapi_extra`` of a route declaring its rule: one rule, or a rule per
    variant (e.g. ``{"with images": Rules.PROJECT_EXPORT_FULL, ...}``). The OpenAPI
    ``x-access-rule`` gets the rule names."""
    if isinstance(rules, Rule):
        return {ACCESS_EXTRA_KEY: rules.name}
    for a_rule in rules.values():
        assert isinstance(a_rule, Rule), "access() takes Rules.X, not %r" % (a_rule,)
    return {ACCESS_EXTRA_KEY: {variant: a_rule.name for variant, a_rule in rules.items()}}


# --------------------------------------------------------------------------- #
# Expected answers
# --------------------------------------------------------------------------- #
def _facts(subject: str, privilege: str) -> SubjectFacts:
    anonymous = subject == ANONYMOUS
    return SubjectFacts(
        is_anonymous=anonymous,
        is_active=not anonymous,
        is_app_admin=subject == APP_ADMIN,
        is_users_admin=subject == USERS_ADMIN,
        project_privileges=frozenset([privilege] if privilege in PRIV_RELATIONS[1:] else []),
    )


def _level(access: str) -> str:
    """'PRIVATE' -> the value stored in the DB and used by the policy."""
    return AccessLevelEnum[access].value


def _mixed_access_parts(relation: str) -> List[Tuple[str, str]]:
    """'PRIVATE:Annotate+OPEN:none' -> [('PRIVATE', 'Annotate'), ('OPEN', 'none')]"""
    parts = []
    for part in relation.split("+"):
        access, _, privilege = part.partition(":")
        parts.append((access, privilege))
    return parts


def _allowed(rule_: Rule, subject: str, relation: str, access: str) -> bool:
    if rule_.resource == Res.NONE or subject == APP_ADMIN:
        return True
    if subject == ANONYMOUS and rule_.resource != Res.PROJECT:
        return False
    if rule_.resource == Res.PROJECT:
        assert rule_.action is not None
        if access == MIXED_ACCESS:
            return all(
                decide_project(_facts(subject, prv), _level(acc), rule_.action)
                for acc, prv in _mixed_access_parts(relation)
            )
        # every project of a mixed set must pass: decided as for the weakest one
        privilege = NO_PRIV if relation == MIXED else relation
        return decide_project(_facts(subject, privilege), _level(access), rule_.action)
    if rule_.resource == Res.JOB:
        return relation == OWNER
    if rule_.resource == Res.COLLECTION:
        if rule_.action == ACT_READ and relation == ASSOCIATE:
            return True
        return relation == MANAGE
    # Res.GLOBAL
    if rule_.action is None:
        return True
    return decide_global(_facts(subject, NO_PRIV), rule_.action)


def expected(rule_: Rule, subject: str, relation: str, access: str) -> str:
    """The answer the API must give to ``subject`` calling an entry point with ``rule_``.

    ``relation``: privilege on the project(s) (``none``, ``View``…, ``mixed``,
    ``PRIVATE:<p>+OPEN:<p>``), ``owner`` / ``other`` for a job, ``none`` /
    ``associate`` / ``Manage`` (on every project) for a collection, else ``-``.
    ``access``: the project access level, ``PRIVATE+OPEN``, or ``-``.
    """
    if subject == ANONYMOUS and rule_.token == Token.REQUIRED:
        return NO_TOKEN
    if _allowed(rule_, subject, relation, access):
        return ALLOW
    if subject == ANONYMOUS:
        return DENY
    return rule_.refusal.value


# --------------------------------------------------------------------------- #
# Cases to probe
# --------------------------------------------------------------------------- #
_PRIV_BY_RANK = {Requirement.PRIV_VIEW: VIEW, Requirement.PRIV_ANNOTATE: ANNOTATE, Requirement.PRIV_MANAGE: MANAGE}
_ONE_LESS = {VIEW: NO_PRIV, ANNOTATE: VIEW, MANAGE: ANNOTATE}


def _relations(rule_: Rule, subject: str, multi: bool) -> List[str]:
    if subject not in (USER, USERS_ADMIN):
        return [NO_RELATION]
    if rule_.resource == Res.PROJECT:
        if subject == USERS_ADMIN:
            # the role could only wrongly grant something where the user has no privilege
            return [NO_PRIV]
        return list(PRIV_RELATIONS) + ([MIXED] if multi else [])
    if rule_.resource == Res.JOB:
        return [OWNER, OTHER]
    if rule_.resource == Res.COLLECTION:
        if subject == USERS_ADMIN:
            return [NO_PRIV]
        return list(COLLECTION_RELATIONS)
    return [NO_RELATION]


def expand(rule_: Rule, multi: bool = False) -> List[Case]:
    """The (subject, relation, access) cases to probe for ``rule_``.

    ``multi``: the route works on a set of projects (or objects from several
    projects); adds the mixed sets.
    """
    accesses = list(ACCESS_LEVELS) if rule_.resource == Res.PROJECT else [NO_ACCESS]
    cases: List[Case] = [
        (subject, relation, access)
        for subject in SUBJECTS
        for relation in _relations(rule_, subject, multi)
        for access in accesses
    ]
    if rule_.resource == Res.PROJECT and multi:
        assert rule_.action is not None
        # USER on {PRIVATE project, OPEN project without privilege}. On the PRIVATE
        # one, exactly the privilege the action needs there, then one level less.
        needed = _PRIV_BY_RANK[required_for(_level(PRIVATE), rule_.action)]
        for privilege in (needed, _ONE_LESS[needed]):
            cases.append((USER, f"{PRIVATE}:{privilege}+{OPEN}:{NO_PRIV}", MIXED_ACCESS))
    return cases
