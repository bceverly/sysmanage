# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Reading the certificate this server presents (28.29)."""

import socket
import ssl
import sys
import threading
import warnings

from pathlib import Path

import pytest
from cryptography import x509

from backend.security import server_certificate as reader
from tests import server_cert_factory as factory

# RSA-1024 signed with SHA-1: cryptography no longer signs with SHA-1, so this
# nosemgrep: openssl-insecure-flags -- describes how the deliberately weak legacy fixture was made once, nothing runs it
# one was made once with `openssl req -x509 -newkey rsa:1024 -sha1`.
LEGACY = Path(__file__).parent / "fixtures" / "server_certificate" / "rsa1024-sha1.pem"


def _legacy() -> x509.Certificate:
    return x509.load_pem_x509_certificate(LEGACY.read_bytes())


def _has_mldsa() -> bool:
    try:
        factory.key("mldsa65")
        return True
    except Exception:  # pylint: disable=broad-exception-caught
        return False


@pytest.mark.parametrize(
    "kind,key_type,bits,curve",
    [
        ("rsa2048", "RSA", 2048, None),
        ("p256", "ECDSA", 256, "secp256r1"),
        ("p384", "ECDSA", 384, "secp384r1"),
        ("ed25519", "Ed25519", 256, None),
    ],
)
def test_classical_keys_are_named_with_their_size(kind, key_type, bits, curve):
    cert = factory.certificate(factory.key(kind))
    info = reader.describe(cert, factory.NOW)
    assert info["key"]["type"] == key_type
    assert info["key"]["bits"] == bits
    assert info["key"].get("curve") == curve
    assert info["key"]["family"] == reader.CLASSICAL
    assert info["signature_family"] == reader.CLASSICAL
    assert info["weaknesses"] == []
    assert reader.leaf_strength(info) == reader.CLASSICAL


def test_rsa_1024_with_sha1_is_below_guidance():
    info = reader.describe(_legacy(), factory.NOW)
    assert set(info["weaknesses"]) == {"rsa_small", "weak_hash"}
    assert info["signature_hash"] == "sha1"


