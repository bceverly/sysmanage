# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The ML-DSA-87 signature on air-gap transfer manifests (ROADMAP 28.18).

The collector keeps an ML-DSA-87 key beside its Ed25519 one and signs every
manifest envelope with both; the repository checks the post-quantum one
against the ML-DSA block of the trusted key whose Ed25519 half verified.
Classical-only media is accepted in the window; a present-but-bad
post-quantum signature refuses the media even though Ed25519 verified."""

# pylint: disable=missing-function-docstring,redefined-outer-name,protected-access

import copy
import json
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization

from backend.security import pq_channel, pq_cosign
from backend.services import airgap_ingest_tick as tick
from backend.services import airgap_run_tick
from backend.services import airgap_signing_service as svc
from tests.services.test_airgap_ingest_tick import (
    _make_signed_envelope,
    _StubRepoEngine,
)

pytestmark = pytest.mark.skipif(
    pq_channel.modules() is None, reason="no ML-DSA on this host"
)


@pytest.fixture
def collector(tmp_path, monkeypatch):
    """A collector key pair under tmp_path, and the repository keyring dir."""
    private_path = str(tmp_path / "airgap" / "collector-ed25519.pem")
    keyring_dir = str(tmp_path / "trusted-collectors")
    monkeypatch.setattr(
        svc.config_module, "get_airgap_signing_key_file", lambda: private_path
    )
    monkeypatch.setattr(
        svc.config_module, "get_airgap_collector_public_key_dir", lambda: keyring_dir
    )
    svc.ensure_collector_keypair()
    return private_path, keyring_dir


def _ed_private(private_path):
    with open(private_path, "rb") as handle:
        return serialization.load_pem_private_key(handle.read(), password=None)


class _SignerEngine:
    """The collector engine's sign_manifest, faithfully (Ed25519 only)."""

    @staticmethod
    def sign_manifest(manifest, private_pem):
        key = serialization.load_pem_private_key(private_pem.encode(), password=None)
        return _make_signed_envelope(manifest, key)


def _signed(collector, manifest=None):
    manifest = manifest or {"format_version": 1, "iso_label": "pq"}
    return airgap_run_tick._sign_manifest_or_raw(_SignerEngine(), manifest)


def test_keypair_has_an_mldsa_half_in_the_pub(collector):
    private_path, _ = collector
    text = svc.get_collector_public_key_pem()
    raw = pq_cosign.pq_public_from_text(text)
    assert raw is not None and len(raw) == pq_cosign.PUBLIC_KEY_BYTES
    assert pq_cosign.load_key(pq_cosign.key_path_beside(private_path)) is not None
    # The Ed25519 fingerprint is what it always was.
    assert svc.get_collector_public_key_fingerprint() == svc.fingerprint_of_public_pem(
        pq_cosign.classical_pem_from_text(text)
    )


def test_existing_collector_gains_the_mldsa_half(tmp_path, monkeypatch):
    """A collector made before 28.18 (Ed25519 only) gets the ML-DSA key and the
    second block on its next ensure, and keeps its Ed25519 key."""
    private_path = str(tmp_path / "collector-ed25519.pem")
    monkeypatch.setattr(
        svc.config_module, "get_airgap_signing_key_file", lambda: private_path
    )
    monkeypatch.setattr(svc, "_ensure_pq_half", lambda *a: None)
    svc.ensure_collector_keypair()
    before = Path(private_path).read_bytes()
    assert pq_cosign.pq_public_from_text(svc.get_collector_public_key_pem()) is None
    monkeypatch.undo()
    monkeypatch.setattr(
        svc.config_module, "get_airgap_signing_key_file", lambda: private_path
    )
    svc.ensure_collector_keypair()
    assert Path(private_path).read_bytes() == before
    assert pq_cosign.pq_public_from_text(svc.get_collector_public_key_pem()) is not None


