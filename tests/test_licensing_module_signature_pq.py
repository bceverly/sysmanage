# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The post-quantum (ML-DSA-87) layer on Pro+ bundles and plugins (ROADMAP 28.18).

Each bundle carries two signatures: Ed25519 over MANIFEST.json (as before) and
ML-DSA-87 over MANIFEST.pq.json, a second manifest that hashes every payload
file with SHA-384.  The post-quantum files are members the Ed25519 manifest
lists, so servers older than this layer still load the bundle.

During the dual-accept window a bundle without the layer still loads; one
WITH it must verify.  Each test states the attack it refuses.  The signer's
format is re-derived here rather than imported, as in the Ed25519 tests.
"""

import base64
import hashlib
import json

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from backend.licensing import module_signature as ms

mldsa = pytest.importorskip("cryptography.hazmat.primitives.asymmetric.mldsa")
try:
    mldsa.MLDSA87PrivateKey.generate()
except Exception:  # pylint: disable=broad-except
    # The module imports even where the OpenSSL behind cryptography has no
    # ML-DSA (FreeBSD ports and NetBSD pkgsrc, on OpenSSL 3.0).
    pytest.skip("this cryptography's OpenSSL has no ML-DSA", allow_module_level=True)

PLATFORM = {"platform": "linux", "architecture": "x86_64", "python_version": "abi3"}
SO_NAME = "demo_engine.abi3.so"
IDENTITY = {
    "module_code": "demo_engine",
    "version": "1.2.3",
    "platform": "linux",
    "architecture": "x86_64",
    "python_version": "abi3",
}


def _canonical(document: dict) -> bytes:
    return json.dumps(
        document, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("utf-8")


def _b64_public(key) -> str:
    return base64.b64encode(
        key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw
        )
    ).decode("ascii")


@pytest.fixture
def keys(monkeypatch):
    """A fresh Ed25519 + ML-DSA-87 pair, trusted by the verifier."""
    ed = Ed25519PrivateKey.generate()
    pq = mldsa.MLDSA87PrivateKey.generate()
    monkeypatch.setattr(ms, "_TRUSTED_KEYS", [_b64_public(ed)])
    monkeypatch.setattr(ms, "_TRUSTED_PQ_KEYS", [_b64_public(pq)])
    return ed, pq


def _write_bundle(module_dir, ed, pq, *, pq_identity=None, pq_files=None):
    """A bundle signed as the Pro+ packager signs it: ML-DSA layer first."""
    module_dir.mkdir(parents=True, exist_ok=True)
    (module_dir / SO_NAME).write_bytes(b"\x7fELF fake compiled engine")
    (module_dir / "metadata.json").write_text('{"version":"1.2.3"}', encoding="utf-8")
    payload = (SO_NAME, "metadata.json")
    if pq is not None:
        sha384 = {
            rel: hashlib.sha384((module_dir / rel).read_bytes()).hexdigest()
            for rel in payload
        }
        pq_manifest = _canonical(
            {
                "schema": 1,
                "algorithm": "ML-DSA-87",
                **(pq_identity or IDENTITY),
                "files_sha384": pq_files if pq_files is not None else sha384,
            }
        )
        (module_dir / ms.PQ_MANIFEST_NAME).write_bytes(pq_manifest)
        (module_dir / ms.PQ_SIGNATURE_NAME).write_bytes(
            base64.b64encode(pq.sign(pq_manifest))
        )
        payload += (ms.PQ_MANIFEST_NAME, ms.PQ_SIGNATURE_NAME)
    files = {
        rel: hashlib.sha256((module_dir / rel).read_bytes()).hexdigest()
        for rel in payload
    }
    manifest = _canonical(
        {"schema": 1, **IDENTITY, "files": dict(sorted(files.items()))}
    )
    (module_dir / ms.MANIFEST_NAME).write_bytes(manifest)
    (module_dir / ms.SIGNATURE_NAME).write_bytes(base64.b64encode(ed.sign(manifest)))
    return module_dir


def _verify(module_dir):
    ms.verify_module_dir(
        str(module_dir), "demo_engine", str(module_dir / SO_NAME), PLATFORM
    )


def test_dual_signed_bundle_verifies(tmp_path, keys):
    _verify(_write_bundle(tmp_path / "m", *keys))


def test_the_shipped_trust_anchor_is_a_usable_mldsa87_key():
    """A typo in the compiled-in anchor would refuse every bundle once required."""
    assert len(ms._trusted_pq_keys()) == len(ms._TRUSTED_PQ_KEYS) == 1


def test_the_shipped_server_requires_the_mldsa_layer():
    """The dual-accept window closed on 2026-12-23 (ROADMAP 28.18)."""
    assert ms.REQUIRE_PQ_SIGNATURE is True


def test_ed25519_only_bundle_is_refused_by_default(tmp_path, keys):
    with pytest.raises(ms.ModuleSignatureError, match="ML-DSA-87 signature required"):
        _verify(_write_bundle(tmp_path / "m", keys[0], None))


def test_ed25519_only_bundle_loads_during_the_dual_accept_window(
    tmp_path, keys, monkeypatch
):
    monkeypatch.setattr(ms, "REQUIRE_PQ_SIGNATURE", False)
    _verify(_write_bundle(tmp_path / "m", keys[0], None))


def test_ed25519_only_bundle_is_refused_once_required(tmp_path, keys, monkeypatch):
    module_dir = _write_bundle(tmp_path / "m", keys[0], None)
    monkeypatch.setattr(ms, "REQUIRE_PQ_SIGNATURE", True)
    with pytest.raises(ms.ModuleSignatureError, match="ML-DSA-87 signature required"):
        _verify(module_dir)


def test_mldsa_signature_from_an_untrusted_key_is_refused(tmp_path, keys):
    """Ed25519 valid, ML-DSA made by someone else's key: still refused."""
    other = mldsa.MLDSA87PrivateKey.generate()
    module_dir = _write_bundle(tmp_path / "m", keys[0], other)
    with pytest.raises(ms.ModuleSignatureError, match="does not verify"):
        _verify(module_dir)


