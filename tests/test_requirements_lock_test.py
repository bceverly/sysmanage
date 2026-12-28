# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""requirements-lock-test.txt: what CI installs to test, hash-pinned.

CI installed requirements.txt with a plain ``pip install -r`` (no hashes:
Scorecard Pinned-Dependencies, 2026-12-28).  It now installs
requirements-lock-test.txt with --require-hashes: a lock derived
(scripts/requirements_lock.py derive) from every line of requirements.txt,
the test toolchain pins of constraints-test.txt and complexipy from
requirements-dev.txt, at requirements-lock.txt's versions where the runtime
lock pins a project.  ``requirements_lock.py check`` fails when
requirements-lock.txt moves; this fails when requirements.txt,
constraints-test.txt or requirements-dev.txt moves and the derive line was
not remade (`make lock-requirements` remakes it from the line, so a new
requirement needs a new --require there first).
"""

import importlib.util
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEST_LOCK = ROOT / "requirements-lock-test.txt"
_SPEC = importlib.util.spec_from_file_location(
    "requirements_lock_for_test_lock", ROOT / "scripts" / "requirements_lock.py"
)
lock = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(lock)


def _spec():
    text = TEST_LOCK.read_text(encoding="utf-8")
    return lock.parse_spec(lock.recorded_digest(text, lock.DERIVE_LINE))


def _lines(name):
    found = []
    for line in (ROOT / name).read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            found.append(re.sub(r"\s+", " ", line))
    return found


def test_every_requirements_line_is_in_the_derive_line():
    required = set(_spec()["require"])
    missing = [line for line in _lines("requirements.txt") if line not in required]
    assert not missing, (
        "requirements.txt lines missing from requirements-lock-test.txt's derive"
        " line (add each as --require and run make lock-requirements):\n  "
        + "\n  ".join(missing)
    )


def test_the_test_toolchain_pins_are_in_the_derive_line():
    required = set(_spec()["require"])
    wanted = []
    for line in _lines("constraints-test.txt"):
        pin, _, marker = line.partition(";")
        # The lock is for Python 3.11+: the older legs' pins do not apply.
        if "<" in marker or '== "3.10"' in marker:
            continue
        wanted.append(pin.strip())
    wanted += [r for r in _lines("requirements-dev.txt") if r.startswith("complexipy")]
    missing = [pin for pin in wanted if pin not in required]
    assert not missing, (
        "pins missing from requirements-lock-test.txt's derive line (constraints-"
        "test.txt / requirements-dev.txt; run make lock-requirements):\n  "
        + "\n  ".join(missing)
    )


def test_the_lock_follows_requirements_lock_and_python_3_11():
    spec = _spec()
    assert spec["python"] == "3.11"
    assert not spec["standalone"]
    text = TEST_LOCK.read_text(encoding="utf-8")
    assert not lock.check_derived(TEST_LOCK, lock.LOCK.read_text(encoding="utf-8"))
    assert "pytest==" in text and "--hash=sha256:" in text


def test_ci_installs_the_test_lock_with_hashes():
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    unhashed = re.findall(r"pip3? install [^\n]*-r requirements[\w-]*\.txt", workflow)
    unhashed = [line for line in unhashed if "--require-hashes" not in line]
    assert not unhashed, "ci.yml installs unhashed requirements:\n  " + "\n  ".join(
        unhashed
    )
    assert "--require-hashes -c constraints-test.txt -r requirements-lock-test.txt" in (
        workflow
    )
