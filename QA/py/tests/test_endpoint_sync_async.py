# -*- coding: utf-8 -*-
"""
Guard the sync/async validity of the API endpoints.

FastAPI runs `def` handlers in a worker thread, so they may perform blocking
work. `async def` handlers run on the event loop, so they must only await, or
explicitly offload blocking work with ``asyncio.to_thread()`` /
``run_in_executor()``. Getting the marker wrong either wastes the threadpool
(sync handler doing nothing) or freezes the whole server (blocking work on the
event loop).

The checks below are intentionally conservative: they look for the obvious
blocking primitives and for synchronous service/DB usage directly in async
code. The few legitimate exceptions are listed in
``ALLOWED_BLOCKING_ASYNC`` with the reason.
"""
import ast
import inspect
import textwrap
from pathlib import Path
from typing import Iterator, List, Optional, Set, Tuple

from fastapi.routing import APIRoute

# Repository layout: QA/py/tests/test_endpoint_sync_async.py -> <repo>/py
PY_DIR = Path(__file__).resolve().parents[3] / "py"

# Async functions allowed to block the event loop, because they run before any
# request is served (or during shutdown).
ALLOWED_BLOCKING_ASYNC = {
    "lifespan",
}

# Calls that block the event loop when executed in an async function.
BLOCKING_NAMES = {
    "open",
    "input",
    "claim_upload",
    "release_claim",
    "destination_directory",
    "_new_status",
    "_upload_failure",
    "ensure_exists",
    "sweep_stale_unpacks",
}

# Module-qualified calls, e.g. shutil.move() or time.sleep().
BLOCKING_MODULE_ATTRS = {
    ("time", "sleep"),
    ("shutil", "move"),
    ("shutil", "copy"),
    ("shutil", "copyfile"),
    ("shutil", "copytree"),
    ("shutil", "rmtree"),
    ("shutil", "make_archive"),
    ("os", "link"),
    ("os", "unlink"),
    ("os", "remove"),
    ("os", "rename"),
    ("os", "replace"),
    ("os", "makedirs"),
    ("os", "mkdir"),
    ("os", "open"),
    ("os", "system"),
    ("os", "walk"),
    ("os", "listdir"),
    ("os", "scandir"),
    ("os", "stat"),
    ("subprocess", "run"),
    ("subprocess", "call"),
    ("subprocess", "Popen"),
    ("subprocess", "check_output"),
    ("requests", "get"),
    ("requests", "post"),
    ("requests", "put"),
    ("requests", "delete"),
    ("requests", "request"),
    ("Path", "read_text"),
    ("Path", "read_bytes"),
    ("Path", "write_text"),
    ("Path", "write_bytes"),
    ("Path", "mkdir"),
    ("Path", "unlink"),
    ("Path", "rename"),
    ("Path", "iterdir"),
    ("Path", "glob"),
    ("Path", "rglob"),
    ("Path", "open"),
    ("Path", "touch"),
    ("Path", "chmod"),
}

# Method names which are blocking whatever the receiver is (file, DB session...).
BLOCKING_METHODS = {
    "dispatch_unpack",
    "is_compressed",
    "execute",
    "commit",
    "rollback",
    "scalars",
    "scalar",
    "write",
    "writelines",
    "mkdir",
    "unlink",
    "iterdir",
    "glob",
    "rglob",
    "read_text",
    "read_bytes",
    "write_text",
    "write_bytes",
    "touch",
    "chmod",
}


def _iter_api_routes(routes) -> Iterator[APIRoute]:
    """Yield APIRoute objects, descending into routers included by FastAPI."""
    for route in routes:
        if isinstance(route, APIRoute):
            yield route
            continue
        # FastAPI 0.138+ wraps included routers in _IncludedRouter; older
        # versions put the sub-routes directly in app.routes.
        included = getattr(route, "original_router", None)
        if included is not None:
            yield from _iter_api_routes(included.routes)
            continue
        nested = getattr(route, "routes", None)
        if nested:
            yield from _iter_api_routes(nested)


def _has_await(func) -> bool:
    """Whether the function body contains an await (best effort)."""
    try:
        source = textwrap.dedent(inspect.getsource(func))
        tree = ast.parse(source)
    except (OSError, TypeError, IndentationError, SyntaxError):
        # Not inspectable (e.g. C function); do not fail the check.
        return True
    return any(isinstance(node, ast.Await) for node in ast.walk(tree))


def _call_base(node: ast.AST) -> Optional[str]:
    """Return the simple name at the base of an attribute chain."""
    while isinstance(node, ast.Attribute):
        node = node.value
    return node.id if isinstance(node, ast.Name) else None


def _blocking_target(func: ast.AST) -> Optional[str]:
    """Describe a blocking call target, or None if it is not blocklisted."""
    if isinstance(func, ast.Name):
        return func.id if func.id in BLOCKING_NAMES else None
    if isinstance(func, ast.Attribute):
        base = _call_base(func.value)
        if (base, func.attr) in BLOCKING_MODULE_ATTRS:
            return f"{base}.{func.attr}"
        if func.attr in BLOCKING_METHODS:
            return f"{base + '.' if base else ''}{func.attr}"
    return None


