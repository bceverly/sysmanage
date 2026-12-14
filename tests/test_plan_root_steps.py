# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""No plan the open-source server builds runs a narrowed program as root
from inside a shell (ROADMAP 28.24).

The agent's sudoers files no longer grant systemd-run, find, sed, rsync,
curl, chmod, chown, install, mv or useradd: each was a way for the agent's
account to become root.  A plan step that runs one of them as root still
works when it is a step of its own -- ``["sudo", "rsync", ...]`` or
``{"argv": ["sed", ...], "sudo": True}`` -- because the agent hands it to its
root helper, which runs it only as the server signed it.  Inside a shell
(``sh -c "... sudo -n rsync ..."``) it has no rule left and fails, so this
sweep reads every server module's string constants (docstrings aside) and
fails on one.
"""

import ast
import re
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parent.parent / "backend"
NARROWED = ("systemd-run", "find", "sed", "rsync", "curl", "chmod", "chown",
            "install", "mv", "useradd")  # fmt: skip
_UNDER_ROOT = re.compile(
    r"(?<![\w-])(?:sudo|doas)\s+(?:-n\s+)?(?:\S*/)?("
    + "|".join(NARROWED)
    + r")(?![\w.-])"
)
SOURCES = sorted(
    p
    for p in BACKEND.rglob("*.py")
    if "tests" not in p.parts
    and "alembic" not in p.parts
    and "__pycache__" not in p.parts
)


def _docstrings(tree):
    """The ids of every docstring node (module, class, function)."""
    found = set()
    for node in ast.walk(tree):
        if isinstance(
            node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr):
                value = body[0].value
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    found.add(id(value))
    return found


def shell_root_uses(source):
    """``(line, program)`` of each string constant that runs a narrowed
    program through sudo or doas."""
    tree = ast.parse(source)
    skip = _docstrings(tree)
    hits = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in skip
        ):
            for match in _UNDER_ROOT.finditer(node.value):
                hits.append((node.lineno, match.group(1)))
    return hits


def test_the_sweep_is_not_blind():
    assert len(SOURCES) > 100
    assert any(p.name == "airgap_tools.py" for p in SOURCES)


@pytest.mark.parametrize("bad", [
    'argv = ["sh", "-c", "mkdir -p /x && sudo -n rsync -a /a /b"]',
    'script = "t=$(mktemp -d); sudo -n install -m 0644 \\"$t/k\\" /etc/k"',
    'line = "doas /usr/bin/sed -i s/a/b/ /etc/x"',
    'cmd = "sudo systemd-run --scope -- apt-mirror"',
])  # fmt: skip
def test_the_sweep_catches_a_narrowed_program_inside_a_shell(bad):
    assert shell_root_uses(bad)


@pytest.mark.parametrize("fine", [
    'argv = ["sudo", "rsync", "-a", "/a/", "/b/"]',
    'step = {"argv": ["sed", "-i", "s/a/b/", "/etc/x"], "sudo": True}',
    'def f():\n    """Each package is fetched with ``sudo curl``."""\n',
    'text = "sudo -n mkdir -p /x; sudo -n systemctl restart a"',
    'note = "pseudo installer"',
])  # fmt: skip
def test_the_sweep_passes_top_level_steps_and_prose(fine):
    assert not shell_root_uses(fine)


@pytest.mark.parametrize("path", SOURCES, ids=lambda p: str(p.relative_to(BACKEND)))
def test_no_plan_runs_a_narrowed_program_as_root_inside_a_shell(path):
    hits = shell_root_uses(path.read_text(encoding="utf-8"))
    assert not hits, (
        f"{path.relative_to(BACKEND)} runs {hits} through sudo inside a string. The "
        "agent's sudoers no longer grant these programs: make the root command a "
        'step of its own (["sudo", <program>, ...] or "sudo": True), which the '
        "agent's root helper runs exactly as the server signed it."
    )
