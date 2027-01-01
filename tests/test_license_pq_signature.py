# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The ML-DSA-87 signature on a Pro+ license key (backend/licensing/license_pq.py).

The license server signs ``header.payload`` with ECDSA P-521, as before, and
puts an ML-DSA-87 signature in the header's ``pq`` entry.  Each tamper test
below keeps a GENUINE ECDSA signature (re-signed by the test, as an attacker
who broke ECDSA would), so only the post-quantum layer can refuse it.  The
signer's format is re-derived here rather than imported from the Pro+ repo.
"""

import base64
import json
import time

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from backend.licensing import license_pq, validator
from backend.security import pq_channel

if not pq_channel.supported():
    pytest.skip("no ML-DSA here", allow_module_level=True)

MLDSA = pq_channel.modules()[1]


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _payload(lic="lic-1", tier="enterprise"):
    now = int(time.time())
    return {
        "lic": lic,
        "cust": "c1",
        "org": "Example",
        "tier": tier,
        "features": [],
        "modules": [],
        "iat": now,
        "exp": now + 86400 * 365,
    }


def _make(ec_key, pq_key=None, payload=None, pq_override=None):
    """A license key as the Pro+ license server writes it."""
    header = {"alg": "ES512", "typ": "LIC"}
    payload_b64 = _b64url(
        json.dumps(payload or _payload(), separators=(",", ":")).encode()
    )
    if pq_override is not None:
        header["pq"] = pq_override
    elif pq_key is not None:
        raw = pq_key.public_key().public_bytes_raw()
        header["pq"] = {
            "alg": "ML-DSA-87",
            "kid": license_pq.key_id(raw),
            "sig": _b64url(pq_key.sign(license_pq.signed_bytes(header, payload_b64))),
        }
    header_b64 = _b64url(json.dumps(header, separators=(",", ":")).encode())
    message = f"{header_b64}.{payload_b64}".encode()
    signature = ec_key.sign(message, ec.ECDSA(hashes.SHA512()))
    return f"{header_b64}.{payload_b64}.{_b64url(signature)}"


def _pem(ec_key) -> str:
    return (
        ec_key.public_key()
        .public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        .decode()
    )


def _header(key: str) -> dict:
    return json.loads(validator.decode_base64url(key.split(".")[0]))


@pytest.fixture(name="keys")
def _keys(monkeypatch):
    """(ECDSA key, its PEM, trusted ML-DSA key); the ECDSA key counts as pinned."""
    ec_key = ec.generate_private_key(ec.SECP521R1())
    pq_key = MLDSA.MLDSA87PrivateKey.generate()
    monkeypatch.setattr(
        license_pq,
        "_TRUSTED_PQ_KEYS",
        [base64.b64encode(pq_key.public_key().public_bytes_raw()).decode()],
    )
    monkeypatch.setattr(license_pq, "REQUIRE_PQ_SIGNATURE", False)
    monkeypatch.setattr(validator, "is_pinned", lambda pem: True)
    return ec_key, _pem(ec_key), pq_key


def _valid(key, pem) -> bool:
    return validator.validate_license(key, pem).valid


def test_dual_signed_license_verifies(keys):
    ec_key, pem, pq_key = keys
    assert _valid(_make(ec_key, pq_key), pem)


def test_dual_signed_license_verifies_once_required(keys, monkeypatch):
    ec_key, pem, pq_key = keys
    monkeypatch.setattr(license_pq, "REQUIRE_PQ_SIGNATURE", True)
    assert _valid(_make(ec_key, pq_key), pem)


def test_the_layer_does_not_break_the_ecdsa_check_older_servers_run(keys):
    """An older server verifies ECDSA over header.payload and checks alg only."""
    ec_key, pem, pq_key = keys
    key = _make(ec_key, pq_key)
    header, _, signature = validator.parse_license_key(key)
    assert header["alg"] == "ES512"
    assert validator.verify_signature(key, header, signature, pem)


def test_ecdsa_only_license_is_accepted_during_the_window(keys):
    ec_key, pem, _pq = keys
    assert _valid(_make(ec_key), pem)


def test_stripped_mldsa_signature_is_refused_once_required(keys, monkeypatch):
    """Drop the pq entry and re-sign ECDSA over what is left."""
    ec_key, pem, _pq = keys
    monkeypatch.setattr(license_pq, "REQUIRE_PQ_SIGNATURE", True)
    result = validator.validate_license(_make(ec_key), pem)
    assert not result.valid
    assert result.error == validator.LICENSE_BAD_SIGNATURE


def test_operator_test_key_is_not_held_to_the_requirement(keys, monkeypatch):
    """A license.public_key_path key an operator chose (not pinned) keeps working."""
    ec_key, pem, _pq = keys
    monkeypatch.setattr(license_pq, "REQUIRE_PQ_SIGNATURE", True)
    monkeypatch.setattr(validator, "is_pinned", lambda pem: False)
    assert _valid(_make(ec_key), pem)


def test_mldsa_signature_from_an_untrusted_key_is_refused(keys):
    ec_key, pem, _pq = keys
    other = MLDSA.MLDSA87PrivateKey.generate()
    assert not _valid(_make(ec_key, other), pem)


def test_mldsa_signature_swapped_in_from_another_license_is_refused(keys):
    """A genuine ML-DSA signature, but over another license's payload."""
    ec_key, pem, pq_key = keys
    cheap = _make(ec_key, pq_key, _payload("lic-2", "professional"))
    stolen = _header(cheap)["pq"]
    forged = _make(ec_key, payload=_payload("lic-2", "enterprise"), pq_override=stolen)
    assert not _valid(forged, pem)


