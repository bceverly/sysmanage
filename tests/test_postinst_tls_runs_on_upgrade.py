# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The generated TLS preflight (agent mTLS + post-quantum nginx snippets)
runs on EVERY install and upgrade, on every platform.

Production, 2026-12-11: upgrading the Ubuntu package to 3.16.0.5 wrote no
agent-mtls-tls-group.conf, so nginx reported no key exchange.  The Debian
postinst had the block inside the fresh-install branch of
``if [ -n "$2" ]`` (an upgrade's previous version), so no upgrade ran it.
"""

import re
from pathlib import Path

import pytest

INSTALLER = Path(__file__).resolve().parents[1] / "installer"
PREFLIGHT = "# BEGIN GENERATED TLS PREFLIGHT"
# Conditions that split a fresh install from an upgrade.
FRESH_OR_UPGRADE = (
    re.compile(r'\[ -n "\$2" \]'),
    re.compile(r'\[ -z "\$2" \]'),
    re.compile(r'\[ "\$1" = "?1"? \]'),
    re.compile(r'\[ "\$1" -eq 1 \]'),
)


def _scripts():
    return sorted(
        p
        for p in INSTALLER.rglob("*")
        if p.is_file() and PREFLIGHT in p.read_text(encoding="utf-8", errors="replace")
    )


def _enclosing(path: Path):
    """The ``if`` / ``case`` lines open where the preflight begins."""
    stack = []
    for line in path.read_text(encoding="utf-8", errors="replace").split("\n"):
        text = line.strip()
        if text.startswith("#"):
            if text.startswith(PREFLIGHT):
                return stack
            continue
        bare = re.sub(r"'[^']*'|\"[^\"]*\"", "", text)
        for token in re.split(r"[;\s]+", bare):
            if token in ("if", "case"):
                stack.append(text)
            elif token in ("fi", "esac") and stack:
                stack.pop()
    raise AssertionError(f"{path}: no preflight block")


def test_every_preflight_script_is_found():
    names = {p.name for p in _scripts()}
    assert "postinst" in names and len(names) >= 5


@pytest.mark.parametrize(
    "path", _scripts(), ids=lambda p: str(p.relative_to(INSTALLER))
)
def test_the_preflight_is_not_limited_to_fresh_installs(path):
    for opened in _enclosing(path):
        assert not any(rx.search(opened) for rx in FRESH_OR_UPGRADE), (
            f"{path}: the TLS preflight sits inside `{opened}`, so it does not run "
            "on every install and upgrade"
        )
