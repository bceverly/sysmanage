# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Certificates for the server-certificate tests (28.29), made on the fly."""

from datetime import datetime, timedelta, timezone

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa
from cryptography.x509.oid import NameOID

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)


def _name(common: str, org: str = None) -> x509.Name:
    parts = [x509.NameAttribute(NameOID.COMMON_NAME, common)]
    if org:
        parts.append(x509.NameAttribute(NameOID.ORGANIZATION_NAME, org))
    return x509.Name(parts)


def key(kind: str):
    """A private key: rsa1024, rsa2048, p256, p384, ed25519, mldsa65."""
    if kind.startswith("rsa"):
        return rsa.generate_private_key(public_exponent=65537, key_size=int(kind[3:]))
    if kind == "p256":
        # nosemgrep: insufficient-ec-key-size -- a P-256 test certificate on purpose: the tests grade certificate strength
        return ec.generate_private_key(ec.SECP256R1())
    if kind == "p384":
        return ec.generate_private_key(ec.SECP384R1())
    if kind == "ed25519":
        return ed25519.Ed25519PrivateKey.generate()
    if kind == "mldsa65":
        # pylint: disable-next=import-outside-toplevel
        from cryptography.hazmat.primitives.asymmetric import mldsa

        return mldsa.MLDSA65PrivateKey.generate()
    raise ValueError(kind)


def _hash_for(signer, digest):
    if isinstance(signer, (rsa.RSAPrivateKey, ec.EllipticCurvePrivateKey)):
        return digest or hashes.SHA256()
    return None  # Ed25519 / ML-DSA sign without a separate hash


# pylint: disable-next=too-many-arguments
def certificate(
    subject_key,
    subject="console.example.test",
    issuer="console.example.test",
    issuer_org=None,
    signer=None,
    digest=None,
    days=90,
):
    """A certificate for ``subject_key`` signed by ``signer`` (itself if None)."""
    signer = signer or subject_key
    builder = (
        x509.CertificateBuilder()
        .subject_name(_name(subject))
        .issuer_name(_name(issuer, issuer_org))
        .public_key(subject_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(NOW - timedelta(days=1))
        .not_valid_after(NOW + timedelta(days=days))
    )
    return builder.sign(signer, _hash_for(signer, digest))


def chain(leaf_kind="p256", ca_kind="rsa2048", issuer="R11", org="Let's Encrypt"):
    """(leaf, intermediate, leaf key): a leaf issued by an intermediate."""
    ca_key = key(ca_kind)
    intermediate = certificate(ca_key, subject=issuer, issuer="ISRG Root X1", days=900)
    leaf_key = key(leaf_kind)
    leaf = certificate(leaf_key, issuer=issuer, issuer_org=org, signer=ca_key)
    return leaf, intermediate, leaf_key


def pem(*certs) -> bytes:
    """The certificates as one PEM bundle."""
    return b"".join(c.public_bytes(serialization.Encoding.PEM) for c in certs)


def key_pem(private_key) -> bytes:
    """An unencrypted PKCS#8 PEM of ``private_key``."""
    return private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