def test_pq_manifest_for_another_engine_is_refused(tmp_path, keys):
    module_dir = _write_bundle(
        tmp_path / "m", *keys, pq_identity={**IDENTITY, "module_code": "other_engine"}
    )
    with pytest.raises(ms.ModuleSignatureError, match="disagree on module_code"):
        _verify(module_dir)


def test_pq_manifest_with_a_wrong_sha384_is_refused(tmp_path, keys):
    """Both signatures valid, but the ML-DSA manifest names other bytes."""
    module_dir = _write_bundle(
        tmp_path / "m",
        *keys,
        pq_files={SO_NAME: "0" * 96, "metadata.json": "0" * 96},
    )
    with pytest.raises(ms.ModuleSignatureError, match="SHA-384"):
        _verify(module_dir)


def test_pq_manifest_that_skips_a_file_is_refused(tmp_path, keys):
    module_dir = _write_bundle(tmp_path / "m", *keys, pq_files={SO_NAME: "0" * 96})
    with pytest.raises(ms.ModuleSignatureError, match="exactly the bundle's files"):
        _verify(module_dir)


def test_server_without_mldsa_relies_on_ed25519_during_the_window(
    tmp_path, keys, monkeypatch
):
    """A server on a library with no ML-DSA loaded a dual-signed bundle only
    while the window was open; now it refuses, saying why."""
    monkeypatch.setattr(ms, "_trusted_pq_keys", lambda: [])
    monkeypatch.setattr(ms, "REQUIRE_PQ_SIGNATURE", False)
    _verify(_write_bundle(tmp_path / "m", *keys))
    monkeypatch.setattr(ms, "REQUIRE_PQ_SIGNATURE", True)
    with pytest.raises(ms.ModuleSignatureError, match="has no ML-DSA"):
        _verify(tmp_path / "m")


# --------------------------------------------------------------------------
# Plugins: the trailer's "pq" entry
# --------------------------------------------------------------------------


def _sign_plugin(path, ed, pq, module_code="demo_engine", sha384=None):
    body = path.read_bytes()
    manifest = _canonical(
        {
            "schema": 1,
            "module_code": module_code,
            "version": "1.2.3",
            "sha256": hashlib.sha256(body).hexdigest(),
        }
    ).decode()
    envelope = {
        "manifest": manifest,
        "sig": base64.b64encode(ed.sign(manifest.encode())).decode(),
    }
    if pq is not None:
        pq_manifest = _canonical(
            {
                "schema": 1,
                "algorithm": "ML-DSA-87",
                "module_code": module_code,
                "version": "1.2.3",
                "sha384": sha384 or hashlib.sha384(body).hexdigest(),
            }
        ).decode()
        envelope["pq"] = {
            "manifest": pq_manifest,
            "sig": base64.b64encode(pq.sign(pq_manifest.encode())).decode(),
        }
    trailer = base64.b64encode(_canonical(envelope))
    path.write_bytes(body + b"\n" + ms.PLUGIN_SIG_PREFIX.encode() + trailer + b"\n")
    return path


def _plugin(tmp_path):
    path = tmp_path / "demo_engine-plugin.iife.js"
    path.write_bytes(b'console.log("real plugin");\n')
    return path


def test_dual_signed_plugin_verifies(tmp_path, keys):
    ms.verify_plugin_bundle(str(_sign_plugin(_plugin(tmp_path), *keys)), "demo_engine")


def test_ed25519_only_plugin_follows_the_window(tmp_path, keys, monkeypatch):
    path = _sign_plugin(_plugin(tmp_path), keys[0], None)
    monkeypatch.setattr(ms, "REQUIRE_PQ_SIGNATURE", False)
    ms.verify_plugin_bundle(str(path), "demo_engine")
    monkeypatch.setattr(ms, "REQUIRE_PQ_SIGNATURE", True)
    with pytest.raises(ms.ModuleSignatureError, match="required"):
        ms.verify_plugin_bundle(str(path), "demo_engine")


def test_plugin_mldsa_from_an_untrusted_key_is_refused(tmp_path, keys):
    path = _sign_plugin(_plugin(tmp_path), keys[0], mldsa.MLDSA87PrivateKey.generate())
    with pytest.raises(ms.ModuleSignatureError, match="does not verify"):
        ms.verify_plugin_bundle(str(path), "demo_engine")


