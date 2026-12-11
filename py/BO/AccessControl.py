# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2026  Picheral, Colin, Irisson (UPMC-CNRS)
#
"""
Centralized access-control routine: every access decision of the services.

Every authorization question in the application is "can this **subject** do this
**action** on this **resource**?". Historically the answer was computed by a dozen
ad-hoc ``RightsBO.*`` static methods, each hard-coding its own view of what a
project *access level* (``PRIVATE`` / ``PUBLIC`` / ``OPEN``) grants -- and they
disagreed (interactive read treats ``PUBLIC`` == ``OPEN``; export and anonymous
read accept ``OPEN`` only).

This module replaced them:

* one entry point -- :meth:`AccessControl.enforce` (raising) /
  :meth:`AccessControl.probe` (non-raising);
* one declarative table -- :data:`ACCESS_MATRIX` -- that is *the* place where the
  ``PRIVATE`` / ``PUBLIC`` / ``OPEN`` distinction is decided, applied uniformly to
  interactive reads, exports and anonymous access alike;
* a DB-free decision core (:func:`decide_project` / :func:`decide_global`) so the
  policy is unit-testable as a truth table, with only entity loading touching the
  session.

Services call it through ``Service.acl`` / ``Service.rw_acl`` once the resource is
known; the per-route HTTP contract is declared in ``BO.AccessRules``. :class:`Action`
is defined here, ``BO.Rights`` re-exports it; ``RightsBO`` keeps only role and
privilege data, nothing here calls it.

Canonical access-level semantics (from DB migration ``78b24e7ba52b``):

===========  ==========================================================
PRIVATE      hidden; only project members (View/Annotate/Manage) or an
             app administrator can see it.
PUBLIC       listed and discoverable; readable by any authenticated
             user, but not by anonymous callers and not exportable by
             non-members (no open-data licence).
OPEN         listed; readable by anyone including anonymous callers, and
             exportable (open-data licence).
===========  ==========================================================
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import IntEnum
from typing import Dict, FrozenSet, Iterable, List, Optional, Sequence, Set, Tuple, Union

from BO.DataLicense import AccessLevelEnum
from BO.ProjectPrivilege import ProjectPrivilegeBO
from DB.Collection import (
    COLLECTION_ROLE_ASSOCIATED_PERSON,
    Collection,
    CollectionProject,
    CollectionUserRole,
)
from DB.Project import Project, ProjectIDT
from DB.User import Role, User, UserStatus
from DB.ProjectPrivilege import ProjectPrivilege
from DB.helpers.ORM import Session, any_, inspect, select

# Refusal reasons, also the HTTP error details (403 / 404) the tests assert on.
NOT_AUTHORIZED = "Not authorized"
NOT_FOUND = "Not found"


# --------------------------------------------------------------------------- #
# Actions
# --------------------------------------------------------------------------- #
class Action(IntEnum):
    # Global actions
    CREATE_PROJECT = 1
    ADMINISTRATE_APP = 2
    ADMINISTRATE_USERS = 3
    CREATE_TAXON = 4
    # Actions on project, by increasing value
    READ = 10
    ANNOTATE = 11  # Write of only certain fields
    ADMINISTRATE = 12  # Read/write/delete
    # Export data _out_ of EcoTaxa: without images, then with images / backup
    EXPORT = 13
    EXPORT_FULL = 14


# Short names. A caller may pass either an Action member or its int value.
ACT_CREATE_PROJECT = Action.CREATE_PROJECT
ACT_ADMINISTRATE_APP = Action.ADMINISTRATE_APP
ACT_ADMINISTRATE_USERS = Action.ADMINISTRATE_USERS
ACT_CREATE_TAXON = Action.CREATE_TAXON
ACT_READ = Action.READ
ACT_ANNOTATE = Action.ANNOTATE
ACT_ADMINISTRATE = Action.ADMINISTRATE
# Export data _out_ of EcoTaxa. Distinct from READ: an OPEN project (open-data
# licence) is exportable by any active user; PRIVATE and PUBLIC ones only by
# members with Annotate (EXPORT) or Manage (EXPORT_FULL, i.e. with images /
# backup). These are today's rules, as measured by the API probe.
ACT_EXPORT = Action.EXPORT
ACT_EXPORT_FULL = Action.EXPORT_FULL

ActionT = Union[int, "IntEnum"]


def _code(action: ActionT) -> int:
    return int(action)


# --------------------------------------------------------------------------- #
# What a matrix cell demands
# --------------------------------------------------------------------------- #
class Requirement(IntEnum):
    """The minimum the subject must satisfy for a given (access level, action)."""

    ANYONE = 0  # including unauthenticated callers
    ANY_ACTIVE_USER = 1  # any logged-in, active account
    PRIV_VIEW = 2  # a View / Annotate / Manage privilege on the project
    PRIV_ANNOTATE = 3  # an Annotate / Manage privilege on the project
    PRIV_MANAGE = 4  # a Manage privilege on the project


_PRIV_RANK: Dict[str, int] = {
    ProjectPrivilegeBO.VIEW: 1,
    ProjectPrivilegeBO.ANNOTATE: 2,
    ProjectPrivilegeBO.MANAGE: 3,
}
_REQUIRED_PRIV_RANK: Dict[Requirement, int] = {
    Requirement.PRIV_VIEW: 1,
    Requirement.PRIV_ANNOTATE: 2,
    Requirement.PRIV_MANAGE: 3,
}


# --------------------------------------------------------------------------- #
# THE access-level matrix -- the single place PUBLIC vs OPEN is decided
# --------------------------------------------------------------------------- #
# Keyed by (project access level value, action code). ANNOTATE / ADMINISTRATE do
# not depend on the access level (a privilege is always required), so they use a
# wildcard access level of ``None``.
_A = AccessLevelEnum
ACCESS_MATRIX: Dict[Tuple[Optional[str], int], Requirement] = {
    # -- interactive read --------------------------------------------------
    (_A.PRIVATE.value, ACT_READ): Requirement.PRIV_VIEW,
    (_A.PUBLIC.value, ACT_READ): Requirement.ANY_ACTIVE_USER,
    (_A.OPEN.value, ACT_READ): Requirement.ANYONE,
    # -- export data out of EcoTaxa, without images ----------------------
    (_A.PRIVATE.value, ACT_EXPORT): Requirement.PRIV_ANNOTATE,
    (_A.PUBLIC.value, ACT_EXPORT): Requirement.PRIV_ANNOTATE,
    (_A.OPEN.value, ACT_EXPORT): Requirement.ANY_ACTIVE_USER,
    # -- export with images, backup -------------------------------------
    (_A.PRIVATE.value, ACT_EXPORT_FULL): Requirement.PRIV_MANAGE,
    (_A.PUBLIC.value, ACT_EXPORT_FULL): Requirement.PRIV_MANAGE,
    (_A.OPEN.value, ACT_EXPORT_FULL): Requirement.ANY_ACTIVE_USER,
    # -- write paths: access level irrelevant, privilege always required -
    (None, ACT_ANNOTATE): Requirement.PRIV_ANNOTATE,
    (None, ACT_ADMINISTRATE): Requirement.PRIV_MANAGE,
}


# --------------------------------------------------------------------------- #
# Global (non-project) actions -- what a logged-in, active subject needs.
# Application administrators may do everything.
# --------------------------------------------------------------------------- #
class GlobalRequirement(IntEnum):
    ANY_ACTIVE_USER = 1
    USERS_ADMIN = 2  # the users administrator role
    MANAGES_A_PROJECT = 3  # a Manage privilege on at least one project
    APP_ADMIN = 4  # the application administrator role


GLOBAL_MATRIX: Dict[int, GlobalRequirement] = {
    ACT_CREATE_PROJECT: GlobalRequirement.ANY_ACTIVE_USER,
    ACT_ADMINISTRATE_USERS: GlobalRequirement.USERS_ADMIN,
    ACT_CREATE_TAXON: GlobalRequirement.MANAGES_A_PROJECT,
    ACT_ADMINISTRATE_APP: GlobalRequirement.APP_ADMIN,
}


def levels_for_anyone(action: ActionT) -> List[str]:
    """
    The access levels at which anyone, anonymous callers included, may do ``action``:
    what a listing for an anonymous caller may show (OPEN only for READ).
    """
    return [
        level.value
        for level in AccessLevelEnum
        if required_for(level.value, action) == Requirement.ANYONE
    ]


def required_for(access: str, action: ActionT) -> Requirement:
    """The :class:`Requirement` for doing ``action`` on a project at ``access``."""
    code = _code(action)
    if (None, code) in ACCESS_MATRIX:
        return ACCESS_MATRIX[(None, code)]
    try:
        return ACCESS_MATRIX[(access, code)]
    except KeyError:
        raise NotImplementedError(
            "No access policy for action=%r at access level %r" % (action, access)
        )


def privilege_satisfies(req: Requirement, privileges: Iterable[str]) -> bool:
    """True if any held project ``privileges`` meets the required ``PRIV_*`` level."""
    need = _REQUIRED_PRIV_RANK[req]
    return any(_PRIV_RANK.get(p, 0) >= need for p in privileges)


# --------------------------------------------------------------------------- #
# DB-free decision core -- unit-testable as a truth table
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class SubjectFacts:
    """Everything the decision core needs about the *who* -- no ORM, no session."""

    is_anonymous: bool
    is_active: bool
    is_app_admin: bool
    is_users_admin: bool
    # privileges held on THE project under consideration (empty for other kinds)
    project_privileges: FrozenSet[str] = field(default_factory=frozenset)
    # a Manage privilege on at least one project (global scope: CREATE_TAXON)
    manages_a_project: bool = False


def decide_project(facts: SubjectFacts, access: str, action: ActionT) -> bool:
    """Pure policy decision for a single project. No I/O."""
    if not facts.is_anonymous and not facts.is_active:
        # A token without an active account: refused, even where anyone may go
        return False
    if facts.is_app_admin:
        return True
    req = required_for(access, action)
    if req == Requirement.ANYONE:
        return True
    if facts.is_anonymous or not facts.is_active:
        return False
    if req == Requirement.ANY_ACTIVE_USER:
        return True
    return privilege_satisfies(req, facts.project_privileges)


def decide_global(facts: SubjectFacts, action: ActionT) -> bool:
    """Pure policy decision for a global (non-project) action. No I/O."""
    if facts.is_anonymous or not facts.is_active:
        return False
    if facts.is_app_admin:
        return True
    req = GLOBAL_MATRIX[_code(action)]
    if req == GlobalRequirement.ANY_ACTIVE_USER:
        return True
    if req == GlobalRequirement.USERS_ADMIN:
        return facts.is_users_admin
    if req == GlobalRequirement.MANAGES_A_PROJECT:
        return facts.manages_a_project
    return False  # APP_ADMIN, handled above


# --------------------------------------------------------------------------- #
# Subject / Resource / Decision
# --------------------------------------------------------------------------- #
class Subject:
    """The *who*. ``user_id is None`` means an unauthenticated caller."""

    __slots__ = ("user_id", "_user", "_loaded")

    def __init__(self, user_id: Optional[int]):
        self.user_id: Optional[int] = user_id
        self._user: Optional[User] = None
        self._loaded = False

    def user(self, session: Session) -> Optional[User]:
        """Lazily load the active :class:`User`; ``None`` if anonymous/inactive/absent."""
        if not self._loaded:
            self._loaded = True
            if self.user_id is not None:
                usr = session.get(User, self.user_id)
                if usr is not None and usr.status == UserStatus.active.value:
                    self._user = usr
        return self._user

    def facts(
        self,
        session: Session,
        project_privileges: Iterable[str] = (),
        manages_a_project: bool = False,
    ) -> SubjectFacts:
        usr = self.user(session)
        return SubjectFacts(
            is_anonymous=self.user_id is None,
            is_active=usr is not None,
            is_app_admin=usr is not None and usr.has_role(Role.APP_ADMINISTRATOR),
            is_users_admin=usr is not None and usr.has_role(Role.USERS_ADMINISTRATOR),
            project_privileges=frozenset(project_privileges),
            manages_a_project=manages_a_project,
        )


class ResourceKind(IntEnum):
    PROJECT = 1
    PROJECTS = 2
    OBJECT_SET = 3
    GLOBAL = 4
    USER_RECORD = 5
    JOB = 6
    COLLECTION = 7


@dataclass(frozen=True)
class Resource:
    """The *what*. Build with the classmethods, never the constructor directly."""

    kind: ResourceKind
    project_ids: Sequence[ProjectIDT] = ()
    object_ids: Sequence[int] = ()
    target_user_id: Optional[int] = None
    owner_id: Optional[int] = None
    collection_id: Optional[int] = None

    @classmethod
    def project(cls, prj_id: ProjectIDT) -> "Resource":
        return cls(ResourceKind.PROJECT, project_ids=(prj_id,))

    @classmethod
    def projects(cls, prj_ids: Iterable[ProjectIDT]) -> "Resource":
        return cls(ResourceKind.PROJECTS, project_ids=list(dict.fromkeys(prj_ids)))

    @classmethod
    def object_set(cls, object_ids: Iterable[int]) -> "Resource":
        return cls(ResourceKind.OBJECT_SET, object_ids=list(object_ids))

    @classmethod
    def global_(cls) -> "Resource":
        return cls(ResourceKind.GLOBAL)

    @classmethod
    def user_record(cls, target_user_id: int) -> "Resource":
        return cls(ResourceKind.USER_RECORD, target_user_id=target_user_id)

    @classmethod
    def job(cls, owner_id: Optional[int]) -> "Resource":
        return cls(ResourceKind.JOB, owner_id=owner_id)

    @classmethod
    def collection(cls, coll_id: int) -> "Resource":
        return cls(ResourceKind.COLLECTION, collection_id=coll_id)


@dataclass
class Decision:
    """Result of an authorization check. Truthy means *allowed*.

    Carries the entities loaded while deciding so callers do not reload them
    (what the old ``RightsBO.user_wants`` returned).
    """

    allowed: bool
    user: Optional[User] = None
    project: Optional[Project] = None
    highest_priv: str = ""  # "" / "View" / "Annotate" / "Manage"
    reason: str = ""

    def __bool__(self) -> bool:
        return self.allowed


class AccessDenied(Exception):
    """Subject may not perform the action. Maps to HTTP 403."""

    http_status = 403
    detail = "You can't do this."


class ResourceNotFound(Exception):
    """The target resource does not exist. Maps to HTTP 404."""

    http_status = 404
    detail = "Not found."


# --------------------------------------------------------------------------- #
# The routine
# --------------------------------------------------------------------------- #
class AccessControl:
    """Session-bound authorization routine. One per unit of work / service."""

    def __init__(self, session: Session):
        self.session = session

    # -- public API --------------------------------------------------------
    def enforce(
        self,
        subject: Subject,
        action: ActionT,
        resource: Resource,
        *,
        update_mru: bool = True,
    ) -> Decision:
        """Return a :class:`Decision` if allowed, else raise.

        ``AccessDenied`` (403) / ``ResourceNotFound`` (404) are raised on failure.
        ``update_mru`` mirrors the old ``update_preference`` flag: for a project, or
        a set of projects, accessed by a real user, each project is pushed onto the
        user's "recent projects" list and the session committed (see
        :meth:`mark_recent`), so use a read-write session or ``update_mru=False``.
        Nothing is pushed when the access is refused.
        """
        decision = self._decide(subject, action, resource)
        if not decision.allowed:
            if decision.reason == NOT_FOUND:
                raise ResourceNotFound()
            raise AccessDenied()
        if (
            update_mru
            and resource.kind in (ResourceKind.PROJECT, ResourceKind.PROJECTS)
            and decision.user is not None
        ):
            for prj_id in resource.project_ids:
                self.mark_recent(decision.user, prj_id)
        return decision

    def probe(self, subject: Subject, action: ActionT, resource: Resource) -> Decision:
        """Like :meth:`enforce` but never raises -- for result filtering / ``can_do``."""
        return self._decide(subject, action, resource)

    def require_user(self, subject: Subject) -> Decision:
        """Any active user. For routes accepting no token whose check still refuses
        anonymous callers (the ``*_OPT`` rules). Raises :class:`AccessDenied`."""
        usr = subject.user(self.session)
        if usr is None:
            raise AccessDenied()
        return Decision(True, user=usr)

    def mark_recent(self, user: User, prj_id: ProjectIDT) -> None:
        """Push ``prj_id`` onto the user's MRU project list; commit if it changed."""
        from BO.Preferences import Preferences  # local: avoid import cycle

        if Preferences(user).add_recent_project(prj_id):
            self.session.commit()

    # -- dispatch --------------------------------------------------------
    def _decide(
        self, subject: Subject, action: ActionT, resource: Resource
    ) -> Decision:
        if resource.kind in (
            ResourceKind.PROJECT,
            ResourceKind.PROJECTS,
            ResourceKind.OBJECT_SET,
        ):
            return self._decide_projects(subject, action, resource)
        if resource.kind == ResourceKind.GLOBAL:
            return self._decide_global(subject, action)
        if resource.kind == ResourceKind.USER_RECORD:
            return self._decide_user_record(subject, resource)
        if resource.kind == ResourceKind.JOB:
            return self._decide_job(subject, resource)
        if resource.kind == ResourceKind.COLLECTION:
            return self._decide_collection(subject, action, resource)
        raise NotImplementedError(resource.kind)

    # -- project / projects / object set ---------------------------------
    def _project_ids(self, resource: Resource) -> List[ProjectIDT]:
        if resource.kind == ResourceKind.OBJECT_SET:
            from BO.ObjectSet import EnumeratedObjectSet  # local: heavy import

            obj_set = EnumeratedObjectSet(self.session, list(resource.object_ids))
            return list(obj_set.get_projects_ids())
        return list(resource.project_ids)

    def _decide_projects(
        self, subject: Subject, action: ActionT, resource: Resource
    ) -> Decision:
        prj_ids = self._project_ids(resource)
        assert prj_ids, "Empty project set"
        usr = subject.user(self.session)
        if subject.user_id is not None and usr is None:
            # Subject first: a token whose account is missing or not active is refused
            # before any project is looked up, existing or not
            return Decision(False, reason=NOT_AUTHORIZED)
        # A constant number of queries whatever the size of the set (e.g. the global map).
        # A single project comes from the session's identity map when already loaded.
        # Several projects: only their access level is read, not full rows, and
        # Decision.project stays None.
        project: Optional[Project] = None
        accesses: Dict[ProjectIDT, str]
        if len(prj_ids) == 1:
            project = self.session.get(Project, prj_ids[0])
            accesses = {} if project is None else {project.projid: project.access}
        else:
            accesses = {
                projid: access
                for projid, access in self.session.execute(
                    select(Project.projid, Project.access).where(
                        Project.projid == any_(prj_ids)
                    )
                )
            }
        # An application administrator may do everything: no need for the privileges
        privs_by_prj: Dict[ProjectIDT, Set[str]] = {}
        if usr is not None and not subject.facts(self.session).is_app_admin:
            for a_priv in usr.privs_on_projects:
                privs_by_prj.setdefault(a_priv.projid, set()).add(a_priv.privilege)
        last: Decision = Decision(False, reason=NOT_FOUND)
        for prj_id in prj_ids:
            access = accesses.get(prj_id)
            if access is None:
                # Only an active user learns that a project does not exist; an
                # anonymous caller gets the same refusal as for an existing one
                reason = NOT_FOUND if usr is not None else NOT_AUTHORIZED
                return Decision(False, user=usr, project=None, reason=reason)
            privs = privs_by_prj.get(prj_id, set())
            facts = subject.facts(self.session, project_privileges=privs)
            allowed = decide_project(facts, access, action)
            last = Decision(
                allowed=allowed,
                user=usr,
                project=project,
                highest_priv=_highest_priv(facts, privs),
                reason="" if allowed else NOT_AUTHORIZED,
            )
            if not allowed:
                return last
        return last

    # -- global scope --------------------------------------------------
    def _decide_global(self, subject: Subject, action: ActionT) -> Decision:
        usr = subject.user(self.session)
        if usr is None:
            return Decision(False, reason=NOT_AUTHORIZED)
        facts = subject.facts(self.session)
        if not facts.is_app_admin:
            # Only the facts that the action's requirement needs are looked up
            req = GLOBAL_MATRIX.get(_code(action))
            if req == GlobalRequirement.MANAGES_A_PROJECT:
                facts = replace(facts, manages_a_project=self._manages_a_project(usr))
        allowed = decide_global(facts, action)
        return Decision(allowed=allowed, user=usr, reason="" if allowed else NOT_AUTHORIZED)

    def _manages_a_project(self, usr: User) -> bool:
        """A Manage privilege on at least one project. From the privileges when already
        loaded, otherwise with a one-row query instead of loading all of them."""
        if "privs_on_projects" not in inspect(usr).unloaded:
            return any(
                a_priv.privilege == ProjectPrivilegeBO.MANAGE
                for a_priv in usr.privs_on_projects
            )
        qry = (
            select(ProjectPrivilege.projid)
            .where(
                ProjectPrivilege.member == usr.id,
                ProjectPrivilege.privilege == ProjectPrivilegeBO.MANAGE,
            )
            .limit(1)
        )
        return self.session.scalars(qry).first() is not None

    # -- own user record / users-admin -------------------------------
    def _decide_user_record(self, subject: Subject, resource: Resource) -> Decision:
        usr = subject.user(self.session)
        if usr is None:
            return Decision(False, reason=NOT_AUTHORIZED)
        allowed = (
            resource.target_user_id == subject.user_id
            or usr.has_role(Role.USERS_ADMINISTRATOR)
            or usr.has_role(Role.APP_ADMINISTRATOR)
        )
        return Decision(allowed, user=usr, reason="" if allowed else NOT_AUTHORIZED)

    # -- own job / app-admin -----------------------------------------
    def _decide_job(self, subject: Subject, resource: Resource) -> Decision:
        usr = subject.user(self.session)
        if usr is None:
            return Decision(False, reason=NOT_AUTHORIZED)
        allowed = resource.owner_id == subject.user_id or usr.has_role(
            Role.APP_ADMINISTRATOR
        )
        return Decision(allowed, user=usr, reason="" if allowed else NOT_AUTHORIZED)

    # -- collection: its projects, or being one of its associate users -------
    def _decide_collection(
        self, subject: Subject, action: ActionT, resource: Resource
    ) -> Decision:
        """
        ADMINISTRATE: Manage on every project of the collection (or app admin).
        READ: the same, or being an associate user (role A) of the collection.
        An empty collection is administrable by nobody, readable by its associates.
        Projects of a collection are not pushed to the recent projects.
        """
        usr = subject.user(self.session)
        if usr is None:
            # Subject first, as for projects
            return Decision(False, reason=NOT_AUTHORIZED)
        code = _code(action)
        if code not in (ACT_READ, ACT_ADMINISTRATE):
            return Decision(False, user=usr, reason=NOT_AUTHORIZED)
        coll_id = resource.collection_id
        qry = (
            select(Collection.id, CollectionProject.project_id)
            .outerjoin(CollectionProject, CollectionProject.collection_id == Collection.id)
            .where(Collection.id == coll_id)
        )
        rows = self.session.execute(qry).all()
        if not rows:
            return Decision(False, user=usr, reason=NOT_FOUND)
        prj_ids = [prj_id for _, prj_id in rows if prj_id is not None]
        if code == ACT_READ and self._is_collection_associate(usr, coll_id):
            return Decision(True, user=usr)
        if not prj_ids:
            return Decision(False, user=usr, reason=NOT_AUTHORIZED)
        on_projects = self._decide_projects(
            subject, ACT_ADMINISTRATE, Resource.projects(prj_ids)
        )
        allowed = on_projects.allowed
        return Decision(allowed, user=usr, reason="" if allowed else NOT_AUTHORIZED)

    def _is_collection_associate(self, usr: User, coll_id: Optional[int]) -> bool:
        qry = (
            select(CollectionUserRole.user_id)
            .where(
                CollectionUserRole.collection_id == coll_id,
                CollectionUserRole.user_id == usr.id,
                CollectionUserRole.role == COLLECTION_ROLE_ASSOCIATED_PERSON,
            )
            .limit(1)
        )
        return self.session.scalars(qry).first() is not None


def _highest_priv(facts: SubjectFacts, privileges: Set[str]) -> str:
    if facts.is_app_admin:
        return ProjectPrivilegeBO.MANAGE
    best, best_rank = "", 0
    for p in privileges:
        r = _PRIV_RANK.get(p, 0)
        if r > best_rank:
            best_rank, best = r, p
    return best
