# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""No exception text in stored status and error fields (CWE-209).

The response guard (test_no_exception_text_in_responses.py) reads
``backend/api``.  Background work stores its outcome instead: a mirror's
``last_sync_error`` held ``str(exc)`` from the sync tick and the UI showed
it, untranslated and with whatever the library put in it (2026-12-17).
So every stored message is a fixed English msgid marked ``N_()``,
translated when it is read (``backend.i18n.stored_message``), and the
exception goes to the log.

This scan reads every backend module outside ``backend/api`` and fails on
exception text written to a model attribute named like an error, message
or reason, or passed as such an argument.  A host's own output is data and
is not exception text, so it never counts.  Our own refusals, written for
the person reading them, are listed with the reason in
``tests/exception-text-stored-allow.txt``.
"""

import ast
import importlib.util
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
BACKEND = REPO / "backend"
ALLOW_FILE = REPO / "tests" / "exception-text-stored-allow.txt"


def _response_guard():
    path = REPO / "tests" / "test_no_exception_text_in_responses.py"
    spec = importlib.util.spec_from_file_location("_response_guard", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_GUARD = _response_guard()
STORED_FIELD = re.compile(r"(error|message|reason|detail|failure)", re.I)
STORED_KEYWORDS = _GUARD.SINK_KEYWORDS | {
    "error_message",
    "last_error",
    "error_detail",
    "status_reason",
    "state_message",
    "last_sync_error",
    "error_output",
    "publish_error",
    "apply_error",
    "removal_message",
    "end_reason",
    "hold_reason",
}


class _StoredScanner(_GUARD._Scanner):  # pylint: disable=protected-access
    """The response scanner, plus attribute writes and stored keywords."""

    def visit_Assign(self, node):  # pylint: disable=invalid-name
        for target in node.targets:
            if (
                isinstance(target, ast.Attribute)
                and STORED_FIELD.search(target.attr)
                and self._carries(node.value)  # pylint: disable=protected-access
            ):
                self._report(node, node.value)  # pylint: disable=protected-access
        super().visit_Assign(node)

    def visit_Call(self, node):  # pylint: disable=invalid-name
        if not _GUARD._is_logging_call(node):  # pylint: disable=protected-access
            for keyword in node.keywords:
                if (
                    keyword.arg in STORED_KEYWORDS - _GUARD.SINK_KEYWORDS
                    and self._carries(keyword.value)  # pylint: disable=protected-access
                ):
                    self._report(
                        node, keyword.value
                    )  # pylint: disable=protected-access
        super().visit_Call(node)


def _allowed():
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


def _leaks():
    allowed = _allowed()
    used = set()
    found = []
    for path in sorted(BACKEND.rglob("*.py")):
        rel = path.relative_to(REPO).as_posix()
        if rel.startswith(("backend/api/", "backend/tests/")):
            continue
        scanner = _StoredScanner()
        scanner.visit(ast.parse(path.read_text("utf-8"), filename=rel))
        for line, function, expression in scanner.found:
            key = (rel, function, expression)
            if key in allowed:
                used.add(key)
                continue
            found.append(f"{rel}:{line} in {function}(): {expression}")
    return found, set(allowed) - used


def test_no_exception_text_is_stored():
    found, _unused = _leaks()
    assert not found, (
        "Exception text is stored where the UI or API shows it.  Store a fixed "
        "message marked N_() instead, log the exception, and translate the "
        "field where it is read (backend.i18n.stored_message).  If it is our "
        f"own refusal written for the reader, list it in {ALLOW_FILE.name}:\n  "
        + "\n  ".join(found)
    )


def test_every_allowed_site_still_exists():
    _found, unused = _leaks()
    assert not unused, (
        f"{ALLOW_FILE.name} lists sites that no longer exist; remove them:\n  "
        + "\n  ".join(" | ".join(key) for key in sorted(unused))
    )


def test_the_scan_sees_a_stored_exception():
    source = (
        "def tick(row):\n"
        "    try:\n"
        "        run()\n"
        "    except Exception as exc:\n"
        "        row.last_sync_error = str(exc)\n"
        "        mark(row, error_message=f'failed: {exc}')\n"
    )
    scanner = _StoredScanner()
    scanner.visit(ast.parse(source))
    assert [found[2] for found in scanner.found] == ["str(exc)", "f'failed: {exc}'"]
