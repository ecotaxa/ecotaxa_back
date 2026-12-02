# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2026  Picheral, Colin, Irisson (UPMC-CNRS)
#
"""
Shadow mode of the access control (ACCESS_CONTROL_IMPLEMENTATION_PLAN.md, phase 3.1).

Each ``RightsBO`` check decorated with :func:`shadow_check` runs exactly as before:
its answer, value or ``AssertionError``, is the one the caller gets. Afterwards
:class:`BO.AccessControl.AccessControl` is asked the same question, without raising,
committing or touching the recent projects, and a disagreement is logged as one
WARNING line of the ``access_shadow`` logger::

    ACCESS SHADOW diff: user_wants user=12 action=READ resource=project[34] old=allow new=Not authorized

Nothing in the shadow can change the answer: its own errors are logged and swallowed.
Disabled with ``ACCESS_SHADOW = off`` in the configuration, read at each check.
"""
import functools
import inspect
from typing import Any, Callable, Optional, Sequence, Tuple, TypeVar

from helpers.AppConfig import Config
from helpers.DynamicLogs import get_logger

logger = get_logger("access_shadow")

ALLOW = "allow"
# Same messages as BO.Rights, not imported: BO.Rights imports this module
NOT_AUTHORIZED = "Not authorized"
NOT_FOUND = "Not found"

# What a RightsBO check asks: (session, user id or None, action, resource).
# resource: ("project", id) / ("projects", ids) / ("global",).
# None: nothing to compare (e.g. an empty project list).
Question = Optional[Tuple[Any, Optional[int], Any, Tuple[Any, ...]]]

F = TypeVar("F", bound=Callable[..., Any])


def _resource(spec: Tuple[Any, ...]):
    from BO.AccessControl import Resource  # local: BO.AccessControl imports BO.Rights

    kind = spec[0]
    if kind == "project":
        return Resource.project(spec[1])
    if kind == "projects":
        return Resource.projects(spec[1])
    assert kind == "global", spec
    return Resource.global_()


def _old_outcome(exc: Optional[AssertionError]) -> Optional[str]:
    """The old answer as the shadow compares it, None when it is not a rights answer."""
    if exc is None:
        return ALLOW
    message = str(exc)
    if message in (NOT_AUTHORIZED, NOT_FOUND):
        return message
    return None


def compare(method: str, question: Question, old: str) -> None:
    """Ask AccessControl the same question, log a disagreement. Never raises."""
    if question is None:
        return
    try:
        from BO.AccessControl import AccessControl, Subject

        session, user_id, action, spec = question
        decision = AccessControl(session).probe(Subject(user_id), action, _resource(spec))
        new = ALLOW if decision.allowed else (decision.reason or NOT_AUTHORIZED)
        if new != old:
            logger.warning(
                "ACCESS SHADOW diff: %s user=%s action=%s resource=%s old=%s new=%s",
                method,
                user_id,
                _action_name(action),
                _spec_text(spec),
                old,
                new,
            )
    except Exception as exc:  # the shadow must never change the answer
        logger.warning(
            "ACCESS SHADOW error: %s %s: %r", method, _question_text(question), exc
        )


def shadow_check(describe: Callable[..., Question]) -> Callable[[F], F]:
    """Decorator of a RightsBO check: ``describe`` gets the check's arguments by name
    and returns the question to ask AccessControl."""

    def decorate(func: F) -> F:
        signature = inspect.signature(func)
        method = func.__name__

        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            if not Config().get_access_shadow():
                return func(*args, **kwargs)
            try:
                question = _describe(describe, signature, args, kwargs)
            except Exception as exc:
                logger.warning("ACCESS SHADOW error: %s describe: %r", method, exc)
                return func(*args, **kwargs)
            try:
                ret = func(*args, **kwargs)
            except AssertionError as exc:
                old = _old_outcome(exc)
                if old is not None:
                    compare(method, question, old)
                raise
            compare(method, question, ALLOW)
            return ret

        return wrapper  # type: ignore[return-value]

    return decorate


def _describe(describe, signature, args, kwargs) -> Question:
    bound = signature.bind(*args, **kwargs)
    bound.apply_defaults()
    return describe(**bound.arguments)


def _action_name(action: Any) -> str:
    return getattr(action, "name", str(action))


def _spec_text(spec: Tuple[Any, ...]) -> str:
    if len(spec) == 1:
        return spec[0]
    ids: Any = spec[1]
    if isinstance(ids, Sequence) and not isinstance(ids, str):
        shown = ",".join(str(i) for i in list(ids)[:10])
        if len(ids) > 10:
            shown += ",...(%d)" % len(ids)
        return "%s[%s]" % (spec[0], shown)
    return "%s[%s]" % (spec[0], ids)


def _question_text(question: Question) -> str:
    if question is None:
        return "-"
    _session, user_id, action, spec = question
    return "user=%s action=%s resource=%s" % (
        user_id,
        _action_name(action),
        _spec_text(spec),
    )