def test_header_fields_are_bound_to_the_mldsa_signature(keys):
    """The pq signature covers the header too: changing typ breaks it."""
    ec_key, pem, pq_key = keys
    payload_b64 = _b64url(json.dumps(_payload(), separators=(",", ":")).encode())
    header = {"alg": "ES512", "typ": "LIC"}
    sig = pq_key.sign(license_pq.signed_bytes(header, payload_b64))
    header = {
        "alg": "ES512",
        "typ": "OTHER",
        "pq": {"alg": "ML-DSA-87", "sig": _b64url(sig)},
    }
    header_b64 = _b64url(json.dumps(header, separators=(",", ":")).encode())
    message = f"{header_b64}.{payload_b64}".encode()
    ecdsa = _b64url(ec_key.sign(message, ec.ECDSA(hashes.SHA512())))
    assert not _valid(f"{header_b64}.{payload_b64}.{ecdsa}", pem)


def test_corrupted_mldsa_signature_is_refused(keys):
    ec_key, pem, pq_key = keys
    layer = _header(_make(ec_key, pq_key))["pq"]
    raw = bytearray(validator.decode_base64url(layer["sig"]))
    raw[10] ^= 0x01
    layer["sig"] = _b64url(bytes(raw))
    assert not _valid(_make(ec_key, pq_override=layer), pem)


@pytest.mark.parametrize(
    "layer",
    [
        "not a dict",
        {"alg": "Ed25519", "sig": "AAAA"},
        {"alg": "ML-DSA-87"},
        {"alg": "ML-DSA-87", "sig": 5},
        {"alg": "ML-DSA-87", "sig": "!!!"},
        {"alg": "ML-DSA-87", "sig": _b64url(b"short")},
    ],
)
def test_malformed_layers_are_refused(keys, layer):
    ec_key, pem, _pq = keys
    assert not _valid(_make(ec_key, pq_override=layer), pem)


def test_tampered_payload_still_fails_on_ecdsa(keys):
    ec_key, pem, pq_key = keys
    header_b64, _, sig = _make(ec_key, pq_key).split(".")
    other = _b64url(json.dumps(_payload(tier="enterprise_plus")).encode())
    assert not _valid(f"{header_b64}.{other}.{sig}", pem)


def test_build_without_a_trusted_key_relies_on_ecdsa_until_required(keys, monkeypatch):
    ec_key, pem, pq_key = keys
    monkeypatch.setattr(license_pq, "_TRUSTED_PQ_KEYS", [])
    key = _make(ec_key, pq_key)
    assert _valid(key, pem)
    monkeypatch.setattr(license_pq, "REQUIRE_PQ_SIGNATURE", True)
    assert not _valid(key, pem)


def test_server_without_mldsa_relies_on_ecdsa_until_required(keys, monkeypatch):
    ec_key, pem, pq_key = keys
    monkeypatch.setattr(pq_channel, "modules", lambda: None)
    key = _make(ec_key, pq_key)
    assert _valid(key, pem)
    monkeypatch.setattr(license_pq, "REQUIRE_PQ_SIGNATURE", True)
    assert not _valid(key, pem)


def test_an_unusable_anchor_does_not_disable_a_good_one(keys, monkeypatch):
    ec_key, pem, pq_key = keys
    good = license_pq._TRUSTED_PQ_KEYS[0]  # pylint: disable=protected-access
    monkeypatch.setattr(license_pq, "_TRUSTED_PQ_KEYS", ["AAAA", good])
    assert _valid(_make(ec_key, pq_key), pem)


def test_the_shipped_build_requires_the_post_quantum_layer():
    """Flipped 2026-12-29, after every license in use was reissued with the
    layer and the old ones were revoked: a pinned-key license without a valid
    ML-DSA signature is refused."""
    assert license_pq.REQUIRE_PQ_SIGNATURE is True
    for encoded in license_pq._TRUSTED_PQ_KEYS:  # pylint: disable=protected-access
        assert len(base64.b64decode(encoded)) == 2592
