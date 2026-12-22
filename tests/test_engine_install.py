# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Engines delivered on removable media (the air-gap Pro+ overlay) get the
same checks as a download: backend/licensing/engine_install.py."""

import os
import tarfile
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from backend.licensing import engine_floor, engine_install
from tests.test_engine_floor_bundles import (  # noqa: F401  # pylint: disable=unused-import
    CODE,
    SO,
    _bundle,
    key,  # pytest fixture, used by name
    loader,  # pytest fixture, used by name
)
from tests.test_engine_floor_bundles import TestPluginFloor


def _media(tmp_path, key_, version, name=None, pyver="3.12"):
    """An overlay modules/ dir holding one unpacked engine bundle."""
    media = tmp_path / (name or f"media-{version}")
    target = media / f"{CODE}_{pyver}"
    target.mkdir(parents=True)
    # nosemgrep: trailofbits.python.tarfile-extractall-traversal.tarfile-extractall-traversal -- test fixture: our own freshly built bundle, and filter="data" refuses traversal and links
    with tarfile.open(_bundle(tmp_path, key_, version), "r:gz") as tar:
        tar.extractall(target, filter="data")
    (media / ".runtime").mkdir()  # copied from the build host: ignored
    return media


def _live(loader_):
    path = os.path.join(loader_._get_modules_path(), f"{CODE}_3.x", SO)
    with open(path, "rb") as handle:
        return handle.read()


def _run(loader_, media):
    with patch.object(loader_, "_save_module_to_cache") as save:
        refused = engine_install.install_all(loader_, str(media))
    return refused, save


class TestOverlay:
    def test_genuine_overlay_installs_and_registers(self, loader, tmp_path, key):
        refused, save = _run(loader, _media(tmp_path, key, "2.0.64"))
        assert refused == []
        assert _live(loader) == b"\x7fELF engine 2.0.64"
        assert save.call_args.kwargs["version"] == "2.0.64"

    def test_older_overlay_is_refused_and_keeps_the_engine(self, loader, tmp_path, key):
        _run(loader, _media(tmp_path, key, "2.0.64"))
        refused, save = _run(loader, _media(tmp_path, key, "2.0.60"))
        assert len(refused) == 1 and refused[0].startswith(f"engine {CODE}")
        assert _live(loader) == b"\x7fELF engine 2.0.64"
        save.assert_not_called()

    def test_tampered_overlay_is_refused(self, loader, tmp_path, key):
        media = _media(tmp_path, key, "2.0.64")
        so = media / f"{CODE}_3.12" / SO
        so.write_bytes(so.read_bytes() + b"x")
        refused, _save = _run(loader, media)
        assert refused and not os.path.exists(
            os.path.join(loader._get_modules_path(), f"{CODE}_3.x")
        )

    def test_overlay_signed_by_another_key_is_refused(self, loader, tmp_path, key):
        refused, _save = _run(
            loader, _media(tmp_path, Ed25519PrivateKey.generate(), "2.0.64")
        )
        assert refused

    def test_empty_media_is_an_error(self, loader, tmp_path):
        (tmp_path / "empty").mkdir()
        refused, _save = _run(loader, tmp_path / "empty")
        assert refused == [f"nothing to install in {tmp_path / 'empty'}"]

    def test_plugins_are_verified_and_floored(self, loader, tmp_path, key):
        mods = loader._get_modules_path()
        maker = TestPluginFloor()
        media = tmp_path / "plugin-media"
        media.mkdir()
        newer = maker._plugin(tmp_path, key, "1.4.41")
        os.replace(newer, media / f"{CODE}-plugin.iife.js")
        assert engine_install.install_all(loader, str(media)) == []
        older = maker._plugin(tmp_path, key, "1.4.30")
        os.replace(older, media / f"{CODE}-plugin.iife.js")
        refused = engine_install.install_all(loader, str(media))
        assert refused and refused[0].startswith(f"plugin {CODE}")
        installed = os.path.join(mods, f"{CODE}-plugin.iife.js")
        assert engine_floor.plugin_identity(installed)[0] == "1.4.41"
        assert os.stat(installed).st_mode & 0o777 == 0o640


class TestCli:
    def test_missing_directory_is_a_usage_error(self, tmp_path):
        assert engine_install._main([str(tmp_path / "nope")]) == 2

    def test_refusal_exits_one(self, tmp_path, capsys, monkeypatch):
        # pylint: disable-next=import-outside-toplevel
        from backend.licensing.module_loader import module_loader

        # Never the machine's real /var/lib/sysmanage (CI cannot write it;
        # a dev box must not be changed by a test).
        mods = str(tmp_path / "modules")
        monkeypatch.setattr(module_loader, "_get_modules_path", lambda: mods)
        (tmp_path / "empty").mkdir()
        assert engine_install._main(["--no-register", str(tmp_path / "empty")]) == 1
        assert "REFUSED" in capsys.readouterr().err


def test_bundle_round_trip_keeps_every_member(tmp_path, key):
    media = _media(tmp_path, key, "1.0.0")
    work = tmp_path / "work"
    work.mkdir()
    bundle = engine_install._as_bundle(str(media / f"{CODE}_3.12"), str(work))
    with tarfile.open(bundle, "r:gz") as tar:
        names = sorted(tar.getnames())
    assert names == sorted(["MANIFEST.json", "MANIFEST.sig", SO, "metadata.json"])


def test_the_airgap_overlay_installs_through_the_gate():
    """scripts/buildAirGapBundle.sh's overlay install.sh used to cp -R the
    media's modules into place unchecked; it must use engine_install."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(
        os.path.join(root, "scripts", "buildAirGapBundle.sh"), encoding="utf-8"
    ) as f:
        script = f.read()
    assert "-m backend.licensing.engine_install" in script
    assert "cp -R modules/. /var/lib/sysmanage/modules/" not in script
    assert "--exclude='./.runtime'" in script