def test_plugin_pq_manifest_naming_other_bytes_is_refused(tmp_path, keys):
    path = _sign_plugin(_plugin(tmp_path), *keys, sha384="0" * 96)
    with pytest.raises(ms.ModuleSignatureError, match="SHA-384"):
        ms.verify_plugin_bundle(str(path), "demo_engine")


# --------------------------------------------------------------------------
# Tamper: an attacker who can forge Ed25519 (a quantum computer) but not
# ML-DSA-87.  Each test re-signs the Ed25519 manifest itself, so only the
# post-quantum layer stands between the bundle and the server.
# --------------------------------------------------------------------------


def _reseal_ed25519(module_dir, ed):
    """Recompute and re-sign MANIFEST.json over the files now on disk."""
    payload = sorted(
        p.name
        for p in module_dir.iterdir()
        if p.name not in (ms.MANIFEST_NAME, ms.SIGNATURE_NAME)
    )
    files = {
        rel: hashlib.sha256((module_dir / rel).read_bytes()).hexdigest()
        for rel in payload
    }
    manifest = _canonical({"schema": 1, **IDENTITY, "files": files})
    (module_dir / ms.MANIFEST_NAME).write_bytes(manifest)
    (module_dir / ms.SIGNATURE_NAME).write_bytes(base64.b64encode(ed.sign(manifest)))


def test_mldsa_signature_swapped_in_from_another_bundle_is_refused(tmp_path, keys):
    """A genuine ML-DSA signature, but over another bundle's manifest."""
    target = _write_bundle(tmp_path / "a", *keys)
    other = tmp_path / "b"
    other.mkdir()
    (other / SO_NAME).write_bytes(b"\x7fELF another engine build")
    (other / "metadata.json").write_text('{"version":"1.2.3"}', encoding="utf-8")
    # The trusted key's genuine signature over the other bundle's manifest.
    sha384 = {
        rel: hashlib.sha384((other / rel).read_bytes()).hexdigest()
        for rel in (SO_NAME, "metadata.json")
    }
    pq_manifest = _canonical(
        {"schema": 1, "algorithm": "ML-DSA-87", **IDENTITY, "files_sha384": sha384}
    )
    swapped = base64.b64encode(keys[1].sign(pq_manifest))
    (target / ms.PQ_SIGNATURE_NAME).write_bytes(swapped)
    _reseal_ed25519(target, keys[0])
    with pytest.raises(ms.ModuleSignatureError, match="does not verify"):
        _verify(target)


def test_corrupted_mldsa_signature_is_refused(tmp_path, keys):
    module_dir = _write_bundle(tmp_path / "m", *keys)
    raw = bytearray(base64.b64decode((module_dir / ms.PQ_SIGNATURE_NAME).read_bytes()))
    raw[100] ^= 0x01
    (module_dir / ms.PQ_SIGNATURE_NAME).write_bytes(base64.b64encode(bytes(raw)))
    _reseal_ed25519(module_dir, keys[0])
    with pytest.raises(ms.ModuleSignatureError, match="does not verify"):
        _verify(module_dir)


def test_stripped_mldsa_layer_is_refused_even_with_ed25519_resealed(tmp_path, keys):
    """Delete MANIFEST.pq.json and .sig and re-sign Ed25519 over the rest."""
    module_dir = _write_bundle(tmp_path / "m", *keys)
    (module_dir / ms.PQ_MANIFEST_NAME).unlink()
    (module_dir / ms.PQ_SIGNATURE_NAME).unlink()
    _reseal_ed25519(module_dir, keys[0])
    with pytest.raises(ms.ModuleSignatureError, match="ML-DSA-87 signature required"):
        _verify(module_dir)


def test_plugin_mldsa_signature_swapped_in_from_another_plugin_is_refused(
    tmp_path, keys
):
    """Keep this plugin's PQ manifest, take another plugin's genuine sig."""
    path = _sign_plugin(_plugin(tmp_path), *keys)
    other_dir = tmp_path / "other"
    other_dir.mkdir()
    other = other_dir / "demo_engine-plugin.iife.js"
    other.write_bytes(b'console.log("another plugin");\n')
    _sign_plugin(other, *keys)

    def _envelope(file_path):
        last = file_path.read_bytes().rstrip(b"\n").rsplit(b"\n", 1)[1]
        return json.loads(base64.b64decode(last[len(ms.PLUGIN_SIG_PREFIX) :]))

    mine, theirs = _envelope(path), _envelope(other)
    mine["pq"]["sig"] = theirs["pq"]["sig"]
    body = path.read_bytes().rstrip(b"\n").rsplit(b"\n", 1)[0]
    trailer = base64.b64encode(_canonical(mine))
    path.write_bytes(body + b"\n" + ms.PLUGIN_SIG_PREFIX.encode() + trailer + b"\n")
    with pytest.raises(ms.ModuleSignatureError, match="does not verify"):
        ms.verify_plugin_bundle(str(path), "demo_engine")
