# -*- coding: utf-8 -*-
# Shadow mode of the access control (py/BO/AccessShadow.py): the RightsBO checks still
# decide, AccessControl is asked the same question and disagreements are logged.
import logging

import pytest
from starlette import status

import BO.AccessControl as access_control
import BO.AccessShadow as access_shadow
from API_operations.CRUD.Projects import ProjectsService
from BO.Rights import Action, RightsBO
from DB.User import User, UserStatus
from DB.helpers.ORM import select
from helpers.AppConfig import Config
from tests.credentials import (
    ADMIN_AUTH,
    ADMIN_USER_ID,
    ORDINARY_USER_USER_ID,
    USERS_ADMIN_USER_ID,
)
from tests.test_import import create_project

PROJECT_URL = "/projects/{project_id}"


def _shadow_lines(caplog, kind="diff"):
    return [
        rec.getMessage()
        for rec in caplog.records
        if rec.name == "access_shadow" and ("ACCESS SHADOW " + kind) in rec.getMessage()
    ]


@pytest.fixture
def shadow_log(caplog, monkeypatch):
    # get_logger() sets propagate=False, so caplog (on the root logger) would see nothing
    monkeypatch.setattr(access_shadow.logger, "propagate", True)
    caplog.set_level(logging.WARNING, logger="access_shadow")
    return caplog


def test_agreeing_checks_log_nothing(fastapi, shadow_log):
    prj_id = create_project(ADMIN_USER_ID, "Shadow agree")
    with ProjectsService() as sce:
        RightsBO.user_wants(sce.session, ADMIN_USER_ID, Action.ADMINISTRATE, prj_id)
        RightsBO.user_wants_read_all(sce.session, ORDINARY_USER_USER_ID, [prj_id])
        with pytest.raises(AssertionError):
            RightsBO.user_wants(
                sce.session, ORDINARY_USER_USER_ID, Action.ADMINISTRATE, prj_id
            )
    assert _shadow_lines(shadow_log) == []
    assert _shadow_lines(shadow_log, "error") == []


def test_disagreement_is_logged_and_the_old_answer_kept(
    fastapi, shadow_log, monkeypatch
):
    prj_id = create_project(ADMIN_USER_ID, "Shadow disagree")
    # an ordinary user reads a PUBLIC project: allowed today
    monkeypatch.setattr(access_control, "decide_project", lambda *a, **k: False)
    with ProjectsService() as sce:
        RightsBO.user_wants(
            sce.session,
            ORDINARY_USER_USER_ID,
            Action.READ,
            prj_id,
            update_preference=False,
        )
    lines = _shadow_lines(shadow_log)
    assert lines == [
        "ACCESS SHADOW diff: user_wants user=%d action=READ resource=project[%d] "
        "old=allow new=Not authorized" % (ORDINARY_USER_USER_ID, prj_id)
    ]
    # through the API: still answered as before
    shadow_log.clear()
    rsp = fastapi.get(PROJECT_URL.format(project_id=prj_id), headers=ADMIN_AUTH)
    assert rsp.status_code == status.HTTP_200_OK


def test_known_difference_missing_project_for_anonymous(fastapi, shadow_log):
    # old: "Not authorized" for any missing project, new: "Not found"
    with ProjectsService() as sce:
        with pytest.raises(AssertionError, match="Not authorized"):
            RightsBO.anonymous_wants(sce.session, Action.READ, 999999)
    assert _shadow_lines(shadow_log) == [
        "ACCESS SHADOW diff: anonymous_wants user=None action=READ "
        "resource=project[999999] old=Not authorized new=Not found"
    ]


def test_shadow_errors_never_change_the_answer(fastapi, shadow_log, monkeypatch):
    prj_id = create_project(ADMIN_USER_ID, "Shadow error")

    def boom(*args, **kwargs):
        raise RuntimeError("shadow broken")

    monkeypatch.setattr(access_control.AccessControl, "probe", boom)
    with ProjectsService() as sce:
        user, project = RightsBO.user_wants(
            sce.session, ADMIN_USER_ID, Action.ADMINISTRATE, prj_id
        )
        assert project.projid == prj_id
        with pytest.raises(AssertionError, match="Not authorized"):
            RightsBO.user_wants(
                sce.session, ORDINARY_USER_USER_ID, Action.ADMINISTRATE, prj_id
            )
    errors = _shadow_lines(shadow_log, "error")
    assert len(errors) == 2 and all("shadow broken" in e for e in errors)
    assert _shadow_lines(shadow_log) == []


def test_empty_sets_are_not_compared(fastapi, shadow_log):
    with ProjectsService() as sce:
        RightsBO.user_wants_read_all(sce.session, ORDINARY_USER_USER_ID, [])
        RightsBO.anonymous_wants_read_all(sce.session, [])
    assert _shadow_lines(shadow_log) == []
    assert _shadow_lines(shadow_log, "error") == []


def test_disabled_shadow_leaves_the_check_untouched(monkeypatch, shadow_log):
    monkeypatch.setattr(Config, "get_access_shadow", lambda self: False)
    asked = []

    def check(session, user_id):
        return user_id

    wrapped = access_shadow.shadow_check(lambda **kw: asked.append(kw))(check)
    assert wrapped(None, 12) == 12
    assert asked == []
    assert _shadow_lines(shadow_log, "") == []


GLOBAL_ACTIONS = [
    Action.CREATE_PROJECT,
    Action.ADMINISTRATE_APP,
    Action.ADMINISTRATE_USERS,
    Action.CREATE_TAXON,
]


def test_global_actions_agree_with_rights_for_every_user(fastapi):
    # AccessControl decides global actions with its own table (GLOBAL_MATRIX), not with
    # RightsBO.get_allowed_actions: both must give the same answers, for every active user
    # of the test DB, among them a project manager, a users admin and the app admin.
    create_project(ORDINARY_USER_USER_ID, "Shadow global, managed")
    with ProjectsService() as sce:
        users = sce.session.scalars(
            select(User).where(User.status == UserStatus.active.value)
        ).all()
        assert {ADMIN_USER_ID, ORDINARY_USER_USER_ID, USERS_ADMIN_USER_ID} <= {
            u.id for u in users
        }
        acl = access_control.AccessControl(sce.session)
        for a_user in users:
            old = set(RightsBO.get_allowed_actions(a_user))
            for action in GLOBAL_ACTIONS:
                new = acl.probe(
                    access_control.Subject(a_user.id),
                    action,
                    access_control.Resource.global_(),
                )
                assert new.allowed == (action in old), (a_user.id, action.name)
