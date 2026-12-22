# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Every pip install in the Linux installers is hash-pinned (ROADMAP 28.28).

OpenSSF Scorecard (Pinned-Dependencies) flags any ``pip install`` without
--require-hashes: the deb postinst's riscv64 / ppc64el / s390x branch used to
install requirements-prod.txt unpinned from the wheels CI built for those
processors (alert 2835).  Those packages now install from
requirements-lock-wheels.txt, which debian/rules derives from the lock
(requirements_lock.py local-lock), and the wheel build itself works from the
lock.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

INSTALLERS = [
    "installer/ubuntu/debian/postinst",
    "installer/ubuntu/debian/rules",
    "installer/centos/sysmanage.spec",
    "installer/opensuse/sysmanage.spec",
    "installer/snap/snapcraft.yaml",
    ".github/workflows/riscv64-wheels.yml",
]

_PIP_INSTALL = re.compile(r"\bpip3?\s+install\b")


def _commands(text):
    """Shell command lines with their backslash continuations joined, comments
    dropped."""
    joined = re.sub(r"\\\n\s*", " ", text)
    for line in joined.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            yield stripped


def _read(name):
    return (ROOT / name).read_text(encoding="utf-8")


@pytest.mark.parametrize("name", INSTALLERS)
def test_every_pip_install_requires_hashes(name):
    unpinned = [
        line
        for line in _commands(_read(name))
        if _PIP_INSTALL.search(line) and "--require-hashes" not in line
    ]
    assert not unpinned, f"{name}: pip install without --require-hashes: {unpinned}"


@pytest.mark.parametrize("name", INSTALLERS)
def test_no_installer_installs_the_floor_list(name):
    for line in _commands(_read(name)):
        if _PIP_INSTALL.search(line) or " pip wheel " in f" {line} ":
            assert "requirements-prod.txt" not in line, f"{name}: {line}"


def test_the_deb_installs_its_wheels_from_the_derived_lock():
    rules = _read("installer/ubuntu/debian/rules")
    assert "requirements_lock.py local-lock $(WHEEL_ARCH)-wheels" in rules
    assert "opt/sysmanage/requirements-lock-wheels.txt requirements-lock.txt" in rules
    postinst = _read("installer/ubuntu/debian/postinst")
    assert (
        "scripts/requirements_lock.py verify wheels requirements-lock-wheels.txt"
        in postinst
    )
    assert (
        "--require-hashes --no-index --find-links /opt/sysmanage/wheels"
        " -r requirements-lock-wheels.txt" in postinst
    )
    assert "$WHEELS" not in postinst


def test_the_pinned_pip_lock_ships_where_it_is_used():
    assert "requirements-lock-pip.txt opt/sysmanage/" in _read(
        "installer/ubuntu/debian/install"
    )
    spec = _read("installer/centos/sysmanage.spec")
    assert "install -m 644 requirements-lock-pip.txt" in spec
    workflow = _read(".github/workflows/build-and-release.yml")
    # Both the OBS and the COPR source tarballs carry the locks the specs read.
    assert (
        workflow.count(
            'cp "$WORKSPACE"/requirements-lock.txt "$WORKSPACE"/requirements-lock-pip.txt'
        )
        == 2
    )


def test_the_wheel_build_works_from_the_lock():
    workflow = _read(".github/workflows/riscv64-wheels.yml")
    assert "local-lock --prefer-local" in workflow
    assert "--require-hashes" in workflow
    assert "-r /tmp/build-lock.txt" in workflow
    assert "hashFiles('requirements-lock.txt'" in workflow
