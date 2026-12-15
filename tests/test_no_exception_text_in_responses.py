# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""No exception text in API responses (CWE-209).

An exception from a library, the database, the operating system or the
network says things the person reading the response should not see (host
names, paths, SQL, credentials in a connection string) and is never
translated.  So every error a route answers with is a fixed, translated
message, and the exception goes to the server log (``logger.exception``).

This scan reads every module under ``backend/api`` and fails on exception
text reaching a response:

* an ``HTTPException`` (or ``JSONResponse`` / ``ErrorMessage``) built from
  the exception (``str(e)``, ``"%s" % e``, ``f"{e}"``, ``.format(e)``, ``e``);
* a dict built in an ``except`` block from the exception (a response body,
  a per-host result, a message handler's error reply);
* a ``message=`` / ``detail=`` / ``error=`` / ``reason=`` argument built from
  it in an ``except`` block (a response model, a websocket close reason).

A few exceptions are ours, raised with a message already written for the
person reading it (an engine's refusal, our own translated ``ValueError``):
passing those through is right.  Each such site is listed, with the reason,
in ``tests/exception-text-allow.txt``.  ``exc.code`` / ``exc.status`` are
fixed values and never count.
"""

import ast
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
API = REPO / "backend" / "api"
ALLOW_FILE = REPO / "tests" / "exception-text-allow.txt"

# Calls whose every argument reaches the client.
SINK_CALLS = {"HTTPException", "JSONResponse", "ErrorMessage"}
# Keyword arguments that carry text to the client.
SINK_KEYWORDS = {"detail", "message", "error", "reason", "error_message"}
# Attributes of an exception that are fixed values, not its text.
SAFE_ATTRS = {"code", "status", "status_code", "kind", "http_status"}
# A parameter annotated with one of these is an exception too.
EXCEPTION_ANNOTATION = re.compile(r"(Error|Exception|Refused|Refusal|Failed|Failure)$")
LOGGERS = {"logger", "logging", "log", "debug_logger", "_logger", "LOGGER"}


def _allowed():
    """``(path, function, expression)`` -> reason, from the allow file."""
    allowed = {}
    for number, line in enumerate(ALLOW_FILE.read_text("utf-8").splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        parts = [part.strip() for part in line.split("|")]
        assert len(parts) == 4 and all(parts), (
            f"{ALLOW_FILE.name}:{number}: expected "
            "'path | function | expression | reason'"
        )
        allowed[tuple(parts[:3])] = parts[3]
    return allowed


def _is_logging_call(node):
    func = node.func
    if not isinstance(func, ast.Attribute):
        return False
    owner = func.value
    if isinstance(owner, ast.Call):  # logging.getLogger(__name__).warning(...)
        return _is_logging_call(owner) or (
            isinstance(owner.func, ast.Attribute) and owner.func.attr == "getLogger"
        )
    return isinstance(owner, ast.Name) and owner.id in LOGGERS


def _call_name(node):
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


class _Scanner(ast.NodeVisitor):
    """Collects ``(line, function, expression)`` for each leak."""

    def __init__(self):
        self.found = []
        self.function = "<module>"
        self.tainted = set()
        self.covered = set()  # nodes inside an expression already reported

    # -- scopes --------------------------------------------------------------

    def visit_FunctionDef(self, node):  # pylint: disable=invalid-name
        outer = (self.function, self.tainted)
        self.function = node.name
        self.tainted = set()
        for arg in node.args.args + node.args.kwonlyargs:
            annotation = ast.unparse(arg.annotation) if arg.annotation else ""
            if EXCEPTION_ANNOTATION.search(annotation):
                self.tainted.add(arg.arg)
        self.generic_visit(node)
        self.function, self.tainted = outer

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ExceptHandler(self, node):  # pylint: disable=invalid-name
        if not node.name:
            self.generic_visit(node)
            return
        outer = set(self.tainted)
        self.tainted.add(node.name)
        self.generic_visit(node)
        self.tainted = outer

    # -- taint ---------------------------------------------------------------

    def _carries(self, expr):
        """True when ``expr`` holds a tainted name's text."""
        if expr is None or not self.tainted:
            return False
        safe = set()
        for node in ast.walk(expr):
            if isinstance(node, ast.Attribute) and node.attr in SAFE_ATTRS:
                safe.add(id(node.value))
            if isinstance(node, ast.Call) and _is_logging_call(node):
                safe.update(id(inner) for inner in ast.walk(node))
        return any(
            isinstance(node, ast.Name)
            and node.id in self.tainted
            and id(node) not in safe
            for node in ast.walk(expr)
        )

    def visit_Assign(self, node):  # pylint: disable=invalid-name
        if self._carries(node.value):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    self.tainted.add(target.id)
        self.generic_visit(node)

    # -- sinks ---------------------------------------------------------------

    def _report(self, node, expr):
        self.found.append((node.lineno, self.function, ast.unparse(expr)))
        self.covered.update(id(inner) for inner in ast.walk(expr))

    def visit_Call(self, node):  # pylint: disable=invalid-name
        if _is_logging_call(node):
            return
        if _call_name(node) in SINK_CALLS:
            for arg in node.args:
                if self._carries(arg):
                    self._report(node, arg)
        for keyword in node.keywords:
            if keyword.arg in SINK_KEYWORDS and self._carries(keyword.value):
                self._report(node, keyword.value)
        self.generic_visit(node)

    def visit_Dict(self, node):  # pylint: disable=invalid-name
        if id(node) in self.covered:
            self.generic_visit(node)
            return
        for value in node.values:
            if self._carries(value) and not isinstance(value, ast.Dict):
                self._report(node, value)
        self.generic_visit(node)


def _leaks():
    allowed = _allowed()
    used = set()
    found = []
    for path in sorted(API.rglob("*.py")):
        rel = path.relative_to(REPO).as_posix()
        scanner = _Scanner()
        scanner.visit(ast.parse(path.read_text("utf-8"), filename=rel))
        for line, function, expression in scanner.found:
            key = (rel, function, expression)
            if key in allowed:
                used.add(key)
                continue
            found.append(f"{rel}:{line} in {function}(): {expression}")
    return found, set(allowed) - used


def test_no_exception_text_reaches_a_response():
    found, _stale = _leaks()
    assert not found, (
        "Exception text reaches an API response (CWE-209).  Log the exception "
        "with logger.exception(...) and answer with a fixed, translated "
        "message instead.  If the exception is one of ours, raised with a "
        "message written for the reader, add it to "
        f"{ALLOW_FILE.relative_to(REPO)} with the reason:\n  " + "\n  ".join(found)
    )


def test_every_allowed_site_still_exists():
    _found, stale = _leaks()
    assert not stale, (
        f"These entries in {ALLOW_FILE.relative_to(REPO)} match nothing any more; "
        "remove them:\n  " + "\n  ".join(" | ".join(key) for key in sorted(stale))
    )


def test_the_scan_sees_each_kind_of_leak():
    """The scan itself: each pattern is caught, the safe forms are not."""
    source = """
def route(db):
    try:
        work()
    except Exception as e:
        logger.exception("failed: %s", e)
        raise HTTPException(status_code=500, detail=_("Failed: %s") % str(e))
def body():
    try:
        work()
    except Exception as exc:
        text = f"{exc}"
        return {"error": text}
def model():
    try:
        work()
    except Exception as err:
        return Reply(message=_("Failed: {}").format(err))
def fine():
    try:
        work()
    except EngineError as exc:
        raise HTTPException(status_code=400, detail={"code": exc.code})
def helper(error: OffsiteRefused):
    return HTTPException(status_code=error.status, detail=str(error))
"""
    scanner = _Scanner()
    scanner.visit(ast.parse(source))
    functions = [function for _line, function, _expr in scanner.found]
    assert functions == ["route", "body", "model", "helper"]
