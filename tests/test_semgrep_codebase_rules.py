# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The codebase's own semgrep rules (.semgrep/codebase.yml, ROADMAP 28.7)
flag what they exist for and nothing they should not: semgrep's own rule
tests (``# ruleid:`` / ``# ok:`` lines in .semgrep/tests/codebase.py), and a
router that authenticates through its own dependencies raising nothing."""

import json
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RULES = ROOT / ".semgrep" / "codebase.yml"
CASES = ROOT / ".semgrep" / "tests"


def _semgrep():
    for candidate in (
        ROOT / ".venv-semgrep" / "bin" / "semgrep",
        ROOT / ".venv" / "bin" / "semgrep",
    ):
        if candidate.exists():
            return str(candidate)
    return shutil.which("semgrep")


pytestmark = pytest.mark.skipif(_semgrep() is None, reason="semgrep is not installed")


def test_every_rule_flags_its_cases_and_spares_the_safe_ones():
    done = subprocess.run(  # nosec B603
        [_semgrep(), "--test", "--metrics=off", "--config", str(RULES), str(CASES / "codebase.py")],
        capture_output=True, text=True, timeout=600, check=False,
    )  # fmt: skip
    assert done.returncode == 0, done.stdout + done.stderr
    assert "All tests passed" in done.stdout + done.stderr


def test_a_router_with_its_own_auth_dependency_raises_nothing():
    done = subprocess.run(  # nosec B603
        [_semgrep(), "scan", "--metrics=off", "--novcs", "--no-git-ignore", "--disable-version-check",
         "--json", "--config", str(RULES), str(CASES / "codebase_router.py")],
        capture_output=True, text=True, timeout=600, check=False,
    )  # fmt: skip
    assert json.loads(done.stdout)["results"] == []
