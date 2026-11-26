#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2026  Picheral, Colin, Irisson (UPMC-CNRS)
#
"""
Systematic audit of every HTTP entry point / background action in the back-end
and the *kind* of user permission each one requires.

Replaces the ad-hoc string-scanning ``list_entrypoints.py``. This tool parses the
code with :mod:`ast` (it never imports the app, touches the DB or needs a config)
and works in three stages:

1. Collect entry points: FastAPI routes in ``py/main.py``, the mounted OpenID
   router, the TUS big-files router, and every background ``JOB_TYPE``.
2. Build a permission index of the service / BO layer: for every ``Class.method``
   record which authorization primitive it invokes
   (``RightsBO.user_wants(Action.X)``, ``user_has_role(Role.X)``,
   ``is_manager()``, owner checks, ...), resolving inheritance and same-class
   helper calls.
3. Join 1 + 2, reduce each entry point to a single ``permission_class`` (its
   strongest *gate*) plus an orthogonal ``owner_check`` flag, and emit a TSV
   matrix and a grouped Markdown report.

Usage::

    python audit_permissions.py                       # writes the two default files
    python audit_permissions.py --tsv m.tsv --md r.md
    python audit_permissions.py --check               # exit 1 if anything is unresolved

Authorization mechanism recap (what the classifier keys on):
``main.py`` endpoints hold almost no auth logic. They declare an auth dependency
(``get_current_user`` / ``get_optional_current_user`` / none), wrap the service
call in ``with RightsThrower():`` and the real check happens one layer down in
``RightsBO`` (``py/BO/Rights.py``) which ``assert``s the sentinel strings
``"Not authorized"`` / ``"Not found"``. ``RightsThrower``
(``py/helpers/fastApiUtils.py``) turns those into HTTP 403 / 404, ``ValidityThrower``
turns any other ``AssertionError`` into 422.
"""
import argparse
import ast
import os
import sys
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple, Union

FuncDef = Union[ast.FunctionDef, ast.AsyncFunctionDef]

LOCK = "\U0001F512"  # 🔒
UNLOCK = "\U0001F513"  # 🔓

# --------------------------------------------------------------------------- #
# Permission taxonomy
# --------------------------------------------------------------------------- #
# Ordered weakest -> strongest. The classifier picks the max over this order.
PERM_ORDER: List[str] = [
    "PUBLIC",  # no auth needed or possible
    "OPTIONAL_AUTH",  # anonymous allowed, login only widens the result
    "AUTH_ANY",  # any authenticated *active* user
    "CREATE_PROJECT",  # any active user, gate is Action.CREATE_PROJECT
    "PROJECT_VIEW",  # View/Annotate/Manage priv, or project is OPEN/PUBLIC
    "PROJECT_ANNOTATE",  # Annotate or Manage priv on the project
    "PROJECT_MANAGE",  # Manage priv on the project
    "PROJECT_MANAGER_ANY",  # manages at least one project (Action.CREATE_TAXON)
    "USERS_ADMIN",  # Role.USERS_ADMINISTRATOR / User.is_manager()
    "APP_ADMIN",  # Role.APP_ADMINISTRATOR
]
PERM_RANK: Dict[str, int] = {name: i for i, name in enumerate(PERM_ORDER)}

TAXONOMY_DOC: List[Tuple[str, str, str]] = [
    ("PUBLIC", "no auth needed or possible", "no auth dependency and no rights gate"),
    (
        "OPTIONAL_AUTH",
        "anonymous allowed, login widens the result",
        "`get_optional_current_user` + `RightsBO.anonymous_wants` / `get_optional_user`, or a public-list branch",
    ),
    (
        "AUTH_ANY",
        "any authenticated **active** user",
        "`RightsBO.get_user_throw` and nothing stronger",
    ),
    (
        "CREATE_PROJECT",
        "any active user (project creation)",
        "`RightsBO.user_wants_create_project` / `Action.CREATE_PROJECT`",
    ),
    (
        "PROJECT_VIEW",
        "`View`/`Annotate`/`Manage` on the project, or project is OPEN/PUBLIC",
        "`RightsBO.user_wants(..., Action.READ, ...)`",
    ),
    (
        "PROJECT_ANNOTATE",
        "`Annotate` or `Manage` on the project",
        "`RightsBO.user_wants(..., Action.ANNOTATE, ...)`",
    ),
    (
        "PROJECT_MANAGE",
        "`Manage` on the project",
        "`RightsBO.user_wants(..., Action.ADMINISTRATE, ...)`",
    ),
    (
        "PROJECT_MANAGER_ANY",
        "manages at least one project",
        "`RightsBO.user_can_add_taxonomy` / `Action.CREATE_TAXON`",
    ),
    (
        "USERS_ADMIN",
        "`Role.USERS_ADMINISTRATOR` / `User.is_manager()` (or a collection manager, via fallback)",
        "`_current_is_admin`, `_is_manager_throw`, `is_manager()`, `user_has_role(Role.USERS_ADMINISTRATOR)`",
    ),
    (
        "APP_ADMIN",
        "`Role.APP_ADMINISTRATOR`",
        "`RightsBO.user_has_role(..., Role.APP_ADMINISTRATOR)`, `assert user.has_role(Role.APP_ADMINISTRATOR)`",
    ),
]

ACTION_TO_PERM: Dict[str, str] = {
    "READ": "PROJECT_VIEW",
    "ANNOTATE": "PROJECT_ANNOTATE",
    "ADMINISTRATE": "PROJECT_MANAGE",
    "CREATE_PROJECT": "CREATE_PROJECT",
    "CREATE_TAXON": "PROJECT_MANAGER_ANY",
    "ADMINISTRATE_APP": "APP_ADMIN",
    "ADMINISTRATE_USERS": "USERS_ADMIN",
}

# methods that take an Action/Role argument but do NOT check it (they mutate or
# just look users up by role)
NON_GATE_METHODS = {
    "grant",
    "set_allowed_actions",
    "add_recent_project",
    "_get_users_with_role",
    "get_users_with_role",
    "_get_users_admins",
    "get_admin_users",
    "get_users_admins",
    "users_admins",
}

# helper names that are themselves an admin/manager gate (they raise internally)
ADMIN_GATE_NAMES = {"_is_manager_throw", "_current_is_admin"}
ADMIN_HELPER_TOKENS = {
    "_is_manager_throw",
    "_current_is_admin",
    "is_manager",
    "user_has_role",
    "has_role",
}


