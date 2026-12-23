# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""What a customer's server does with what it is sent (ROADMAP 28.14).

Each test builds real signed ``.tar.gz`` bundles (the Pro+ format: payload,
MANIFEST.json, MANIFEST.sig) with a throwaway key made trusted for the test,
then hands them to the real ``ModuleLoader._extract_module_bundle`` -- the
install step every download goes through -- and the load gate.  The attacks:
one byte changed, another key, a validly signed OLDER version (downgrade), and
a replayed manifest.  After every refusal the installed engine is unchanged.
"""

import base64
import hashlib
import io
import json
import os
import tarfile
from unittest.mock import patch

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from backend.licensing import engine_floor, engine_swap
from backend.licensing import module_signature as ms
from backend.licensing.module_loader import ModuleLoader

CODE = "demo_engine"
SO = "demo_engine.abi3.so"
PLATFORM = {"platform": "linux", "architecture": "x86_64", "python_version": "3.x"}


def _raw(key):
    return key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw
    )


def _manifest(files: dict, version: str, minimum=None) -> bytes:
    manifest = {
        "schema": 1,
        "module_code": CODE,
        "version": version,
        "platform": "linux",
        "architecture": "x86_64",
        "python_version": "abi3",
        "files": {n: hashlib.sha256(b).hexdigest() for n, b in sorted(files.items())},
    }
    if minimum:
        manifest["minimum_version"] = minimum
    return json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()


def _tar(path, members: dict) -> str:
    with tarfile.open(path, "w:gz") as tar:
        for name, payload in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(payload)
            tar.addfile(info, io.BytesIO(payload))
    return str(path)


def _payload(version: str) -> dict:
    return {
        SO: f"\x7fELF engine {version}".encode(),
        "metadata.json": json.dumps({"version": version}).encode(),
    }


def _bundle(tmp_path, key, version, minimum=None, mutate=None) -> str:
    files = _payload(version)
    manifest = _manifest(files, version, minimum)
    members = {
        **files,
        ms.MANIFEST_NAME: manifest,
        ms.SIGNATURE_NAME: base64.b64encode(key.sign(manifest)),
    }
    if mutate:
        mutate(members)
    return _tar(tmp_path / f"{version}-{os.urandom(3).hex()}.tar.gz", members)


@pytest.fixture
def key(monkeypatch):
    signer = Ed25519PrivateKey.generate()
    monkeypatch.setattr(ms, "_TRUSTED_KEYS", [base64.b64encode(_raw(signer)).decode()])
    # These bundles carry only the Ed25519 layer: the floor is what is tested
    # here, the ML-DSA-87 layer in test_licensing_module_signature_pq.py.
    monkeypatch.setattr(ms, "REQUIRE_PQ_SIGNATURE", False)
    return signer


@pytest.fixture
def loader(tmp_path):
    mods = tmp_path / "modules"
    mods.mkdir()
    instance = ModuleLoader()
    with patch.object(
        instance, "_get_platform_info", return_value=PLATFORM
    ), patch.object(
        instance, "_get_modules_path", return_value=str(mods)
    ), patch.object(
        instance, "_get_alembic_cfg_path", return_value=""
    ), patch(
        "backend.licensing.module_loader.engine_compat.refuse_if_too_new"
    ):
        engine_swap.reset()
        yield instance
        engine_swap.reset()


def _install(loader, bundle):
    mods = loader._get_modules_path()
    return loader._extract_module_bundle(bundle, mods, CODE, "3.x")


def _live(loader):
    live = os.path.join(loader._get_modules_path(), f"{CODE}_3.x", SO)
    with open(live, "rb") as handle:
        return handle.read()


def _installed(loader, tmp_path, key, version):
    so_path = _install(loader, _bundle(tmp_path, key, version))
    assert so_path, "the genuine bundle must install"
    loader.note_engine_loaded(CODE, so_path)
    return so_path


class TestInstallRefusals:
    def test_genuine_bundle_installs(self, loader, tmp_path, key):
        _installed(loader, tmp_path, key, "2.0.64")
        assert _live(loader) == b"\x7fELF engine 2.0.64"

    def test_one_byte_changed_is_refused(self, loader, tmp_path, key):
        _installed(loader, tmp_path, key, "2.0.64")

        def flip(members):
            body = bytearray(members[SO])
            body[5] ^= 0x01
            members[SO] = bytes(body)

        assert _install(loader, _bundle(tmp_path, key, "2.0.65", mutate=flip)) is None
        assert _live(loader) == b"\x7fELF engine 2.0.64"

    def test_another_key_is_refused(self, loader, tmp_path, key):
        _installed(loader, tmp_path, key, "2.0.64")
        stranger = Ed25519PrivateKey.generate()
        assert _install(loader, _bundle(tmp_path, stranger, "2.0.65")) is None
        assert _live(loader) == b"\x7fELF engine 2.0.64"

    def test_signed_older_version_is_refused(self, loader, tmp_path, key):
        _installed(loader, tmp_path, key, "2.0.64")
        assert _install(loader, _bundle(tmp_path, key, "2.0.63")) is None
        assert _live(loader) == b"\x7fELF engine 2.0.64"

    def test_downgrade_is_audited_and_shown(self, loader, tmp_path, key):
        _installed(loader, tmp_path, key, "2.0.64")
        _install(loader, _bundle(tmp_path, key, "2.0.63"))
        assert [a[:3] for a in engine_floor.TEST_AUDITS] == [(CODE, "2.0.63", "2.0.64")]
        record = [r for r in engine_swap.swap_records() if r.code == CODE][0]
        assert (record.state, record.reason, record.to_version) == (
            "refused",
            "downgrade",
            "2.0.63",
        )

    def test_downgrade_refused_even_with_no_floor_file(self, loader, tmp_path, key):
        """An install that predates the floor: the live build is the floor."""
        assert _install(loader, _bundle(tmp_path, key, "2.0.64"))
        assert _install(loader, _bundle(tmp_path, key, "2.0.10")) is None

    def test_replayed_manifest_on_other_files_is_refused(self, loader, tmp_path, key):
        """The 2.0.65 manifest and signature (genuine) over 2.0.63's files."""
        _installed(loader, tmp_path, key, "2.0.64")
        newer = _manifest(_payload("2.0.65"), "2.0.65")

        def replay(members):
            members[ms.MANIFEST_NAME] = newer
            members[ms.SIGNATURE_NAME] = base64.b64encode(key.sign(newer))

        assert _install(loader, _bundle(tmp_path, key, "2.0.63", mutate=replay)) is None
        assert _live(loader) == b"\x7fELF engine 2.0.64"

    def test_rebuild_of_the_same_version_installs(self, loader, tmp_path, key):
        _installed(loader, tmp_path, key, "2.0.64")
        assert _install(loader, _bundle(tmp_path, key, "2.0.64"))

    def test_operator_allowed_downgrade_installs_once(self, loader, tmp_path, key):
        _installed(loader, tmp_path, key, "2.0.64")
        engine_floor.allow(loader._get_modules_path(), CODE, "2.0.63")
        _installed(loader, tmp_path, key, "2.0.63")
        assert _install(loader, _bundle(tmp_path, key, "2.0.62")) is None

    def test_signed_minimum_blocks_even_the_operator(self, loader, tmp_path, key):
        so_path = _install(loader, _bundle(tmp_path, key, "2.0.64", minimum="2.0.64"))
        loader.note_engine_loaded(CODE, so_path)
        with pytest.raises(engine_floor.EngineDowngradeError):
            engine_floor.allow(loader._get_modules_path(), CODE, "2.0.63")


