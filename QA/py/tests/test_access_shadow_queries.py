# -*- coding: utf-8 -*-
# Cost of the shadow mode (py/BO/AccessShadow.py): AccessControl must not load more than
# it needs on top of the RightsBO check it shadows.
from contextlib import contextmanager
from typing import List

import pytest

import BO.AccessControl as access_control
from API_operations.CRUD.Projects import ProjectsService
from BO.Rights import Action, RightsBO
from DB.User import Role, User, UserStatus
from DB.helpers.ORM import event, select
from tests.credentials import ADMIN_USER_ID, ORDINARY_USER_USER_ID
from tests.test_import import create_project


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


@pytest.fixture
def managed_projects(fastapi):
    # The ordinary user manages several projects
    return [
        create_project(ORDINARY_USER_USER_ID, "Shadow cost %d" % num)
        for num in range(3)
    ]


def test_role_check_does_not_read_privileges(managed_projects):
    with ProjectsService() as sce:
        with _statements(sce.session) as sent:
            with pytest.raises(AssertionError):
                RightsBO.user_has_role(
                    sce.session, ORDINARY_USER_USER_ID, Role.APP_ADMINISTRATOR
                )
        assert _on_privileges(sent) == []


def test_create_project_check_adds_no_privileges_query(managed_projects):
    # The legacy check loads the privileges itself (RightsBO.get_allowed_actions),
    # the shadow adds nothing: CREATE_PROJECT needs no privilege fact.
    with ProjectsService() as sce:
        with _statements(sce.session) as sent:
            RightsBO.user_wants_create_project(sce.session, ORDINARY_USER_USER_ID)
        on_privs = _on_privileges(sent)
        assert len(on_privs) == 1 and "limit" not in on_privs[0], on_privs


def test_manager_fact_is_a_one_row_query(managed_projects):
    with ProjectsService() as sce:
        acl = access_control.AccessControl(sce.session)
        with _statements(sce.session) as sent:
            decision = acl.probe(
                access_control.Subject(ORDINARY_USER_USER_ID),
                Action.CREATE_TAXON,
                access_control.Resource.global_(),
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
            acl = access_control.AccessControl(sce.session)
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
            RightsBO.user_wants_read_all(
                sce.session, ORDINARY_USER_USER_ID, managed_projects
            )
        on_projects = [stmt for stmt in sent if "from projects " in stmt + " "]
        assert on_projects, sent
        # Only (projid, access), by the legacy check then by the shadow
        assert all("projects.title" not in stmt for stmt in on_projects), on_projects


def test_admin_read_all_does_not_read_privileges(managed_projects):
    with ProjectsService() as sce:
        with _statements(sce.session) as sent:
            RightsBO.user_wants_read_all(sce.session, ADMIN_USER_ID, managed_projects)
        assert _on_privileges(sent) == []
