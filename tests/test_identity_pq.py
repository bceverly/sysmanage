# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The server's ML-DSA-87 identity key and its signature (ROADMAP 28.18).

The agent pins this key on first sight and requires its signature on every
later re-pin, so the key must be stable across calls and restarts, private
(0600), and its signature must cover exactly the statement bytes.
"""

# pylint: disable=protected-access

import base64
import os
import stat

import pytest

from backend.security import agent_mtls, identity_pq

mldsa = pytest.importorskip("cryptography.hazmat.primitives.asymmetric.mldsa")
try:
    mldsa.MLDSA87PrivateKey.generate()
except Exception:  # pylint: disable=broad-except
    # The module imports even where the OpenSSL behind cryptography has no
    # ML-DSA (FreeBSD ports and NetBSD pkgsrc, on OpenSSL 3.0).
    pytest.skip("this cryptography's OpenSSL has no ML-DSA", allow_module_level=True)


@pytest.fixture(autouse=True)
def _fresh_key(tmp_path, monkeypatch):
    monkeypatch.setattr(
        identity_pq, "key_path", lambda: tmp_path / identity_pq.KEY_FILE
    )


def _public(document) -> "mldsa.MLDSA87PublicKey":
    return mldsa.MLDSA87PublicKey.from_public_bytes(
        base64.b64decode(document["pq_public_key"])
    )


def test_identity_document_carries_a_valid_mldsa_signature():
    document = agent_mtls.identity_document(["ab" * 32])
    assert document["pq_algorithm"] == "ML-DSA-87"
    _public(document).verify(
        base64.b64decode(document["pq_signature"]),
        base64.b64decode(document["statement"]),
    )


def test_the_key_is_stable_so_agents_can_pin_it():
    first = agent_mtls.identity_document(["ab" * 32])["pq_public_key"]
    second = agent_mtls.identity_document(["cd" * 32])["pq_public_key"]
    assert first == second


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_the_key_file_is_private():
    identity_pq.load_or_create_key()
    mode = stat.S_IMODE(identity_pq.key_path().stat().st_mode)
    assert mode == 0o600


def test_a_wrong_key_type_in_the_file_is_not_used(tmp_path):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    identity_pq.key_path().write_bytes(
        Ed25519PrivateKey.generate().private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    assert identity_pq.sign_statement(b"x") is None


def test_a_library_without_mldsa_leaves_the_document_classical(monkeypatch):
    monkeypatch.setattr(identity_pq, "_mldsa", lambda: None)
    document = agent_mtls.identity_document(["ab" * 32])
    assert "pq_signature" not in document and "signature" in document