class TestLoadGate:
    def test_older_build_on_disk_does_not_load(self, loader, tmp_path, key):
        """Startup and the live swap: an older build put on disk by hand or
        from removable media is refused as a downgrade, not loaded."""
        so_path = _installed(loader, tmp_path, key, "2.0.64")
        engine_floor.record(loader._get_modules_path(), CODE, "2.0.70")
        assert loader.engine_refusal(CODE, so_path) == "downgrade"
        assert loader.verify_engine_file(CODE, so_path) is False

    def test_bad_signature_on_disk_is_a_signature_refusal(self, loader, tmp_path, key):
        so_path = _installed(loader, tmp_path, key, "2.0.64")
        with open(so_path, "ab") as handle:
            handle.write(b"!")
        assert loader.engine_refusal(CODE, so_path) == "signature"

    def test_loading_records_the_floor(self, loader, tmp_path, key):
        _installed(loader, tmp_path, key, "2.0.64")
        floors = engine_floor.load(loader._get_modules_path())
        assert floors[CODE]["highest"] == "2.0.64"


class TestPluginFloor:
    def _plugin(self, tmp_path, key, version, body=b"console.log(1);\n"):
        manifest = json.dumps(
            {
                "module_code": CODE,
                "version": version,
                "sha256": hashlib.sha256(body).hexdigest(),
            },
            sort_keys=True,
        )
        envelope = {
            "manifest": manifest,
            "sig": base64.b64encode(key.sign(manifest.encode())).decode(),
        }
        path = tmp_path / f"plugin-{version}-{os.urandom(3).hex()}.js"
        path.write_bytes(
            body
            + b"\n"
            + ms.PLUGIN_SIG_PREFIX.encode()
            + base64.b64encode(json.dumps(envelope).encode())
        )
        return str(path)

    def _plugin_loader(self, tmp_path):
        from backend.licensing.plugin_bundle_loader import PluginBundleLoader

        instance = PluginBundleLoader()
        mods = tmp_path / "modules"
        mods.mkdir(exist_ok=True)
        return instance, str(mods)

    def test_older_signed_plugin_is_refused(self, tmp_path, key):
        plugins, mods = self._plugin_loader(tmp_path)
        with patch.object(plugins, "_get_modules_path", return_value=mods):
            engine_floor.record(mods, engine_floor.plugin_key(CODE), "1.4.40")
            old = self._plugin(tmp_path, key, "1.4.39")
            assert plugins._verify_downloaded_bundle(old, CODE, None) is None
            new = self._plugin(tmp_path, key, "1.4.41")
            assert plugins._verify_downloaded_bundle(new, CODE, None)

    def test_replayed_plugin_manifest_on_another_body_is_refused(self, tmp_path, key):
        plugins, mods = self._plugin_loader(tmp_path)
        genuine = self._plugin(tmp_path, key, "1.4.41")
        with open(genuine, "rb") as handle:
            trailer = handle.read().rsplit(b"\n", 1)[1]
        forged = tmp_path / "forged.js"
        forged.write_bytes(b"steal(document.cookie);\n" + trailer)
        with patch.object(plugins, "_get_modules_path", return_value=mods):
            assert plugins._verify_downloaded_bundle(str(forged), CODE, None) is None
