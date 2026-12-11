# -*- coding: utf-8 -*-
# AccessControl (py/BO/AccessControl.py) on the database: what it reads to decide, and
# the subject checked before the resource. Taken over from the shadow-mode tests, which
# compared it with the RightsBO checks it replaced.
import uuid
from contextlib import contextmanager
from typing import List

import pytest

from API_operations.CRUD.Projects import ProjectsService
from BO.AccessControl import (
    NOT_AUTHORIZED,
    NOT_FOUND,
    AccessControl,
    Action,
    Resource,
    Subject,
)
from BO.Rights import RightsBO
from DB.ProjectPrivilege import ProjectPrivilege
from DB.User import User, UserStatus
from DB.helpers.ORM import event, select
from tests.credentials import (
    ADMIN_USER_ID,
    ORDINARY_USER_USER_ID,
    USERS_ADMIN_USER_ID,
)
from tests.test_import import create_project

GLOBAL_ACTIONS = [
    Action.CREATE_PROJECT,
    Action.ADMINISTRATE_APP,
    Action.ADMINISTRATE_USERS,
    Action.CREATE_TAXON,
]
MISSING_PRJ = 999999


@contextmanager
def _statements(session):
    """The SQL statements sent through the session's engine while in the block."""
    sent: List[str] = []

    def _on_execute(conn, cursor, statement, *_args):
        sent.append(" ".join(statement.split()).lower())

    engine = session.get_bind()
    event.listen(engine, "before_cursor_execute", _on_execute)
    try:
        yield sent
    finally:
        event.remove(engine, "before_cursor_execute", _on_execute)


def _on_privileges(sent: List[str]) -> List[str]:
    return [stmt for stmt in sent if "from projectspriv" in stmt]


def _probe(session, user_id, action, resource):
    return AccessControl(session).probe(Subject(user_id), action, resource)


@pytest.fixture
def managed_projects(fastapi):
    # The ordinary user manages several projects
    return [
        create_project(ORDINARY_USER_USER_ID, "Acl cost %d" % num) for num in range(3)
    ]


# -- what is read -----------------------------------------------------------------------
def test_role_check_does_not_read_privileges(managed_projects):
    with ProjectsService() as sce:
        with _statements(sce.session) as sent:
            decision = _probe(
                sce.session,
                ORDINARY_USER_USER_ID,
                Action.ADMINISTRATE_APP,
                Resource.global_(),
            )
        assert not decision.allowed
        assert _on_privileges(sent) == []


def test_create_project_check_does_not_read_privileges(managed_projects):
    # CREATE_PROJECT needs no privilege fact
    with ProjectsService() as sce:
        with _statements(sce.session) as sent:
            decision = _probe(
                sce.session,
                ORDINARY_USER_USER_ID,
                Action.CREATE_PROJECT,
                Resource.global_(),
            )
        assert decision.allowed
        assert _on_privileges(sent) == []


def test_manager_fact_is_a_one_row_query(managed_projects):
    with ProjectsService() as sce:
        with _statements(sce.session) as sent:
            decision = _probe(
                sce.session,
                ORDINARY_USER_USER_ID,
                Action.CREATE_TAXON,
                Resource.global_(),
            )
        assert decision.allowed
        on_privs = _on_privileges(sent)
        assert len(on_privs) == 1 and "limit" in on_privs[0], on_privs


def test_manager_fact_same_loaded_or_queried(managed_projects):
    # Every active user: the one-row query and the loaded privileges agree
    with ProjectsService() as sce:
        user_ids = sce.session.scalars(
            select(User.id).where(User.status == UserStatus.active.value)
        ).all()
    for user_id in user_ids:
        with ProjectsService() as sce:
            acl = AccessControl(sce.session)
            usr = sce.session.get(User, user_id)
            queried = acl._manages_a_project(usr)  # privileges not loaded yet
            assert len(usr.privs_on_projects) >= 0  # now loaded
            loaded = acl._manages_a_project(usr)
            assert queried == loaded, user_id
            if user_id == ORDINARY_USER_USER_ID:
                assert queried


def test_read_all_does_not_load_full_projects(managed_projects):
    with ProjectsService() as sce:
        with _statements(sce.session) as sent:
            decision = _probe(
                sce.session,
                ORDINARY_USER_USER_ID,
                Action.READ,
                Resource.projects(managed_projects),
            )
        assert decision.allowed
        on_projects = [stmt for stmt in sent if "from projects " in stmt + " "]
        assert on_projects, sent
        # Only (projid, access)
        assert all("projects.title" not in stmt for stmt in on_projects), on_projects


