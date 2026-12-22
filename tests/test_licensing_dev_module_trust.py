# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Development module signing keys are trusted only by explicit config.

ROADMAP 28.6 (2026-12-20): engines built on a developer's machine are signed
with a development pair that no production server trusts.  A dev server
trusts it only when its sysmanage.yaml names a root-owned trust file
(``license.dev_module_trust_file``).  Each test states what it refuses.
"""

import base64
import hashlib
import json
import logging
import os

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from backend.licensing import dev_trust
from backend.licensing import module_signature as ms
from tests.test_licensing_module_signature_pq import (
    _b64_public,
    _verify,
    _write_bundle,
    mldsa,
)


@pytest.fixture
def dev_pair():
    """A development pair: NOT in the compiled-in production anchors."""
    return Ed25519PrivateKey.generate(), mldsa.MLDSA87PrivateKey.generate()


@pytest.fixture
def no_cache(monkeypatch):
    monkeypatch.setattr(dev_trust, "_CACHE", {})
    monkeypatch.setattr(dev_trust, "_WARNED", set())
    monkeypatch.setattr(ms, "REQUIRE_PQ_SIGNATURE", False)


def _trust_file(path, ed, pq):
    path.write_text(
        json.dumps({"ed25519": [_b64_public(ed)], "mldsa87": [_b64_public(pq)]}),
        encoding="utf-8",
    )
    # codeql[py/overly-permissive-file] a test fixture in a pytest temp dir
    os.chmod(path, 0o644)
    return path


def _configure(monkeypatch, path, owner=None):
    monkeypatch.setattr(dev_trust, "configured_path", lambda: str(path))
    if owner is not None:
        monkeypatch.setattr(dev_trust, "REQUIRED_OWNER_UID", owner)


def test_dev_signed_bundle_is_refused_by_default(
    tmp_path, dev_pair, no_cache, monkeypatch
):
    """The production anchors alone never vouch for a developer's build."""
    # pylint: disable-next=import-outside-toplevel
    from backend.config import config as config_module

    # A configuration without the setting, whatever this machine's own says.
    monkeypatch.setattr(config_module, "get_config", lambda: {"license": {}})
    bundle = _write_bundle(tmp_path / "m", *dev_pair)
    assert dev_trust.configured_path() is None
    with pytest.raises(ms.ModuleSignatureError, match="does not verify"):
        _verify(bundle)


def test_dev_signed_bundle_loads_with_the_explicit_trust_file(
    tmp_path, dev_pair, no_cache, monkeypatch, caplog
):
    trust = _trust_file(tmp_path / "dev-trust.json", *dev_pair)
    _configure(monkeypatch, trust, owner=os.stat(trust).st_uid)
    bundle = _write_bundle(tmp_path / "m", *dev_pair)
    with caplog.at_level(logging.WARNING, logger=dev_trust.__name__):
        _verify(bundle)
        _verify(bundle)
    warnings = [r for r in caplog.records if "DEVELOPMENT" in r.getMessage()]
    assert len(warnings) == 1, "warned once per process and file version"


def test_the_production_anchors_still_verify_with_a_trust_file(
    tmp_path, dev_pair, no_cache, monkeypatch
):
    """The file adds keys: it never replaces the compiled-in anchors."""
    trust = _trust_file(tmp_path / "dev-trust.json", *dev_pair)
    _configure(monkeypatch, trust, owner=os.stat(trust).st_uid)
    production = Ed25519PrivateKey.generate(), mldsa.MLDSA87PrivateKey.generate()
    monkeypatch.setattr(ms, "_TRUSTED_KEYS", [_b64_public(production[0])])
    monkeypatch.setattr(ms, "_TRUSTED_PQ_KEYS", [_b64_public(production[1])])
    _verify(_write_bundle(tmp_path / "prod", *production))
    _verify(_write_bundle(tmp_path / "dev", *dev_pair))


