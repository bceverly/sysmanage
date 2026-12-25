# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
scripts/install-openbao.py takes only the bao binary out of a Windows release
.zip, never the whole archive, so no other member name reaches the file system.
"""

import importlib.util
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(name="installer")
def fixture_installer(monkeypatch):
    """The install-openbao.py script, loaded as a module."""
    spec = importlib.util.spec_from_file_location(
        "install_openbao_zip_under_test", ROOT / "scripts" / "install-openbao.py"
    )
    module = importlib.util.module_from_spec(spec)
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    spec.loader.exec_module(module)
    return module


def _zip(path, members):
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)


def test_zip_extracts_only_the_binary(installer, tmp_path, monkeypatch):
    """Only bao(.exe) is written; other members are left in the archive."""
    name = installer._binary_name()  # pylint: disable=protected-access
    archive = tmp_path / "bao.zip"
    _zip(archive, {name: b"binary", "README.md": b"docs", "sub/extra": b"x"})
    work = tmp_path / "work"
    work.mkdir()
    dest = tmp_path / "bin"
    monkeypatch.setattr(installer, "get_install_path", lambda: str(dest))

    assert installer._install_from_zip(  # pylint: disable=protected-access
        str(archive), str(work)
    )
    assert sorted(p.name for p in work.iterdir()) == [name]
    assert (dest / name).read_bytes() == b"binary"


def test_zip_without_the_binary_is_refused(installer, tmp_path):
    """An archive with no bao binary at its root installs nothing."""
    archive = tmp_path / "bao.zip"
    _zip(archive, {"other": b"x"})
    work = tmp_path / "work"
    work.mkdir()

    assert not installer._install_from_zip(  # pylint: disable=protected-access
        str(archive), str(work)
    )
    assert not list(work.iterdir())