def _is_offload_call(node: ast.Call) -> bool:
    """asyncio.to_thread()/loop.run_in_executor()/anyio.run_sync() arguments."""
    func = node.func
    return isinstance(func, ast.Attribute) and func.attr in {
        "to_thread",
        "run_in_executor",
        "run_sync",
    }


class _BlockingCallVisitor(ast.NodeVisitor):
    """
    Collect blocking calls and synchronous Service() usages in a function body.

    Awaited calls are async by definition, so they are not blocking; their
    arguments still execute on the event loop and are checked. Calls made
    inside an offload helper (to_thread/run_in_executor) run in a worker
    thread and are ignored.
    """

    def __init__(self) -> None:
        self.calls: List[Tuple[int, str]] = []
        self.services: List[Tuple[int, str]] = []
        self._offload_depth = 0

    def visit_Await(self, node: ast.Await) -> None:
        if isinstance(node.value, ast.Call):
            self.visit(node.value.func)
            for arg in node.value.args:
                self.visit(arg)
            for keyword in node.value.keywords:
                self.visit(keyword.value)
        else:
            self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        if self._offload_depth:
            return
        if _is_offload_call(node):
            self._offload_depth += 1
            try:
                self.generic_visit(node)
            finally:
                self._offload_depth -= 1
            return
        target = _blocking_target(node.func)
        if target is not None:
            self.calls.append((node.lineno, target))
        self.generic_visit(node)

    def visit_With(self, node: ast.With) -> None:
        for item in node.items:
            expr = item.context_expr
            if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name):
                if expr.func.id.endswith("Service"):
                    self.services.append((node.lineno, expr.func.id))
        self.generic_visit(node)

    # Nested definitions have their own execution context; do not attribute
    # their blocking calls to the async function containing them.
    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        pass

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        pass

    def visit_Lambda(self, node: ast.Lambda) -> None:
        pass


def _async_violations(path: Path, tree: ast.AST) -> Tuple[List[str], int]:
    """Blocking work done directly by async functions in this module."""
    problems: List[str] = []
    checked = 0
    for node in ast.walk(tree):
        if not isinstance(node, ast.AsyncFunctionDef):
            continue
        checked += 1
        if node.name in ALLOWED_BLOCKING_ASYNC:
            continue
        visitor = _BlockingCallVisitor()
        for statement in node.body:
            visitor.visit(statement)
        if visitor.calls:
            details = ", ".join(f"line {line}: {name}" for line, name in visitor.calls)
            problems.append(
                f"{path.name}:{node.lineno} async def {node.name}() does blocking "
                f"work on the event loop: {details}"
            )
        if visitor.services:
            details = ", ".join(
                f"line {line}: {name}" for line, name in visitor.services
            )
            problems.append(
                f"{path.name}:{node.lineno} async def {node.name}() uses a "
                f"synchronous service on the event loop: {details}"
            )
    return problems, checked


def test_async_code_does_not_block_the_event_loop() -> None:
    problems: List[str] = []
    checked = 0
    for path in sorted(PY_DIR.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError as e:  # pragma: no cover - would break the app too
            problems.append(f"{path}: cannot parse: {e}")
            continue
        file_problems, file_checked = _async_violations(path, tree)
        problems.extend(file_problems)
        checked += file_checked

    assert checked > 0, f"No async function found under {PY_DIR}, check discovery"
    assert not problems, (
        "Blocking work found in async code. Move it to a sync handler or wrap "
        "it in asyncio.to_thread():\n" + "\n".join(problems)
    )


def test_route_handlers_have_valid_sync_async_markers(fastapi) -> None:
    from main import app

    routes = list(_iter_api_routes(app.routes))
    assert routes, "No API route found"

    problems: List[str] = []
    checked: Set[object] = set()
    for route in routes:
        endpoint = route.endpoint
        if endpoint in checked:
            # Same handler exposed with and without the /api prefix.
            continue
        checked.add(endpoint)

        if not inspect.isfunction(endpoint):
            problems.append(f"{route.path}: endpoint is not a plain function")
            continue
        if inspect.isgeneratorfunction(endpoint):
            problems.append(f"{route.path}: endpoint is a generator function")

        is_async = inspect.iscoroutinefunction(endpoint)
        if is_async:
            # Third-party TUS handlers are async closures; only check our code.
            if not endpoint.__module__.startswith("tuspyserver") and not _has_await(
                endpoint
            ):
                problems.append(
                    f"{route.path}: async handler {endpoint.__name__}() has no "
                    f"await, declare it as a plain def instead"
                )

    assert not problems, "Invalid sync/async endpoint declarations:\n" + "\n".join(
        problems
    )
    assert len(checked) > 100, (
        f"Only {len(checked)} endpoints were checked, route discovery is broken"
    )