@pytest.mark.skipif(os.name == "nt", reason="POSIX ownership and modes")
def test_a_trust_file_not_owned_by_root_is_ignored(
    tmp_path, dev_pair, no_cache, monkeypatch, caplog
):
    """A file the server's own account can rewrite would vouch for anything."""
    trust = _trust_file(tmp_path / "dev-trust.json", *dev_pair)
    _configure(monkeypatch, trust)  # owner must be root, the file is ours
    if os.stat(trust).st_uid == 0:
        pytest.skip("running as root")
    bundle = _write_bundle(tmp_path / "m", *dev_pair)
    with caplog.at_level(logging.ERROR, logger=dev_trust.__name__):
        with pytest.raises(ms.ModuleSignatureError):
            _verify(bundle)
    assert "not root" in caplog.text


@pytest.mark.skipif(os.name == "nt", reason="POSIX ownership and modes")
def test_a_group_or_world_writable_trust_file_is_ignored(
    tmp_path, dev_pair, no_cache, monkeypatch
):
    trust = _trust_file(tmp_path / "dev-trust.json", *dev_pair)
    _configure(monkeypatch, trust, owner=os.stat(trust).st_uid)
    for mode in (0o664, 0o646):
        os.chmod(trust, mode)
        assert "writable" in dev_trust.file_problem(str(trust))
        assert dev_trust.dev_keys() == ([], [])


def test_missing_or_malformed_trust_file_trusts_nothing(
    tmp_path, no_cache, monkeypatch
):
    _configure(monkeypatch, tmp_path / "absent.json")
    assert dev_trust.dev_keys() == ([], [])
    bad = tmp_path / "bad.json"
    for text in ("not json", '{"ed25519": ["***"]}', "[1, 2]"):
        bad.write_text(text, encoding="utf-8")
        # codeql[py/overly-permissive-file] a test fixture in a pytest temp dir
        os.chmod(bad, 0o644)
        _configure(monkeypatch, bad, owner=os.stat(bad).st_uid)
        dev_trust._CACHE.clear()  # pylint: disable=protected-access
        assert dev_trust.dev_keys() == ([], [])


def test_a_directory_is_not_a_trust_file(tmp_path):
    assert "regular file" in dev_trust.file_problem(str(tmp_path))


def test_configured_path_reads_the_license_section(monkeypatch):
    # pylint: disable-next=import-outside-toplevel
    from backend.config import config as config_module

    monkeypatch.setattr(
        config_module,
        "get_config",
        lambda: {"license": {"dev_module_trust_file": "/etc/sysmanage/x.json"}},
    )
    assert dev_trust.configured_path() == "/etc/sysmanage/x.json"
    monkeypatch.setattr(config_module, "get_config", lambda: {"license": None})
    assert dev_trust.configured_path() is None


def test_dev_signed_plugin_follows_the_same_rule(
    tmp_path, dev_pair, no_cache, monkeypatch
):
    ed, _ = dev_pair
    body = b'console.log("dev plugin");'
    manifest = json.dumps(
        {
            "schema": 1,
            "module_code": "demo_engine",
            "version": "1.2.3",
            "sha256": hashlib.sha256(body).hexdigest(),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    envelope = {
        "manifest": manifest,
        "sig": base64.b64encode(ed.sign(manifest.encode())).decode(),
    }
    plugin = tmp_path / "demo_engine-plugin.iife.js"
    plugin.write_bytes(
        body
        + b"\n"
        + ms.PLUGIN_SIG_PREFIX.encode()
        + base64.b64encode(json.dumps(envelope).encode())
        + b"\n"
    )
    with pytest.raises(ms.ModuleSignatureError):
        ms.verify_plugin_bundle(str(plugin), "demo_engine")
    trust = _trust_file(tmp_path / "dev-trust.json", *dev_pair)
    _configure(monkeypatch, trust, owner=os.stat(trust).st_uid)
    assert ms.verify_plugin_bundle(str(plugin), "demo_engine")["version"] == "1.2.3"