def test_a_dsa_key_is_a_weakness_and_reading_it_warns_nothing():
    """cryptography 51 deprecates its dsa module: making the fixture key may
    warn, describing the certificate must not (warnings are errors here)."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        # pylint: disable-next=import-outside-toplevel
        from cryptography.hazmat.primitives.asymmetric import dsa

        # The test needs a weak DSA key: it proves DSA is reported as a
        # weakness, so both DSA rules (use, key size) are expected here.
        # nosemgrep
        dsa_key = dsa.generate_private_key(key_size=2048)
    cert = factory.certificate(dsa_key, signer=factory.key("rsa2048"))
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        info = reader.describe(cert, factory.NOW)
    assert info["key"] == {"family": reader.CLASSICAL, "type": "DSA", "bits": 2048}
    assert info["weaknesses"] == ["dsa"]


@pytest.mark.skipif(not _has_mldsa(), reason="cryptography/OpenSSL here has no ML-DSA")
def test_an_ml_dsa_certificate_is_post_quantum():
    cert = factory.certificate(factory.key("mldsa65"))
    info = reader.describe(cert, factory.NOW)
    assert info["signature_algorithm"] == "ML-DSA-65"
    assert info["signature_family"] == reader.POST_QUANTUM
    assert info["key"] == {"family": reader.POST_QUANTUM, "type": "ML-DSA-65"}
    assert reader.leaf_strength(info) == reader.POST_QUANTUM


@pytest.mark.skipif(not _has_mldsa(), reason="cryptography/OpenSSL here has no ML-DSA")
def test_an_ml_dsa_key_signed_classically_is_still_classical():
    ca = factory.key("p256")
    cert = factory.certificate(factory.key("mldsa65"), issuer="CA", signer=ca)
    assert reader.leaf_strength(reader.describe(cert)) == reader.CLASSICAL


def test_ml_dsa_composite_and_mtc_oids_are_recognized_without_a_certificate():
    for oid, name in reader.ML_DSA.items():
        assert name.startswith("ML-DSA-")
        assert oid.startswith("2.16.840.1.101.3.4.3.")
    composite = reader._composite_name  # pylint: disable=protected-access
    assert composite("1.3.6.1.5.5.7.6.40")  # RFC 10073 MLDSA44-ECDSA-P256
    assert composite("1.3.6.1.5.5.7.6.3") is None  # not in the composite range
    assert composite("1.3.6.1.5.5.7.6.67") is None  # the MTC proof, not composite
    assert composite("2.16.840.1.114027.80.8.1.21")  # an earlier draft's arc
    assert reader.MTC_OIDS == {"1.3.6.1.5.5.7.6.67": "Merkle Tree Certificate proof"}
    families = {
        "post_quantum": {
            "signature_family": "post_quantum",
            "key": {"family": "post_quantum"},
        },
        "composite": {"signature_family": "composite", "key": {"family": "composite"}},
        "mtc": {"signature_family": "mtc", "key": {"family": "post_quantum"}},
        "unknown": {"signature_family": "unknown", "key": {"family": "unknown"}},
    }
    assert reader.leaf_strength(families["post_quantum"]) == reader.POST_QUANTUM
    assert reader.leaf_strength(families["composite"]) == reader.POST_QUANTUM
    assert reader.leaf_strength(families["mtc"]) == reader.POST_QUANTUM
    assert reader.leaf_strength(families["unknown"]) == reader.UNKNOWN


def test_a_chain_is_analyzed_leaf_first_and_the_root_signature_is_ignored():
    leaf, intermediate, _ = factory.chain()
    root = _legacy()
    report = reader.analyze([leaf, intermediate, root], "handshake", factory.NOW)
    assert report["leaf"]["issuer_cn"] == "R11"
    assert report["leaf"]["issuer_org"] == "Let's Encrypt"
    assert [c["subject_cn"] for c in report["chain"]] == ["R11", "legacy.example.test"]
    # The self-signed root's weak key and SHA-1 are not a finding: clients
    # never check a root's own signature.
    assert report["weaknesses"] == []
    assert report["acme"] == "likely"
    assert report["strength"] == reader.CLASSICAL


def test_a_weak_intermediate_is_a_finding():
    ca_key = factory.key("rsa1024")
    intermediate = factory.certificate(
        ca_key, subject="Weak CA", issuer="Root", days=900
    )
    leaf = factory.certificate(factory.key("p256"), issuer="Weak CA", signer=ca_key)
    report = reader.analyze([leaf, intermediate], "file", factory.NOW)
    assert report["weaknesses"] == [{"position": 1, "code": "rsa_small"}]
    # A self-signed leaf is checked like any leaf.
    alone = reader.analyze([_legacy()], "file", factory.NOW)
    assert {item["code"] for item in alone["weaknesses"]} == {"rsa_small", "weak_hash"}


def test_the_acme_guess_is_only_a_guess():
    long_lived = factory.certificate(
        factory.key("p256"), issuer="Corp CA", signer=factory.key("p256"), days=397
    )
    short = factory.certificate(
        factory.key("p256"), issuer="Corp CA", signer=factory.key("p256"), days=60
    )
    self_signed = factory.certificate(factory.key("p256"), days=30)
    assert reader.acme_guess(long_lived)[0] == "unlikely"
    assert reader.acme_guess(short)[0] == "possible"
    assert reader.acme_guess(self_signed)[0] == "unlikely"


def test_configured_files_are_read_in_order_and_must_exist(tmp_path, monkeypatch):
    leaf, intermediate, _ = factory.chain()
    bundle = tmp_path / "fullchain.pem"
    bundle.write_bytes(factory.pem(leaf, intermediate))
    monkeypatch.delenv("SNAP_DATA", raising=False)
    monkeypatch.setattr(reader, "CERT_FILE_CANDIDATES", ())
    config = {
        "security": {"server_certificate_file": str(bundle)},
        "api": {"certFile": str(tmp_path / "missing.pem")},
    }
    assert reader.configured_files(config) == [str(bundle)]
    assert reader.load_file(str(bundle)) == [leaf, intermediate]
    chain, completed = reader.complete_from_files(leaf, [str(bundle)])
    assert completed and chain == [leaf, intermediate]
    other, _, _ = factory.chain()
    assert reader.complete_from_files(other, [str(bundle)]) == ([other], False)


def _serve_once(tmp_path, leaf, intermediate, leaf_key):
    cert_file = tmp_path / "chain.pem"
    key_file = tmp_path / "key.pem"
    cert_file.write_bytes(factory.pem(leaf, intermediate))
    key_file.write_bytes(factory.key_pem(leaf_key))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(cert_file), str(key_file))
    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]

    def serve():
        conn, _ = listener.accept()
        try:
            with context.wrap_socket(conn, server_side=True) as tls:
                tls.recv(1)
        except (OSError, ssl.SSLError):
            pass
        finally:
            listener.close()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    return port, thread


def test_the_handshake_reads_what_the_listener_presents(tmp_path):
    leaf, intermediate, leaf_key = factory.chain()
    port, thread = _serve_once(tmp_path, leaf, intermediate, leaf_key)
    ders = reader.handshake("127.0.0.1", port, "console.example.test")
    thread.join(timeout=5)
    got = [x509.load_der_x509_certificate(der) for der in ders]
    assert got[0] == leaf
    if sys.version_info >= (3, 13):
        assert got == [leaf, intermediate]  # the whole chain the server sent


def test_a_handshake_to_nothing_raises_oserror():
    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    listener.close()
    with pytest.raises(OSError):
        reader.handshake("127.0.0.1", port, "nothing.test", timeout=2)


def test_the_unverified_handshake_only_ever_goes_to_loopback():
    """The handshake reads our own chain without verifying it (28.4): it must
    never become a way to talk to another machine unverified."""
    with pytest.raises(ValueError, match="loopback"):
        reader.handshake("192.0.2.10", 443, "console.example.test", timeout=1)
    with pytest.raises(ValueError):
        reader.handshake("console.example.test", 443, "console.example.test")
