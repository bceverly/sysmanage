# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Tests for scripts/sync_cross_tooling.py: the BSD cross-build tooling is
the same file in sysmanage (master) and sysmanage-agent (copy)."""

import importlib.util
import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / "scripts"


def _load(name):
    """Import one script from scripts/ by path."""
    sys.path.insert(0, str(SCRIPTS))
    try:
        spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(SCRIPTS))


sync = _load("sync_cross_tooling")


@pytest.fixture(name="repos")
def _repos(tmp_path, monkeypatch):
    """A master and a copy, laid out as sibling checkouts."""
    master = tmp_path / "sysmanage"
    copy = tmp_path / "sysmanage-agent"
    for rel in sync.SHARED + ["installer/cross/lib.sh", "installer/cross/targets"]:
        for root in (master, copy):
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(f"# {rel}\n", encoding="utf-8")
    monkeypatch.setattr(sync, "ROOT", master)
    monkeypatch.setattr(sync, "SIBLINGS", tmp_path)
    return master, copy


def test_the_directory_is_covered_whole():
    files = sync.shared_files(REPO)
    for name in ("lib.sh", "targets", "targets.py", "toolchain.sh", "build-sudo.sh"):
        assert f"installer/cross/{name}" in files
    assert not [f for f in files if "__pycache__" in f or f.endswith(".pyc")]
    for rel in sync.SHARED:
        assert (REPO / rel).is_file(), rel


def test_a_new_master_file_is_covered_without_editing_the_script(repos):
    master, copy = repos
    (master / "installer/cross/build-new.sh").write_text("new\n", encoding="utf-8")
    assert sync.main(["--check"]) == 1
    assert sync.main([]) == 0
    assert (copy / "installer/cross/build-new.sh").read_text(
        encoding="utf-8"
    ) == "new\n"
    assert sync.main(["--check"]) == 0


def test_drift_fails_the_check_and_rewrite_restores_bytes_and_mode(repos, capsys):
    master, copy = repos
    script = master / "installer/cross/lib.sh"
    script.write_bytes(b"#!/bin/sh\n# AGPL header too\necho master\n")
    # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions -- a test script that must be executable; codeql[py/overly-permissive-file] a test script in a pytest temp dir that must be executable
    os.chmod(script, 0o755)
    assert sync.main(["--check"]) == 1
    assert "sysmanage-agent/installer/cross/lib.sh" in capsys.readouterr().err
    assert sync.main(["--diff"]) == 1
    assert "+echo master" in capsys.readouterr().out
    assert sync.main([]) == 0
    target = copy / "installer/cross/lib.sh"
    # Byte for byte, the header included: both repositories are AGPL.
    assert target.read_bytes() == script.read_bytes()
    if sys.platform != "win32":  # Windows has no executable bit to copy
        assert os.stat(target).st_mode & 0o777 == 0o755
    assert sync.main(["--check"]) == 0


def test_a_file_only_in_the_copy_is_reported_never_deleted(repos, capsys):
    _, copy = repos
    extra = copy / "installer/cross/build-wip.sh"
    extra.write_text("wip\n", encoding="utf-8")
    assert sync.main(["--check"]) == 0
    err = capsys.readouterr().err
    assert "NOT SYNCED" in err and "--adopt installer/cross/build-wip.sh" in err
    assert sync.main([]) == 0
    assert extra.is_file()


def test_adopt_makes_a_master_copy_and_refuses_the_rest(repos, capsys):
    master, copy = repos
    (copy / "installer/cross/build-wip.sh").write_text("wip\n", encoding="utf-8")
    assert sync.main(["--adopt", "installer/cross/build-wip.sh", "--check"]) == 0
    assert (master / "installer/cross/build-wip.sh").read_text(
        encoding="utf-8"
    ) == "wip\n"
    assert "NOT SYNCED" not in capsys.readouterr().err
    # Already a master copy, outside the shared directories, or absent.
    for rel in (
        "installer/cross/build-wip.sh",
        "scripts/evil.py",
        "installer/cross/none.sh",
    ):
        assert sync.main(["--adopt", rel]) == 1
        assert "REFUSED" in capsys.readouterr().err


def test_a_missing_copy_repo_is_skipped(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sync, "SIBLINGS", tmp_path)
    assert sync.main(["--check"]) == 0
    assert "skipped  sysmanage-agent" in capsys.readouterr().out


def test_siblings_in_sync(capsys):
    # A sibling that is not checked out (CI) is skipped, not drift.
    assert sync.main(["--check"]) == 0, capsys.readouterr().err
