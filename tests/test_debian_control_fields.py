# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Every debian/control stanza names each field once.

dpkg-buildpackage refuses a stanza with a field twice ("syntax error in
debian/control at line 44: duplicate field Suggests found"), and it runs
only in the release: on 2026-12-16 an edit added a second Suggests to the
server package and the .deb build failed after every test had passed.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SKIP = {"node_modules", ".venv", ".git", "build", "dist"}
FIELD = re.compile(r"^([A-Za-z][A-Za-z0-9-]*):")


def _control_files():
    return sorted(
        p
        for p in ROOT.rglob("debian/control")
        if not SKIP.intersection(p.relative_to(ROOT).parts)
    )


def _duplicates(text):
    """(line, field) for each field a stanza already had (case-insensitive,
    as dpkg compares them); comments and continuation lines are skipped."""
    found, seen = [], set()
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            seen = set()  # a blank line ends the stanza
            continue
        match = FIELD.match(line)
        if not match:
            continue
        name = match.group(1).lower()
        if name in seen:
            found.append((number, match.group(1)))
        seen.add(name)
    return found


def test_there_is_a_control_file():
    assert _control_files(), "no debian/control found: did the packaging move?"


@pytest.mark.parametrize(
    "path", _control_files(), ids=lambda p: str(p.relative_to(ROOT))
)
def test_no_stanza_repeats_a_field(path):
    dups = _duplicates(path.read_text(encoding="utf-8"))
    assert not dups, f"{path.relative_to(ROOT)}: repeated fields {dups}"


def test_the_check_catches_a_repeat():
    assert _duplicates("Package: a\nSuggests: x\nsuggests: y\n") == [(3, "suggests")]
    assert not _duplicates("Package: a\nSuggests: x\n\nPackage: b\nSuggests: y\n")