def test_envelope_carries_both_signatures_and_verifies(collector):
    _, keyring_dir = collector
    envelope = _signed(collector)
    assert envelope["signature_algorithm"] == "ed25519"
    assert envelope["pq_signature_algorithm"] == "ML-DSA-87"
    svc.import_trusted_collector("lab", svc.get_collector_public_key_pem())
    stored = Path(keyring_dir, "lab.pub").read_text()
    assert pq_cosign.pq_public_from_text(stored) is not None
    manifest = tick.verify_envelope_against_keyring(
        _StubRepoEngine(), json.loads(json.dumps(envelope)), keyring_dir, strict=True
    )
    assert manifest["iso_label"] == "pq"


def test_tampered_pq_signature_refuses_media_though_ed25519_verifies(collector):
    _, keyring_dir = collector
    envelope = _signed(collector)
    svc.import_trusted_collector("lab", svc.get_collector_public_key_pem())
    other = pq_cosign.load_or_create_key(f"{keyring_dir}/../other-mldsa.key")
    envelope["pq_signature"] = pq_cosign.sign(
        other, svc.PQ_MANIFEST_CONTEXT, svc._manifest_bytes(envelope["manifest"])
    )
    with pytest.raises(_StubRepoEngine.MediaVerificationError, match="ML-DSA-87"):
        tick.verify_envelope_against_keyring(
            _StubRepoEngine(), envelope, keyring_dir, strict=True
        )


def test_garbled_pq_signature_is_refused(collector):
    _, keyring_dir = collector
    envelope = _signed(collector)
    svc.import_trusted_collector("lab", svc.get_collector_public_key_pem())
    bad = copy.deepcopy(envelope)
    bad["pq_signature"] = "AAAA"
    with pytest.raises(_StubRepoEngine.MediaVerificationError):
        tick.verify_envelope_against_keyring(
            _StubRepoEngine(), bad, keyring_dir, strict=True
        )
    bad = copy.deepcopy(envelope)
    bad["pq_signature_algorithm"] = "SLH-DSA"
    with pytest.raises(_StubRepoEngine.MediaVerificationError):
        tick.verify_envelope_against_keyring(
            _StubRepoEngine(), bad, keyring_dir, strict=True
        )


def test_classical_only_media_is_accepted_in_the_window(collector):
    """Media from a collector without the layer (no pq fields)."""
    private_path, keyring_dir = collector
    svc.import_trusted_collector("lab", svc.get_collector_public_key_pem())
    envelope = _make_signed_envelope(
        {"format_version": 1, "iso_label": "old"}, _ed_private(private_path)
    )
    manifest = tick.verify_envelope_against_keyring(
        _StubRepoEngine(), envelope, keyring_dir, strict=True
    )
    assert manifest["iso_label"] == "old"


def test_classical_only_refused_once_required(collector, monkeypatch):
    private_path, keyring_dir = collector
    svc.import_trusted_collector("lab", svc.get_collector_public_key_pem())
    monkeypatch.setattr(svc, "REQUIRE_PQ_MANIFEST_SIGNATURE", True)
    envelope = _make_signed_envelope({"format_version": 1}, _ed_private(private_path))
    with pytest.raises(_StubRepoEngine.MediaVerificationError):
        tick.verify_envelope_against_keyring(
            _StubRepoEngine(), envelope, keyring_dir, strict=True
        )


def test_repository_trusting_an_old_ed25519_only_key_accepts_new_media(collector):
    """A key imported before 28.18 has no ML-DSA block: the post-quantum
    signature cannot be judged, Ed25519 decides (the window)."""
    _, keyring_dir = collector
    envelope = _signed(collector)
    svc.import_trusted_collector(
        "old", pq_cosign.classical_pem_from_text(svc.get_collector_public_key_pem())
    )
    manifest = tick.verify_envelope_against_keyring(
        _StubRepoEngine(), envelope, keyring_dir, strict=True
    )
    assert manifest["iso_label"] == "pq"


def test_unsigned_manifest_is_left_alone(collector):
    assert svc.add_pq_signature({"format_version": 1}) == {"format_version": 1}
    assert svc.add_pq_signature(None) is None
