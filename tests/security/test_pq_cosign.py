# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The ML-DSA-87 signature beside a classical one (backend/security/pq_cosign.py,
ROADMAP 28.18): the two-block key text, key files, and the dual-accept rules
(classical-only accepted in the window, a present-but-bad signature refused)."""

# pylint: disable=missing-function-docstring

import base64
import os
import sys

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from backend.security import pq_channel, pq_cosign

pytestmark = pytest.mark.skipif(
    pq_channel.modules() is None, reason="no ML-DSA on this host"
)

CTX = b"test-context-v1\n"


def _ed_pem() -> str:
    return (
        Ed25519PrivateKey.generate()
        .public_key()
        .public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        .decode()
    )


def _key(tmp_path, name="k"):
    return pq_cosign.load_or_create_key(str(tmp_path / f"{name}-mldsa.key"))


def test_public_pem_is_standard_spki(tmp_path):
    key = _key(tmp_path)
    pem = pq_cosign.public_pem(pq_cosign.public_raw(key))
    loaded = serialization.load_pem_public_key(pem.encode())
    assert loaded.public_bytes_raw() == pq_cosign.public_raw(key)


def test_two_block_text_round_trips_and_old_readers_see_ed25519(tmp_path):
    key = _key(tmp_path)
    raw = pq_cosign.public_raw(key)
    ed = _ed_pem()
    text = pq_cosign.key_text(ed, raw)
    assert pq_cosign.pq_public_from_text(text) == raw
    assert pq_cosign.classical_pem_from_text(text).strip() == ed.strip()
    # What a server older than the layer does: the first block only.
    old = serialization.load_pem_public_key(text.encode())
    assert (
        old.public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        ).decode()
        == ed
    )
    # Bytes in, bytes out.
    assert isinstance(pq_cosign.classical_pem_from_text(text.encode()), bytes)


def test_classical_only_text_is_unchanged():
    ed = _ed_pem()
    assert pq_cosign.classical_pem_from_text(ed) == ed
    assert pq_cosign.pq_public_from_text(ed) is None
    assert pq_cosign.pq_public_from_text("garbage") is None
    assert pq_cosign.pq_public_from_text(None) is None


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes")
def test_key_file_is_private_and_stable(tmp_path):
    path = str(tmp_path / "x-mldsa.key")
    first = pq_cosign.load_or_create_key(path)
    assert oct(os.stat(path).st_mode & 0o777) == "0o600"
    again = pq_cosign.load_or_create_key(path)
    assert pq_cosign.public_raw(first) == pq_cosign.public_raw(again)


def test_key_path_beside():
    assert pq_cosign.key_path_beside("/a/collector-ed25519.pem") == (
        "/a/collector-ed25519-mldsa.key"
    )


def test_ensure_key_beside_adds_block_once(tmp_path):
    private = tmp_path / "id.pem"
    public = tmp_path / "id.pub"
    private.write_text("unused")
    ed = _ed_pem()
    public.write_text(ed)
    writes = []

    def write(path, data, mode):
        writes.append(path)
        with open(path, "wb") as handle:
            handle.write(data)

    raw = pq_cosign.ensure_key_beside(str(private), str(public), write)
    text = public.read_text()
    assert pq_cosign.pq_public_from_text(text) == raw
    assert pq_cosign.classical_pem_from_text(text).strip() == ed.strip()
    pq_cosign.ensure_key_beside(str(private), str(public), write)
    assert len(writes) == 1


def test_good_signature_verifies(tmp_path):
    key = _key(tmp_path)
    sig = pq_cosign.sign(key, CTX, b"message")
    assert (
        pq_cosign.check(pq_cosign.public_raw(key), sig, CTX, b"message", what="t")
        == pq_cosign.VERIFIED
    )


def test_bad_signature_is_refused(tmp_path):
    key = _key(tmp_path)
    sig = pq_cosign.sign(key, CTX, b"message")
    with pytest.raises(pq_cosign.PQSignatureError):
        pq_cosign.check(pq_cosign.public_raw(key), sig, CTX, b"tampered", what="t")
    # Another context (domain separation) is a different message.
    with pytest.raises(pq_cosign.PQSignatureError):
        pq_cosign.check(
            pq_cosign.public_raw(key), sig, b"other\n", b"message", what="t"
        )


def test_signature_by_another_key_is_refused(tmp_path):
    signer = _key(tmp_path, "a")
    pinned = _key(tmp_path, "b")
    sig = pq_cosign.sign(signer, CTX, b"m")
    with pytest.raises(pq_cosign.PQSignatureError):
        pq_cosign.check(pq_cosign.public_raw(pinned), sig, CTX, b"m", what="t")


@pytest.mark.parametrize(
    "sig",
    ["not base64!", base64.b64encode(b"short").decode(), 12345],
)
def test_malformed_signature_is_refused_even_unpinned(sig):
    with pytest.raises(pq_cosign.PQSignatureError):
        pq_cosign.check(None, sig, CTX, b"m", what="t")


def test_transition_window_accepts_classical_only(tmp_path):
    key = _key(tmp_path)
    raw = pq_cosign.public_raw(key)
    assert pq_cosign.check(raw, None, CTX, b"m", what="t") == pq_cosign.UNSIGNED
    sig = pq_cosign.sign(key, CTX, b"m")
    assert pq_cosign.check(None, sig, CTX, b"m", what="t") == pq_cosign.UNPINNED


def test_required_refuses_missing_and_unpinned(tmp_path):
    key = _key(tmp_path)
    raw = pq_cosign.public_raw(key)
    with pytest.raises(pq_cosign.PQSignatureError):
        pq_cosign.check(raw, None, CTX, b"m", what="t", required=True)
    sig = pq_cosign.sign(key, CTX, b"m")
    with pytest.raises(pq_cosign.PQSignatureError):
        pq_cosign.check(None, sig, CTX, b"m", what="t", required=True)
    assert (
        pq_cosign.check(raw, sig, CTX, b"m", what="t", required=True)
        == pq_cosign.VERIFIED
    )


def test_host_without_mldsa_cannot_judge(tmp_path, monkeypatch):
    key = _key(tmp_path)
    raw = pq_cosign.public_raw(key)
    sig = pq_cosign.sign(key, CTX, b"m")
    monkeypatch.setattr(pq_cosign.pq_channel, "modules", lambda: None)
    assert pq_cosign.check(raw, sig, CTX, b"m", what="t") == pq_cosign.UNSUPPORTED
    with pytest.raises(pq_cosign.PQSignatureError):
        pq_cosign.check(raw, sig, CTX, b"m", what="t", required=True)
    assert pq_cosign.load_or_create_key(str(tmp_path / "none-mldsa.key")) is None
