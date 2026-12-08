# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The OpenBAO init/unseal helper runs as root and writes into directories
another account may control: it must never write through a link planted at
the name it writes, and the app token stays root's, readable by a group."""

import importlib.util
import os
import stat
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX links and modes")

HELPER = Path(__file__).resolve().parent.parent / "scripts" / "openbao_init_unseal.py"


def _helper():
    spec = importlib.util.spec_from_file_location("openbao_init_unseal", HELPER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_symlink_at_the_token_name_is_replaced_not_followed(tmp_path):
    victim = tmp_path / "victim"
    victim.write_text("precious")
    token = tmp_path / "openbao-token"
    token.symlink_to(victim)
    _helper()._write_app_token(str(token), None, "s.secret")
    assert victim.read_text() == "precious"
    assert not token.is_symlink()
    assert token.read_text() == "s.secret"


def test_hard_link_at_the_keyfile_name_is_replaced_not_truncated(tmp_path):
    victim = tmp_path / "victim"
    victim.write_text("precious")
    keyfile = tmp_path / "init.json"
    os.link(victim, keyfile)
    _helper()._write_keyfile(str(keyfile), {"root_token": "t"})
    assert victim.read_text() == "precious"
    assert '"root_token": "t"' in keyfile.read_text()


def test_modes_and_no_temp_files_left(tmp_path):
    helper = _helper()
    keyfile = tmp_path / "init.json"
    token = tmp_path / "openbao-token"
    helper._write_keyfile(str(keyfile), {"root_token": "t"})
    helper._write_app_token(str(token), None, "s.secret")
    assert stat.S_IMODE(keyfile.stat().st_mode) == 0o600
    assert stat.S_IMODE(token.stat().st_mode) == 0o640
    assert sorted(p.name for p in tmp_path.iterdir()) == ["init.json", "openbao-token"]


def test_token_owner_names_the_group_only(tmp_path):
    """The service reads the token through its group; the file stays with
    whoever wrote it (root, in the packages)."""
    import grp  # noqa: PLC0415  # POSIX only; Windows CI imports this file

    group = grp.getgrgid(os.getgid()).gr_name
    token = tmp_path / "openbao-token"
    _helper()._write_app_token(str(token), group, "s.secret")
    assert token.stat().st_uid == os.getuid()
    assert token.stat().st_gid == os.getgid()


def test_unknown_owner_still_writes(tmp_path):
    token = tmp_path / "openbao-token"
    _helper()._write_app_token(str(token), "no-such-group-sysmanage-x", "s.secret")
    assert token.read_text() == "s.secret"