def test_admin_read_all_does_not_read_privileges(managed_projects):
    with ProjectsService() as sce:
        with _statements(sce.session) as sent:
            decision = _probe(
                sce.session,
                ADMIN_USER_ID,
                Action.READ,
                Resource.projects(managed_projects),
            )
        assert decision.allowed
        assert _on_privileges(sent) == []


# -- global actions: the same answers as the role data ------------------------------------
def test_global_actions_agree_with_rights_for_every_user(fastapi):
    # AccessControl decides global actions with its own table (GLOBAL_MATRIX), not with
    # RightsBO.get_allowed_actions (still used to show and set a user's roles): both
    # must give the same answers, for every active user of the test DB.
    create_project(ORDINARY_USER_USER_ID, "Acl global, managed")
    with ProjectsService() as sce:
        users = sce.session.scalars(
            select(User).where(User.status == UserStatus.active.value)
        ).all()
        assert {ADMIN_USER_ID, ORDINARY_USER_USER_ID, USERS_ADMIN_USER_ID} <= {
            u.id for u in users
        }
        acl = AccessControl(sce.session)
        for a_user in users:
            old = set(RightsBO.get_allowed_actions(a_user))
            for action in GLOBAL_ACTIONS:
                new = acl.probe(Subject(a_user.id), action, Resource.global_())
                assert new.allowed == (action in old), (a_user.id, action.name)


# -- subject first ------------------------------------------------------------------------
# A non-active subject (inactive / blocked / pending account, or an id with no account)
# still holding a valid token is refused first, whatever the project.
NON_ACTIVE = [
    UserStatus.inactive.value,
    UserStatus.blocked.value,
    UserStatus.pending.value,
    None,  # no such user
]


@pytest.fixture
def non_active_user(request):
    """Id of a user in the given status, or of no user at all for None."""
    status_ = request.param
    if status_ is None:
        return 987654
    from tests.test_users_with_validation import create_db_user

    tag = uuid.uuid4().hex[:6]
    return create_db_user(
        email="acl_status_%s@test.org" % tag,
        name="Acl status %s %s" % (status_, tag),
        status=status_,
    )


def _grant(user_id, prj_id, privilege):
    with ProjectsService() as sce:
        priv = ProjectPrivilege()
        priv.projid, priv.member, priv.privilege = prj_id, user_id, privilege
        sce.session.add(priv)
        sce.session.commit()


@pytest.mark.parametrize("non_active_user", NON_ACTIVE, indirect=True)
def test_non_active_user_refused_on_open_project(fastapi, non_active_user):
    # Refused even where anyone may read
    prj_id = create_project(ADMIN_USER_ID, "Acl non active OPEN", access="2")
    with ProjectsService() as sce:
        for resource in (Resource.project(prj_id), Resource.projects([prj_id])):
            decision = _probe(sce.session, non_active_user, Action.READ, resource)
            assert (decision.allowed, decision.reason) == (False, NOT_AUTHORIZED)


@pytest.mark.parametrize("non_active_user", NON_ACTIVE, indirect=True)
def test_non_active_user_refused_before_missing_project(fastapi, non_active_user):
    # "Not authorized", not "Not found"
    with ProjectsService() as sce:
        for action, resource in (
            (Action.ANNOTATE, Resource.project(MISSING_PRJ)),
            (Action.EXPORT_FULL, Resource.project(MISSING_PRJ)),
            (Action.READ, Resource.projects([MISSING_PRJ])),
        ):
            decision = _probe(sce.session, non_active_user, action, resource)
            assert (decision.allowed, decision.reason) == (False, NOT_AUTHORIZED)


def test_active_user_learns_a_project_is_missing(fastapi):
    with ProjectsService() as sce:
        decision = _probe(
            sce.session, ORDINARY_USER_USER_ID, Action.READ, Resource.project(MISSING_PRJ)
        )
        assert (decision.allowed, decision.reason) == (False, NOT_FOUND)


@pytest.mark.parametrize("non_active_user", NON_ACTIVE[:3], indirect=True)
def test_non_active_user_privileges_are_ignored(fastapi, non_active_user):
    # A Manage privilege on a PRIVATE project gives nothing to a non-active account
    prj_id = create_project(ADMIN_USER_ID, "Acl non active PRIVATE", access="0")
    _grant(non_active_user, prj_id, "Manage")
    with ProjectsService() as sce:
        for action in (
            Action.READ,
            Action.ANNOTATE,
            Action.ADMINISTRATE,
            Action.EXPORT,
            Action.EXPORT_FULL,
        ):
            decision = _probe(
                sce.session, non_active_user, action, Resource.project(prj_id)
            )
            assert not decision.allowed, action.name
        for action in (Action.CREATE_PROJECT, Action.CREATE_TAXON):
            decision = _probe(sce.session, non_active_user, action, Resource.global_())
            assert not decision.allowed, action.name