# --------------------------------------------------------------------------- #
# Data model
# --------------------------------------------------------------------------- #
@dataclass
class MethodSignals:
    gates: Set[str] = field(default_factory=set)  # strong permission_class values
    weak_admin: Optional[str] = None  # USERS_ADMIN / APP_ADMIN seen in a branch/filter
    owner: bool = False
    admin_bypass: bool = False  # "... or user.has_role(APP_ADMINISTRATOR)"
    calls: Set[str] = field(default_factory=set)  # self.<name>() helper names
    ext_calls: Set[Tuple[str, str]] = field(default_factory=set)  # (OtherClass, method)
    evidence: List[str] = field(default_factory=list)  # "path:line  why"
    # positional parameter names (no self/cls), to match call-site arguments
    params: List[str] = field(default_factory=list)
    # gates whose Action comes from a parameter default: only apply to callers
    # which do not pass that parameter
    param_gates: Dict[str, Set[str]] = field(default_factory=dict)
    # gates behind `try: ... except AssertionError: return None` -> no 403,
    # the caller just filters out / answers 404
    soft_gates: Set[str] = field(default_factory=set)
    # callee label ("self.m" / "Cls.m") -> (keyword names, nb of positional args) passed
    call_args: Dict[str, Tuple[Set[str], int]] = field(default_factory=dict)
    soft_calls: Set[str] = field(default_factory=set)  # callee labels called in a soft try
    advisory: bool = False  # a gate's exception is swallowed (`except AssertionError: pass`)


@dataclass
class EntryPoint:
    kind: str  # rest | openid | tus | job
    operation_id: str
    http_method: str
    path: str
    tag: str
    auth_dependency: str  # get_current_user | get_optional_current_user | none
    throwers: str
    service_calls: List[Tuple[str, str]]  # [(ClassName, method), ...]
    docstring_lock: str
    src: str  # "path:line"
    # filled by classify()
    permission_class: str = ""
    project_action: str = ""
    owner_check: bool = False
    variant: str = ""
    evidence: List[str] = field(default_factory=list)
    flags: List[str] = field(default_factory=list)


# --------------------------------------------------------------------------- #
# Small AST helpers
# --------------------------------------------------------------------------- #
def _name_of(node: ast.AST) -> str:
    """Dotted name for Name / Attribute / Call chains, else ''."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _name_of(node.value)
        return f"{base}.{node.attr}" if base else node.attr
    if isinstance(node, ast.Call):
        return _name_of(node.func)
    return ""


def _str_const(node: Optional[ast.AST]) -> Optional[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _kw(call: ast.Call, name: str) -> Optional[ast.AST]:
    for k in call.keywords:
        if k.arg == name:
            return k.value
    return None


def _unparse(node: ast.AST) -> str:
    try:
        return ast.unparse(node)
    except Exception:  # pragma: no cover
        return ""


def _has_raise(nodes) -> bool:
    for n in nodes:
        for sub in ast.walk(n):
            if isinstance(sub, ast.Raise):
                return True
            if isinstance(sub, ast.Assert) and (
                isinstance(sub.test, ast.Constant) and sub.test.value is False
            ):
                return True
    return False


def _iter_py_files(root: str):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            d for d in dirnames if d not in {"myvenv", "__pycache__", ".git", "cmds"}
        ]
        for fn in filenames:
            if fn.endswith(".py"):
                yield os.path.join(dirpath, fn)


# --------------------------------------------------------------------------- #
# Stage 2 : permission index of the service / BO layer
# --------------------------------------------------------------------------- #
class SignalVisitor(ast.NodeVisitor):
    """Collect authorization primitives used inside one function body."""

    def __init__(self, rel: str, sig: MethodSignals):
        self.rel = rel
        self.sig = sig
        self.var_class: Dict[str, str] = {}  # local var / self.attr -> ClassName
        self.fn: Optional[FuncDef] = None
        self.try_mode = ""  # "" | "soft" | "advisory", see visit_Try

    def run(self, fn: FuncDef) -> None:
        self.fn = fn
        params = [a.arg for a in fn.args.posonlyargs + fn.args.args]
        if params and params[0] in ("self", "cls"):
            params = params[1:]
        self.sig.params = params
        # pre-pass: bind local vars & self.<attr> to the class they are built from
        for node in ast.walk(fn):
            targets = []
            if isinstance(node, ast.Assign):
                targets = node.targets
                value = node.value
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                targets = [node.target]
                value = node.value
            elif isinstance(node, ast.With):
                for item in node.items:
                    if isinstance(item.context_expr, ast.Call) and isinstance(
                        item.optional_vars, ast.Name
                    ):
                        cn = _name_of(item.context_expr.func).split(".")[-1]
                        if cn[:1].isupper():
                            self.var_class[item.optional_vars.id] = cn
                continue
            else:
                continue
            if not isinstance(value, ast.Call):
                continue
            cn = _name_of(value.func).split(".")[-1]
            if not cn[:1].isupper():
                continue
            for tgt in targets:
                key = _name_of(tgt)
                if key:
                    self.var_class[key.split(".")[-1] if "." not in key else key] = cn
        self.visit(fn)

    def _ev(self, node: ast.AST, why: str) -> None:
        if self.try_mode == "soft":
            why += "  [soft: AssertionError caught, result filtered]"
        elif self.try_mode == "advisory":
            why += "  [advisory: AssertionError swallowed, no gate]"
        self.sig.evidence.append(f"{self.rel}:{getattr(node, 'lineno', 0)}  {why}")

    def _gate(self, perm: str) -> None:
        if self.try_mode == "soft":
            self.sig.soft_gates.add(perm)
        elif self.try_mode == "advisory":
            self.sig.advisory = True
        else:
            self.sig.gates.add(perm)

    def _call(self, label: str, node: ast.Call) -> None:
        """Remember a helper call with the arguments passed, for _resolve."""
        kws, npos = self.sig.call_args.get(label, (set(), 0))
        kws = kws | {k.arg for k in node.keywords if k.arg}
        self.sig.call_args[label] = (kws, max(npos, len(node.args)))
        if self.try_mode == "soft":
            self.sig.soft_calls.add(label)
        elif self.try_mode == "advisory":
            self.sig.advisory = True

    # -- try: <gate> except AssertionError: ... ------------------------ #
    def visit_Try(self, node: ast.Try) -> None:
        mode = ""
        for h in node.handlers:
            if h.type is not None and _name_of(h.type) == "AssertionError":
                if _has_raise(h.body):
                    continue
                exits = any(
                    isinstance(s, (ast.Return, ast.Continue, ast.Break))
                    for b in h.body
                    for s in ast.walk(b)
                )
                mode = "soft" if exits else "advisory"
        if not mode:
            self.generic_visit(node)
            return
        prev, self.try_mode = self.try_mode, mode
        for stmt in node.body:
            self.visit(stmt)
        self.try_mode = prev
        for stmt in node.handlers + node.orelse + node.finalbody:
            self.visit(stmt)

    # -- direct RightsBO / helper calls --------------------------------- #
    def visit_Call(self, node: ast.Call) -> None:
        dotted = _name_of(node.func)
        tail = dotted.split(".")[-1]

        if tail in ("user_wants", "user_wants_export"):
            actions = self._action_arg(node)
            variant = " [export ladder]" if tail == "user_wants_export" else ""
            param, default = self._param_action(node)
            if param:
                # e.g. `def f(..., action=Action.ADMINISTRATE): user_wants(..., action, ...)`
                perms = {ACTION_TO_PERM.get(a, "PROJECT_VIEW") for a in default}
                if self.try_mode == "soft":
                    self.sig.soft_gates |= perms
                elif self.try_mode == "advisory":
                    self.sig.advisory = True
                else:
                    self.sig.param_gates.setdefault(param, set()).update(perms)
                self._ev(
                    node,
                    f"{dotted}(action=<param {param}, default Action."
                    f"{'|'.join(sorted(default))}>){variant}",
                )
            elif not actions:
                self._gate("PROJECT_VIEW")
                self._ev(node, f"{dotted}(<unresolved action>, floor=READ){variant}")
            else:
                for a in actions:
                    self._gate(ACTION_TO_PERM.get(a, "PROJECT_VIEW"))
                self._ev(
                    node,
                    f"{dotted}(Action.{'|'.join(sorted(actions))}){variant}",
                )
        elif tail == "user_wants_read_all":
            # user_wants(Action.READ) on each project of a set, in one query
            self._gate("PROJECT_VIEW")
            self._ev(node, f"{dotted}(...)  READ on every project of the set")
        elif tail in ("anonymous_wants", "anonymous_wants_read_all"):
            self._gate("OPTIONAL_AUTH")
            self._ev(node, f"{dotted}(...)  anonymous READ of OPEN project")
        elif tail == "user_wants_create_project":
            self._gate("CREATE_PROJECT")
            self._ev(node, f"{dotted}(...)")
        elif tail == "user_can_add_taxonomy":
            self._gate("PROJECT_MANAGER_ANY")
            self._ev(node, f"{dotted}(...)")
        elif tail == "user_has_role":
            role = self._role_arg(node)
            perm = {"USERS_ADMINISTRATOR": "USERS_ADMIN", "APP_ADMINISTRATOR": "APP_ADMIN"}.get(
                role or "", "APP_ADMIN"
            )
            self._gate(perm)
            self._ev(node, f"{dotted}(Role.{role})")
        elif tail == "get_user_throw":
            self._gate("AUTH_ANY")
            self._ev(node, f"{dotted}(...)")
        elif tail == "get_optional_user":
            self._gate("OPTIONAL_AUTH")
            self._ev(node, f"{dotted}(...)")
        elif isinstance(node.func, ast.Attribute):
            recv = _name_of(node.func.value)
            recv_short = recv.split(".")[-1]
            meth = node.func.attr
            if recv in ("self", "self.__class__"):
                self._call(f"self.{meth}", node)
                if self.try_mode != "advisory":
                    self.sig.calls.add(meth)
                self._scan_passthrough_action(node)
            elif recv_short in self.var_class:
                self._call(f"{self.var_class[recv_short]}.{meth}", node)
                if self.try_mode != "advisory":
                    self.sig.ext_calls.add((self.var_class[recv_short], meth))
                self._scan_passthrough_action(node)
            elif recv_short[:1].isupper() and recv_short not in ("Role", "Action"):
                self._call(f"{recv_short}.{meth}", node)
                if self.try_mode != "advisory":
                    self.sig.ext_calls.add((recv_short, meth))
                if meth not in NON_GATE_METHODS:
                    self._scan_passthrough_action(node)

        self.generic_visit(node)

    def _scan_passthrough_action(self, node: ast.Call) -> None:
        """A helper like `self._the_project_for(uid, ids, Action.ADMINISTRATE)` is
        gated by the `Action.*` literal handed to it — pick it up at the call site."""
        if _name_of(node.func).split(".")[-1] in NON_GATE_METHODS:
            return
        for arg in list(node.args) + [k.value for k in node.keywords]:
            nm = _name_of(arg)
            if nm.startswith("Action."):
                act = nm.split(".", 1)[1]
                if act in ACTION_TO_PERM:
                    self._gate(ACTION_TO_PERM[act])
                    self._ev(node, f"{_name_of(node.func)}(..., {nm}, ...)")
            elif nm == "Role.APP_ADMINISTRATOR":
                self._gate("APP_ADMIN")
                self._ev(node, f"{_name_of(node.func)}(..., {nm}, ...)")
            elif nm == "Role.USERS_ADMINISTRATOR":
                self._gate("USERS_ADMIN")
                self._ev(node, f"{_name_of(node.func)}(..., {nm}, ...)")
        # `helper(..., action=action)` with a local `action = Action.X` (if/else)
        kw = _kw(node, "action")
        if isinstance(kw, ast.Name):
            acts = {a for a in self._actions_in(kw, depth=0) if a in ACTION_TO_PERM}
            for a in acts:
                self._gate(ACTION_TO_PERM[a])
            if acts:
                self._ev(
                    node,
                    f"{_name_of(node.func)}(..., action=Action.{'|'.join(sorted(acts))}, ...)",
                )

    # -- statement-level bare helper call = a gate --------------------- #
    def visit_Expr(self, node: ast.Expr) -> None:
        if isinstance(node.value, ast.Call):
            tail = _name_of(node.value.func).split(".")[-1]
            if tail in ADMIN_GATE_NAMES:
                self._gate("USERS_ADMIN")
                self._ev(node, f"{tail}(...) as a statement (raises if not manager)")
        self.generic_visit(node)

    # -- assert-based checks ------------------------------------------- #
    def visit_Assert(self, node: ast.Assert) -> None:
        msg = _name_of(node.msg) if node.msg is not None else ""
        raw = _unparse(node.test)
        is_authz = "NOT_AUTHORIZED" in msg or "NOT_AUTHORIZED" in raw
        has_or = isinstance(node.test, ast.BoolOp) and isinstance(node.test.op, ast.Or)
        owner_ish = "owner_id" in raw or ".owner" in raw
        admin_ish = any(t in raw for t in ADMIN_HELPER_TOKENS)

        if owner_ish:
            self.sig.owner = True
            self._ev(node, f"owner check: assert {raw[:90]}")
        if admin_ish and is_authz:
            level = "APP_ADMIN" if "APP_ADMINISTRATOR" in raw else "USERS_ADMIN"
            if has_or:
                self.sig.admin_bypass = True
                self.sig.weak_admin = _max_perm(self.sig.weak_admin, level)
                self._ev(node, f"{level} bypass: assert {raw[:90]}")
            else:
                self.sig.gates.add(level)
                self._ev(node, f"{level} gate: assert {raw[:90]}")
        self.generic_visit(node)

    # -- if <admin check>: ... raise  => a gate ----------------------- #
    def visit_If(self, node: ast.If) -> None:
        raw = _unparse(node.test)
        admin_ish = any(t in raw for t in ADMIN_HELPER_TOKENS)
        if admin_ish:
            level = "APP_ADMIN" if "APP_ADMINISTRATOR" in raw else "USERS_ADMIN"
            if _has_raise(node.body) or _has_raise(node.orelse):
                self.sig.gates.add(level)
                self._ev(node, f"{level} gate: if {raw[:80]}: ... raise")
            else:
                self.sig.weak_admin = _max_perm(self.sig.weak_admin, level)
                self._ev(node, f"{level} branch (filters result): if {raw[:80]}")
        self.generic_visit(node)

    # -- Action.X in get_allowed_actions(...) ------------------------- #
    def visit_Compare(self, node: ast.Compare) -> None:
        raw = _unparse(node)
        if "get_allowed_actions" in raw:
            left = _name_of(node.left)
            if left.startswith("Action."):
                act = left.split(".", 1)[1]
                if act in ACTION_TO_PERM:
                    self.sig.gates.add(ACTION_TO_PERM[act])
                    self._ev(node, f"{left} in get_allowed_actions(...)")
        if "owner_id" in raw:
            self.sig.owner = True
        self.generic_visit(node)

    # -- arg readers ------------------------------------------------------ #
    def _action_arg(self, call: ast.Call) -> Set[str]:
        """Return the set of Action.* names the call is gated by ({} if unresolved)."""
        cand = _kw(call, "action")
        if cand is None and len(call.args) >= 3:
            cand = call.args[2]
        return self._actions_in(cand, depth=0)

    def _param_action(self, call: ast.Call) -> Tuple[str, Set[str]]:
        """If the call's action is a parameter of the enclosing function with an
        `Action.*` default (and never reassigned), return (param name, default)."""
        cand = _kw(call, "action")
        if cand is None and len(call.args) >= 3:
            cand = call.args[2]
        if not isinstance(cand, ast.Name) or self.fn is None:
            return "", set()
        args = self.fn.args
        positional = args.posonlyargs + args.args
        pairs = list(zip(positional[len(positional) - len(args.defaults) :], args.defaults))
        pairs += [(a, d) for a, d in zip(args.kwonlyargs, args.kw_defaults) if d is not None]
        for arg, default in pairs:
            if arg.arg != cand.id:
                continue
            for stmt in ast.walk(self.fn):
                if isinstance(stmt, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == cand.id for t in stmt.targets
                ):
                    return "", set()
            acts = self._actions_in(default, depth=0)
            return (cand.id, acts) if acts else ("", set())
        return "", set()

    def _actions_in(self, node: Optional[ast.AST], depth: int) -> Set[str]:
        if node is None or depth > 2:
            return set()
        if isinstance(node, ast.Attribute):
            nm = _name_of(node)
            return {nm.split(".", 1)[1]} if nm.startswith("Action.") else set()
        if isinstance(node, ast.IfExp):  # `A if cond else B`
            return self._actions_in(node.body, depth + 1) | self._actions_in(
                node.orelse, depth + 1
            )
        if isinstance(node, ast.Name) and self.fn is not None:
            # resolve a local `x = <Action.* / ternary>` assignment
            found: Set[str] = set()
            for stmt in ast.walk(self.fn):
                if isinstance(stmt, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == node.id for t in stmt.targets
                ):
                    found |= self._actions_in(stmt.value, depth + 1)
            return found
        return set()

    def _role_arg(self, call: ast.Call) -> Optional[str]:
        for arg in list(call.args) + [k.value for k in call.keywords]:
            nm = _name_of(arg)
            if nm.startswith("Role."):
                return nm.split(".", 1)[1]
        return None


def _max_perm(a: Optional[str], b: Optional[str]) -> Optional[str]:
    cands = [p for p in (a, b) if p]
    return max(cands, key=lambda p: PERM_RANK.get(p, -1)) if cands else None


class ClassInfo:
    def __init__(self, name: str, bases: List[str], rel: str):
        self.name = name
        self.bases = bases
        self.rel = rel
        self.methods: Dict[str, MethodSignals] = {}


def build_class_table(py_root: str) -> Dict[str, ClassInfo]:
    table: Dict[str, ClassInfo] = {}
    scan_dirs = [
        os.path.join(py_root, "API_operations"),
        os.path.join(py_root, "BO"),
        os.path.join(py_root, "helpers"),
    ]
    for base in scan_dirs:
        if not os.path.isdir(base):
            continue
        for path in _iter_py_files(base):
            rel = os.path.relpath(path, os.path.dirname(py_root))
            try:
                tree = ast.parse(open(path, encoding="utf-8").read(), filename=path)
            except SyntaxError:
                continue
            for cls in [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]:
                info = table.setdefault(
                    cls.name,
                    ClassInfo(
                        cls.name,
                        [_name_of(b).split(".")[-1] for b in cls.bases],
                        rel,
                    ),
                )
                for fn in [
                    n
                    for n in cls.body
                    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                ]:
                    sig = MethodSignals()
                    SignalVisitor(rel, sig).run(fn)
                    info.methods[fn.name] = sig
    _resolve(table)
    return table


def _lookup(table: Dict[str, ClassInfo], cls: str, meth: str) -> Optional[MethodSignals]:
    """Resolve a method following base classes (BFS)."""
    seen: Set[str] = set()
    queue = [cls]
    while queue:
        cur = queue.pop(0)
        if cur in seen or cur not in table:
            continue
        seen.add(cur)
        info = table[cur]
        if meth in info.methods:
            return info.methods[meth]
        queue.extend(info.bases)
    return None


def _resolve(table: Dict[str, ClassInfo]) -> None:
    """Merge signals of called helpers (same-class + resolved cross-class + base
    methods) into their callers, as a bounded fixpoint."""
    for _ in range(8):
        changed = False
        for cname, info in table.items():
            for sig in info.methods.values():
                targets: List[Tuple[str, MethodSignals]] = []
                for callee in list(sig.calls):
                    local = _lookup(table, cname, callee)
                    if local is not None and local is not sig:
                        targets.append((f"self.{callee}", local))
                for ext_cls, ext_meth in list(sig.ext_calls):
                    ext = _lookup(table, ext_cls, ext_meth)
                    if ext is not None and ext is not sig:
                        targets.append((f"{ext_cls}.{ext_meth}", ext))
                for label, tsig in targets:
                    before = (
                        len(sig.gates),
                        len(sig.soft_gates),
                        sig.advisory,
                        sig.owner,
                        sig.admin_bypass,
                        sig.weak_admin,
                        len(sig.evidence),
                    )
                    # a parameter-default gate holds unless this caller passes the parameter
                    kws, npos = sig.call_args.get(label, (set(), 0))
                    hard = set(tsig.gates)
                    for pname, pgates in tsig.param_gates.items():
                        idx = tsig.params.index(pname) if pname in tsig.params else -1
                        if pname not in kws and not (0 <= idx < npos):
                            hard |= pgates
                    if label in sig.soft_calls:
                        sig.soft_gates |= hard | tsig.soft_gates
                    else:
                        sig.gates |= hard
                        sig.soft_gates |= tsig.soft_gates
                    sig.advisory = sig.advisory or tsig.advisory
                    sig.owner = sig.owner or tsig.owner
                    sig.admin_bypass = sig.admin_bypass or tsig.admin_bypass
                    sig.weak_admin = _max_perm(sig.weak_admin, tsig.weak_admin)
                    via = f"{label}, soft" if label in sig.soft_calls else label
                    for ev in tsig.evidence:
                        tag = f"(via {via}) {ev}"
                        if tag not in sig.evidence:
                            sig.evidence.append(tag)
                    after = (
                        len(sig.gates),
                        len(sig.soft_gates),
                        sig.advisory,
                        sig.owner,
                        sig.admin_bypass,
                        sig.weak_admin,
                        len(sig.evidence),
                    )
                    if before != after:
                        changed = True
        if not changed:
            break


# --------------------------------------------------------------------------- #
# Stage 1 : collect entry points
# --------------------------------------------------------------------------- #
AUTH_DEPS = {"get_current_user", "get_optional_current_user"}
HTTP_METHODS = {"get", "post", "put", "patch", "delete"}


class BodyScanner(ast.NodeVisitor):
    """Service instantiations + method calls + throwers inside an endpoint body.

    Calls to plain helper functions of the same module (``helpers``, e.g. one
    ``_samples_search`` shared by a GET and a POST route) are followed: their
    body counts as part of the endpoint.
    """

    def __init__(self, helpers: Optional[Dict[str, FuncDef]] = None) -> None:
        self.var_to_class: Dict[str, str] = {}
        self.calls: List[Tuple[str, str]] = []
        self.throwers: List[str] = []
        self.helpers: Dict[str, FuncDef] = helpers or {}
        self.followed: Set[str] = set()

    def visit_With(self, node: ast.With) -> None:
        for item in node.items:
            ce = item.context_expr
            if isinstance(ce, ast.Call):
                fname = _name_of(ce.func)
                short = fname.split(".")[-1]
                if short in ("RightsThrower", "ValidityThrower"):
                    if short not in self.throwers:
                        self.throwers.append(short)
                elif short[:1].isupper():
                    var = (
                        item.optional_vars.id
                        if isinstance(item.optional_vars, ast.Name)
                        else None
                    )
                    if var:
                        self.var_to_class[var] = short
                    self._record(short, "__init__", ce)
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        if isinstance(node.func, ast.Attribute):
            recv = _name_of(node.func.value).split(".")[-1]
            cls = self.var_to_class.get(recv)
            if cls:
                self._record(cls, node.func.attr, node)
            elif recv[:1].isupper() and recv not in ("Depends",):
                self._record(recv, node.func.attr, node)
        elif isinstance(node.func, ast.Name) and node.func.id[:1].isupper():
            self._record(node.func.id, "__init__", node)
        elif isinstance(node.func, ast.Name) and node.func.id in self.helpers:
            self._follow(node.func.id)
        self.generic_visit(node)

    def _follow(self, name: str) -> None:
        if name in self.followed:
            return
        self.followed.add(name)
        for stmt in self.helpers[name].body:
            self.visit(stmt)

    def _record(self, cls: str, meth: str, node: ast.AST) -> None:
        if (cls, meth) not in self.calls:
            self.calls.append((cls, meth))


IGNORED_CALL_CLASSES = {
    "RightsThrower",
    "ValidityThrower",
    "DBSyncService",
    "HTTPException",
    "MyORJSONResponse",
    "StreamingResponse",
    "Response",
    "FileResponse",
}


def _auth_dep_of(fn: FuncDef) -> str:
    args = fn.args
    for default in list(args.defaults) + list(args.kw_defaults):
        if isinstance(default, ast.Call) and _name_of(default.func).endswith("Depends"):
            if default.args:
                dep = _name_of(default.args[0]).split(".")[-1]
                if dep in AUTH_DEPS:
                    return dep
    return "none"


def _lock_line(doc: Optional[str]) -> str:
    if not doc:
        return ""
    hits = [
        ln.strip().lstrip(LOCK + UNLOCK).strip(" *:")
        for ln in doc.splitlines()
        if LOCK in ln or UNLOCK in ln
    ]
    return " / ".join(h for h in hits if h)


def _route_decorator(fn: FuncDef, obj_names: Set[str]):
    for dec in fn.decorator_list:
        if isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute):
            if _name_of(dec.func.value) in obj_names and dec.func.attr in HTTP_METHODS:
                return dec
    return None


def collect_routes(
    module_path: str, rel: str, kind: str, obj_names: Set[str]
) -> List[EntryPoint]:
    tree = ast.parse(open(module_path, encoding="utf-8").read(), filename=module_path)
    out: List[EntryPoint] = []
    # module-level functions that are not routes: followed when a route calls them
    helpers: Dict[str, FuncDef] = {
        n.name: n
        for n in tree.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        and _route_decorator(n, obj_names) is None
    }
    for fn in [
        n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]:
        dec = _route_decorator(fn, obj_names)
        if dec is None:
            continue
        path = _str_const(dec.args[0]) if dec.args else ""
        op = _str_const(_kw(dec, "operation_id")) or fn.name
        tags_node = _kw(dec, "tags")
        tag = ""
        if isinstance(tags_node, (ast.List, ast.Tuple)) and tags_node.elts:
            tag = _str_const(tags_node.elts[0]) or ""
        scanner = BodyScanner(helpers)
        for stmt in fn.body:
            scanner.visit(stmt)
        calls = [c for c in scanner.calls if c[0] not in IGNORED_CALL_CLASSES]
        out.append(
            EntryPoint(
                kind=kind,
                operation_id=op,
                http_method=dec.func.attr.upper(),
                path=path or "",
                tag=tag,
                auth_dependency=_auth_dep_of(fn),
                throwers="+".join(scanner.throwers),
                service_calls=calls,
                docstring_lock=_lock_line(ast.get_docstring(fn)),
                src=f"{rel}:{fn.lineno}",
            )
        )
    return out


def collect_job_actions(py_root: str, table: Dict[str, "ClassInfo"]) -> List[EntryPoint]:
    out: List[EntryPoint] = []
    base = os.path.join(py_root, "API_operations")

    # a class is a "job service" if any ancestor is *JobServiceBase / *ImportServiceBase
    def _is_job(cname: str, seen: Optional[Set[str]] = None) -> bool:
        seen = seen or set()
        if cname in seen:
            return False
        seen.add(cname)
        if cname.endswith("JobServiceBase") or cname.endswith("ImportServiceBase"):
            return True
        info = table.get(cname)
        if info is None:
            return False
        return any(_is_job(b, seen) for b in info.bases)

    for path in _iter_py_files(base):
        rel = os.path.relpath(path, os.path.dirname(py_root))
        try:
            tree = ast.parse(open(path, encoding="utf-8").read(), filename=path)
        except SyntaxError:
            continue
        for cls in [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]:
            if not any(_is_job(b) for b in (_name_of(x).split(".")[-1] for x in cls.bases)):
                continue
            job_type = None
            for stmt in cls.body:
                if isinstance(stmt, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == "JOB_TYPE" for t in stmt.targets
                ):
                    job_type = _str_const(stmt.value)
            if not job_type:
                continue
            calls = [
                (cls.name, m)
                for m in ("__init__", "init_args", "run", "do_run", "prepare_run", "start")
            ]
            out.append(
                EntryPoint(
                    kind="job",
                    operation_id=job_type,
                    http_method="JOB",
                    path=cls.name,
                    tag="background-job",
                    auth_dependency="get_current_user",
                    throwers="",
                    service_calls=calls,
                    docstring_lock=_lock_line(ast.get_docstring(cls)),
                    src=f"{rel}:{cls.lineno}",
                )
            )
    return out


# --------------------------------------------------------------------------- #
# Stage 3 : classify
# --------------------------------------------------------------------------- #
def classify(ep: EntryPoint, table: Dict[str, ClassInfo]) -> None:
    gates: Set[str] = set()
    weak_admin: Optional[str] = None
    owner = False
    admin_bypass = False
    evidence: List[str] = []
    soft: Set[str] = set()
    advisory = False
    for cls, meth in ep.service_calls:
        sig = _lookup(table, cls, meth)
        if sig is None:
            continue
        gates |= sig.gates
        for pgates in sig.param_gates.values():
            gates |= pgates
        soft |= sig.soft_gates
        advisory = advisory or sig.advisory
        weak_admin = _max_perm(weak_admin, sig.weak_admin)
        owner = owner or sig.owner
        admin_bypass = admin_bypass or sig.admin_bypass
        for ev in sig.evidence:
            line = f"{cls}.{meth}  {ev}"
            if line not in evidence:
                evidence.append(line)

    ep.owner_check = owner
    ep.evidence = evidence

    # a check whose AssertionError is caught: no 403, but no data either
    # (filtered out of a list, or None -> 404). It counts when it is the strongest.
    rank = lambda ps: max((PERM_RANK.get(p, -1) for p in ps), default=-1)
    soft_gated = bool(soft) and rank(soft) > rank(gates)
    if soft_gated:
        gates |= soft

    # finest project level -> project_action column
    for lvl, act in (
        ("PROJECT_MANAGE", "ADMINISTRATE"),
        ("PROJECT_ANNOTATE", "ANNOTATE"),
        ("PROJECT_VIEW", "READ"),
    ):
        if lvl in gates:
            ep.project_action = act
            break
    if any("export ladder" in e for e in evidence):
        ep.variant = "export"
    # a single user_wants() call whose action is `A if cond else B` -> the
    # headline shows the strict (managing) branch; note it escalates.
    conditional = any("|" in e and "Action." in e for e in evidence)

    # ---- reduce to one headline class ------------------------------- #
    project_gates = {g for g in gates if g.startswith("PROJECT_") or g == "CREATE_PROJECT"}
    project_ladder = {"PROJECT_VIEW", "PROJECT_ANNOTATE", "PROJECT_MANAGE"}
    # PROJECT_VIEW ⊂ ANNOTATE ⊂ MANAGE: a method that reads then writes hits
    # several rungs of the same ladder — that is not ambiguity, just take the top.
    divergent_gates = project_gates - project_ladder or (
        project_gates & project_ladder and project_gates - project_ladder
    )
    if gates:
        ep.permission_class = max(gates, key=lambda p: PERM_RANK.get(p, -1))
        # `A if cond else B` action + a read-ish (GET) endpoint -> report the
        # lenient branch; a writing endpoint -> keep the strict one.
        if (
            conditional
            and ep.http_method == "GET"
            and ep.permission_class in project_ladder
            and (project_gates & project_ladder)
        ):
            ep.permission_class = min(
                project_gates & project_ladder,
                key=lambda p: PERM_RANK.get(p, 99),
            )
        # "admin only, enforced by returning nothing" — AUTH_ANY is just the
        # login check; the admin branch + the 🔒 note are the real intent.
        if (
            gates == {"AUTH_ANY"}
            and weak_admin
            and _lock_mentions_admin(ep.docstring_lock)
        ):
            ep.permission_class = weak_admin
            ep.flags.append("soft-gate(result-filtered)")
    elif weak_admin and _lock_mentions_admin(ep.docstring_lock):
        ep.permission_class = weak_admin
        ep.flags.append("soft-gate(result-filtered)")
    else:
        base = {
            "none": "PUBLIC",
            "get_optional_current_user": "OPTIONAL_AUTH",
            "get_current_user": "AUTH_ANY",
        }[ep.auth_dependency]
        ep.permission_class = base
        if ep.auth_dependency != "none":
            if not ep.service_calls:
                ep.flags.append("trivial-endpoint")  # no service layer to gate
            elif advisory:
                pass  # the only check is advisory: known to be ungated, flagged below
            elif ep.throwers or _lock_mentions_admin(ep.docstring_lock):
                # a thrower / admin-ish 🔒 note implies a gate we could not
                # resolve -> real review item (often an intentionally ungated
                # service, worth confirming)
                ep.flags.append("unresolved")
            else:
                ep.flags.append("no-explicit-gate")  # just "any logged-in user"
        if ep.auth_dependency == "none" and ep.throwers:
            ep.flags.append("rightsthrower-no-gate")

    # notes / flags
    if conditional and ep.permission_class.startswith("PROJECT_"):
        ep.flags.append("conditional-gate(depends on request args)")
    elif len(project_gates) > 1 and divergent_gates:
        ep.flags.append("multiple-gates:" + ",".join(sorted(project_gates)))
    if admin_bypass and not ep.permission_class.endswith("ADMIN"):
        ep.flags.append("admin-bypass")
    if weak_admin and gates and not ep.permission_class.endswith("ADMIN"):
        ep.flags.append(f"also-{weak_admin.lower()}-branch")
    if soft_gated:
        ep.flags.append("soft-gate(result-filtered)")
    if advisory:
        ep.flags.append("advisory-check(no-gate)")
    if ep.auth_dependency == "get_optional_current_user" and ep.permission_class in (
        "PROJECT_VIEW",
        "PROJECT_ANNOTATE",
        "PROJECT_MANAGE",
    ):
        ep.flags.append("anon-ok-for-open-projects")
    if _lock_mentions_admin(ep.docstring_lock) and PERM_RANK.get(
        ep.permission_class, 0
    ) < PERM_RANK["PROJECT_MANAGE"] and "soft-gate(result-filtered)" not in ep.flags:
        ep.flags.append("doc-mentions-admin?")


def _lock_mentions_admin(lock: str) -> bool:
    lo = lock.lower()
    return any(w in lo for w in ("administrator", "admin", " manager", "app manager"))


# --------------------------------------------------------------------------- #
# Output
# --------------------------------------------------------------------------- #
TSV_COLS = [
    "kind",
    "operation_id",
    "http_method",
    "path",
    "tag",
    "auth_dependency",
    "throwers",
    "permission_class",
    "project_action",
    "owner_check",
    "variant",
    "service_calls",
    "docstring_lock",
    "src",
    "evidence",
    "flags",
]


def write_tsv(eps: List[EntryPoint], out_path: str) -> None:
    with open(out_path, "w", encoding="utf-8", newline="") as fh:
        fh.write("\t".join(TSV_COLS) + "\n")
        for ep in eps:
            row = [
                ep.kind,
                ep.operation_id,
                ep.http_method,
                ep.path,
                ep.tag,
                ep.auth_dependency,
                ep.throwers,
                ep.permission_class,
                ep.project_action,
                "yes" if ep.owner_check else "",
                ep.variant,
                " ".join(f"{c}.{m}" for c, m in ep.service_calls),
                ep.docstring_lock,
                ep.src,
                " ; ".join(ep.evidence),
                ",".join(dict.fromkeys(ep.flags)),
            ]
            fh.write(
                "\t".join(str(c).replace("\t", " ").replace("\n", " ") for c in row) + "\n"
            )


def write_md(
    eps: List[EntryPoint], rights_methods: List[Tuple[str, str]], out_path: str
) -> None:
    lines: List[str] = []
    w = lines.append
    w("# Permission matrix — every entry point / action\n")
    w("_Generated by `audit_permissions.py` — do not hand-edit; re-run the script._\n")
    w("## How authorization works here\n")
    w(
        "`py/main.py` endpoints hold almost no auth logic. Each declares an auth "
        "dependency (`get_current_user`, `get_optional_current_user`, or none), "
        "wraps the service call in `with RightsThrower():`, and the real check "
        "happens one layer down in `RightsBO` (`py/BO/Rights.py`), which `assert`s "
        'the sentinels `"Not authorized"` / `"Not found"`. `RightsThrower` '
        "(`py/helpers/fastApiUtils.py`) converts those to HTTP 403 / 404; "
        "`ValidityThrower` converts any other `AssertionError` to 422. This report "
        "resolves each endpoint through its service class + method (following "
        "inheritance and same-class helper calls) down to the primitive that "
        "actually gates it.\n"
    )
    w("## Permission classes (weakest → strongest)\n")
    w("| class | meaning | detected via |")
    w("|---|---|---|")
    for name, meaning, how in TAXONOMY_DOC:
        w(f"| `{name}` | {meaning} | {how} |")
    w("")
    w(
        "`owner_check` is orthogonal: the endpoint additionally restricts to the "
        "owner of the object (own jobs, own user record, own private file dir), "
        "usually with an `APP_ADMIN` bypass. `variant = export` means the gate is "
        "`RightsBO.user_wants_export` (same ladder, but *public* there means only "
        "`access == OPEN`). `flags` carries caveats: `unresolved` (auth required "
        "but no downstream gate was found — inspect by hand), `multiple-gates:*` "
        "(alternative gates depending on args, headline shows the strongest), "
        "`admin-bypass`, `anon-ok-for-open-projects`, "
        "`soft-gate(result-filtered)` (the check's `AssertionError` is caught: "
        "users without the right get an empty result or a 404 rather than a 403), "
        "`advisory-check(no-gate)` (a rights check runs but its failure is "
        "swallowed, e.g. only to compute a `can_be_administered` flag — it does "
        "not protect anything). An `Action` taken from a parameter default "
        "(`def f(..., action=Action.ADMINISTRATE)`) applies to callers that do "
        "not pass that parameter.\n"
    )

    counts: Dict[str, int] = {}
    for ep in eps:
        counts[ep.permission_class] = counts.get(ep.permission_class, 0) + 1
    w("## Summary\n")
    w("| permission_class | count |")
    w("|---|---|")
    for name in PERM_ORDER:
        if counts.get(name):
            w(f"| `{name}` | {counts[name]} |")
    n_owner = sum(1 for e in eps if e.owner_check)
    n_flag = sum(1 for e in eps if "unresolved" in e.flags)
    w(f"\n**{len(eps)} entry points / actions** — {n_owner} add an owner check, "
      f"{n_flag} unresolved (need a manual look).\n")

    by_kind = {"rest": "REST endpoints (`py/main.py`)",
               "openid": "OpenID router",
               "tus": "TUS upload router",
               "job": "Background job actions"}
    for name in PERM_ORDER:
        group = [e for e in eps if e.permission_class == name]
        if not group:
            continue
        w(f"## {name}  ({len(group)})\n")
        w("| operation_id | kind | method & path | owner | gate evidence | flags |")
        w("|---|---|---|---|---|---|")
        for ep in sorted(group, key=lambda e: (e.kind, e.tag, e.operation_id)):
            ev = "; ".join(ep.evidence[:2]) if ep.evidence else (ep.docstring_lock or "—")
            ev = ev.replace("|", "\\|")
            w(
                f"| `{ep.operation_id}` | {ep.kind} | `{ep.http_method} {ep.path}` | "
                f"{'✅' if ep.owner_check else ''} | {ev} | "
                f"{', '.join(dict.fromkeys(ep.flags))} |"
            )
        w("")

    review_prefixes = ("unresolved", "doc-mentions", "multiple-gates")
    flagged = [
        e
        for e in eps
        if any(f.startswith(review_prefixes) for f in e.flags)
        or ("rightsthrower-no-gate" in e.flags and e.permission_class != "PUBLIC")
    ]
    if flagged:
        w("## Needs a manual look\n")
        w("| operation_id | permission_class | flags | 🔒 docstring | service calls | src |")
        w("|---|---|---|---|---|---|")
        for ep in sorted(flagged, key=lambda e: e.operation_id):
            calls = ", ".join(f"`{c}.{m}`" for c, m in ep.service_calls[:5])
            w(
                f"| `{ep.operation_id}` | `{ep.permission_class}` | "
                f"{', '.join(dict.fromkeys(ep.flags))} | {ep.docstring_lock} | {calls} | {ep.src} |"
            )
        w("")

    w("## Appendix — `RightsBO` primitives (`py/BO/Rights.py`)\n")
    w("| primitive | asserts / enforces |")
    w("|---|---|")
    for meth, what in rights_methods:
        w(f"| `{meth}` | {what} |")
    w("")

    open(out_path, "w", encoding="utf-8").write("\n".join(lines))


RIGHTS_METHODS: List[Tuple[str, str]] = [
    ("get_user_throw(session, user_id)", "user exists **and** `status == active`, else `Not authorized` — the AUTH_ANY gate"),
    ("get_optional_user(session, user_id)", "same but returns `None` instead of raising — optional-auth paths"),
    ("user_wants(session, user_id, action, prj_id)", "`APP_ADMINISTRATOR` bypasses; else `Action.READ`→project OPEN/PUBLIC or View/Annotate/Manage; `Action.ANNOTATE`→Annotate/Manage; `Action.ADMINISTRATE`→Manage"),
    ("user_wants_export(session, user_id, action, prj_id)", "export ladder: same shape, but the public shortcut is only `access == OPEN`"),
    ("user_wants_create_project(session, user_id)", "`Action.CREATE_PROJECT in get_allowed_actions(user)` — true for every active user"),
    ("user_can_add_taxonomy(session, user_id)", "`Action.CREATE_TAXON` — `APP_ADMINISTRATOR` or holder of `Manage` on ≥1 project"),
    ("user_has_role(session, user_id, role)", "`user.has_role(role)`; used with `Role.APP_ADMINISTRATOR`"),
    ("anonymous_wants(session, action, prj_id)", "only `Action.READ` on an `OPEN` project; anything else `Not authorized`"),
    ("get_allowed_actions(user)", "no raise; every active user gets `CREATE_PROJECT`; `+ADMINISTRATE_USERS` if users-admin; `+CREATE_TAXON` if manages a project; admin gets all"),
    ("grant(session, user, action, prj, extra)", "mutating — inserts a `ProjectPrivilege` (`Action.ADMINISTRATE`→`Manage`); not a check"),
]


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def run(repo_root: str, tsv_path: str, md_path: str) -> List[EntryPoint]:
    py_root = os.path.join(repo_root, "py")
    table = build_class_table(py_root)

    eps: List[EntryPoint] = []
    eps += collect_routes(os.path.join(py_root, "main.py"), "py/main.py", "rest", {"app", "app_router"})
    openid = os.path.join(py_root, "API_operations", "OpenID.py")
    if os.path.exists(openid):
        eps += collect_routes(
            openid, "py/API_operations/OpenID.py", "openid", {"router"}
        )
    eps.append(
        EntryPoint(
            kind="tus",
            operation_id="user_files_upload",
            http_method="POST/PATCH",
            path="/user_files/upload (TUS resumable upload)",
            tag="MyFiles",
            auth_dependency="get_current_user",
            throwers="",
            service_calls=[("UserFilesDirectory", "__init__")],
            docstring_lock="tus_auth uses Depends(get_current_user); upload lands in the caller's own dir",
            src="py/API_operations/BigFiles.py:145",
        )
    )
    eps += collect_job_actions(py_root, table)

    for ep in eps:
        classify(ep, table)
    # the TUS row: force AUTH_ANY + owner (upload is scoped to the caller's dir)
    for ep in eps:
        if ep.kind == "tus":
            ep.permission_class = "AUTH_ANY"
            ep.owner_check = True
            ep.flags = []

    eps.sort(key=lambda e: (e.kind, e.tag, e.operation_id))
    write_tsv(eps, tsv_path)
    write_md(eps, RIGHTS_METHODS, md_path)
    return eps


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Audit every entry point's permission class.")
    here = os.path.dirname(os.path.abspath(__file__))
    ap.add_argument("--repo-root", default=here)
    ap.add_argument("--tsv", default=os.path.join(here, "permissions_matrix.tsv"))
    ap.add_argument("--md", default=os.path.join(here, "PERMISSIONS.md"))
    ap.add_argument(
        "--check",
        action="store_true",
        help="exit 1 if any entry point is left unresolved",
    )
    args = ap.parse_args(argv)

    eps = run(args.repo_root, args.tsv, args.md)

    by_class: Dict[str, int] = {}
    for ep in eps:
        by_class[ep.permission_class] = by_class.get(ep.permission_class, 0) + 1
    print(f"{len(eps)} entry points ->")
    for name in PERM_ORDER:
        if by_class.get(name):
            print(f"  {name:<20} {by_class[name]}")
    print(f"wrote {args.tsv}")
    print(f"wrote {args.md}")

    unresolved = [e for e in eps if "unresolved" in e.flags]
    if unresolved:
        print(f"\n{len(unresolved)} unresolved:")
        for e in unresolved:
            print(f"  {e.operation_id:<32} {e.src}")
    if args.check and unresolved:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
