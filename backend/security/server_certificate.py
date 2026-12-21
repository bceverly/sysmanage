# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The certificate this server's public listener presents (28.29).

WHAT IT READS
-------------
nginx is the only public listener, on this host (see agent_mtls).  The chain
is read by a TLS handshake to it on loopback with the console's public name
as SNI -- what agents and browsers are served.  When no handshake is possible
(plain HTTP, nginx down, the name unknown) the configured certificate files
are parsed instead.  Python before 3.13 cannot return the chain a server sent,
only its leaf: the rest then comes from the file whose leaf matches.

WHAT IT CANNOT SEE
------------------
* A Merkle Tree Certificate is served only to a client that asks for one
  (negotiated in the handshake); a plain handshake gets the classical
  fallback.  Its proof "signature" is recognized by ``id-alg-mtcProof``
  (1.3.6.1.5.5.7.6.67), the value draft-ietf-plants-merkle-tree-certs-09
  asks IANA for: not final as of December 2026, and earlier experiments used
  other identifiers.  An MTC's issuer is a trust anchor ID, not a readable
  name, so matching it to a vendor needs the vendor list's patterns to say so.
* Composite ML-DSA is recognized by RFC 10073's OIDs (1.3.6.1.5.5.7.6.37 to
  .54) and by the Entrust arc earlier drafts used; a key cryptography cannot
  load is described by its algorithm OID only.

Nothing here trusts what it reads: the handshake is unverified by design
(the point is to describe the chain, valid or not).
"""

import ipaddress
import os
import socket
import ssl
import warnings
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, ed448, ed25519, rsa
from cryptography.utils import CryptographyDeprecationWarning
from cryptography.x509.oid import NameOID

# --- what an algorithm is ---------------------------------------------------

CLASSICAL = "classical"
POST_QUANTUM = "post_quantum"
COMPOSITE = "composite"
MTC = "mtc"
UNKNOWN = "unknown"
PQ_FAMILIES = frozenset({POST_QUANTUM, COMPOSITE, MTC})

ML_DSA = {
    "2.16.840.1.101.3.4.3.17": "ML-DSA-44",
    "2.16.840.1.101.3.4.3.18": "ML-DSA-65",
    "2.16.840.1.101.3.4.3.19": "ML-DSA-87",
}
# Composite ML-DSA (RFC 10073, November 2026): id-alg 37-54; earlier
# drafts used Entrust's arc.  Both counted as composite.
COMPOSITE_ARCS = ("1.3.6.1.5.5.7.6.", "2.16.840.1.114027.80.8.1.")
_COMPOSITE_RANGE = range(37, 55)
# Merkle Tree Certificates (draft-ietf-plants-merkle-tree-certs-09):
# id-alg-mtcProof as requested of IANA -- not yet final.  Any other unknown
# OID is reported as unknown, never as classical.
MTC_OIDS: Dict[str, str] = {
    "1.3.6.1.5.5.7.6.67": "Merkle Tree Certificate proof",
}
WEAK_HASHES = {"sha1": "SHA-1", "md5": "MD5"}
MIN_RSA_BITS = 2048
MIN_EC_BITS = 256

# Issuers that issue through ACME as their main channel.
ACME_ISSUERS = ("let's encrypt", "zerossl", "buypass", "ssl.com", "google trust")
SHORT_LIFETIME_DAYS = 100


def _composite_name(oid: str) -> Optional[str]:
    for arc in COMPOSITE_ARCS:
        if oid.startswith(arc):
            tail = oid[len(arc) :]
            if arc == COMPOSITE_ARCS[0] and not (
                tail.isdigit() and int(tail) in _COMPOSITE_RANGE
            ):
                return None
            return f"composite ML-DSA ({oid})"
    return None


def signature_family(cert: x509.Certificate) -> Tuple[str, str]:
    """(family, readable name) of the signature the issuer put on ``cert``."""
    oid = cert.signature_algorithm_oid.dotted_string
    if oid in ML_DSA:
        return POST_QUANTUM, ML_DSA[oid]
    if oid in MTC_OIDS:
        return MTC, MTC_OIDS[oid]
    composite = _composite_name(oid)
    if composite:
        return COMPOSITE, composite
    name = getattr(cert.signature_algorithm_oid, "_name", "") or oid
    if name == "Unknown OID":
        return UNKNOWN, oid
    return CLASSICAL, name


def _hash_name(cert: x509.Certificate) -> Optional[str]:
    try:
        algorithm = cert.signature_hash_algorithm
    except Exception:  # pylint: disable=broad-exception-caught
        return None  # unsupported, or a signature with no separate hash
    return algorithm.name if isinstance(algorithm, hashes.HashAlgorithm) else None


def key_description(cert: x509.Certificate) -> Dict:
    """``{family, type, bits, curve}`` of the subject's public key."""
    try:
        # cryptography 51 warns on loading a DSA key: a DSA key is reported
        # as a weakness below, the warning adds nothing.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", CryptographyDeprecationWarning)
            key = cert.public_key()
    except Exception:  # pylint: disable=broad-exception-caught
        key = None  # a key type cryptography cannot load (composite, new)
    if isinstance(key, rsa.RSAPublicKey):
        return {"family": CLASSICAL, "type": "RSA", "bits": key.key_size}
    if isinstance(key, ec.EllipticCurvePublicKey):
        return {
            "family": CLASSICAL,
            "type": "ECDSA",
            "bits": key.key_size,
            "curve": key.curve.name,
        }
    if isinstance(key, ed25519.Ed25519PublicKey):
        return {"family": CLASSICAL, "type": "Ed25519", "bits": 256}
    if isinstance(key, ed448.Ed448PublicKey):
        return {"family": CLASSICAL, "type": "Ed448", "bits": 456}
    name = type(key).__name__ if key is not None else ""
    # By name: cryptography 51 deprecates its dsa module, and touching
    # dsa.DSAPublicKey warns.
    if name == "DSAPublicKey":
        return {"family": CLASSICAL, "type": "DSA", "bits": key.key_size}
    for level in ("44", "65", "87"):
        if name.startswith(f"MLDSA{level}"):
            return {"family": POST_QUANTUM, "type": f"ML-DSA-{level}"}
    oid = _key_oid(cert)
    if oid in ML_DSA:
        return {"family": POST_QUANTUM, "type": ML_DSA[oid]}
    if oid and _composite_name(oid):
        return {"family": COMPOSITE, "type": _composite_name(oid)}
    return {"family": UNKNOWN, "type": oid or name or "unknown"}


def _key_oid(cert: x509.Certificate) -> Optional[str]:
    try:
        return cert.public_key_algorithm_oid.dotted_string
    except Exception:  # pylint: disable=broad-exception-caught
        return None


def _name_part(name: x509.Name, oid) -> Optional[str]:
    values = name.get_attributes_for_oid(oid)
    return str(values[0].value) if values else None


def _utc(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _not_after(cert: x509.Certificate) -> datetime:
    return _utc(getattr(cert, "not_valid_after_utc", None) or cert.not_valid_after)


def _not_before(cert: x509.Certificate) -> datetime:
    return _utc(getattr(cert, "not_valid_before_utc", None) or cert.not_valid_before)


def weaknesses(cert: x509.Certificate) -> List[str]:
    """Where ``cert`` falls below current classical guidance (NIST SP
    800-131A, the CA/Browser Forum baseline): an RSA key under 2048 bits, an
    EC key under 256, a DSA key, or a SHA-1 / MD5 signature."""
    found = []
    key = key_description(cert)
    if key["type"] == "RSA" and key.get("bits", 0) < MIN_RSA_BITS:
        found.append("rsa_small")
    if key["type"] == "ECDSA" and key.get("bits", 0) < MIN_EC_BITS:
        found.append("ec_small")
    if key["type"] == "DSA":
        found.append("dsa")
    if (_hash_name(cert) or "") in WEAK_HASHES:
        found.append("weak_hash")
    return found


def describe(cert: x509.Certificate, now: Optional[datetime] = None) -> Dict:
    """Everything the card shows about one certificate."""
    now = now or datetime.now(timezone.utc)
    family, signature = signature_family(cert)
    not_after = _not_after(cert)
    return {
        "subject": cert.subject.rfc4514_string(),
        "issuer": cert.issuer.rfc4514_string(),
        "subject_cn": _name_part(cert.subject, NameOID.COMMON_NAME),
        "issuer_cn": _name_part(cert.issuer, NameOID.COMMON_NAME),
        "issuer_org": _name_part(cert.issuer, NameOID.ORGANIZATION_NAME),
        "signature_algorithm": signature,
        "signature_oid": cert.signature_algorithm_oid.dotted_string,
        "signature_family": family,
        "signature_hash": _hash_name(cert),
        "key": key_description(cert),
        "not_before": _not_before(cert).isoformat(),
        "not_after": not_after.isoformat(),
        "days_left": (not_after - now).days,
        "self_signed": cert.issuer == cert.subject,
        "weaknesses": weaknesses(cert),
        "sha256": cert.fingerprint(hashes.SHA256()).hex(),
    }


def acme_guess(leaf: x509.Certificate) -> Tuple[str, str]:
    """(``likely`` | ``possible`` | ``unlikely``, why): a guess, never proof.
    Nothing in a certificate says how it was ordered."""
    issuer = leaf.issuer.rfc4514_string().lower().replace("\\", "")
    for name in ACME_ISSUERS:
        if name in issuer:
            return "likely", "issuer"
    lifetime = (_not_after(leaf) - _not_before(leaf)).days
    if lifetime <= SHORT_LIFETIME_DAYS and leaf.issuer != leaf.subject:
        return "possible", "lifetime"
    return "unlikely", "none"


def leaf_strength(leaf_info: Dict) -> str:
    """``post_quantum`` when both the key and the issuer's signature on the
    leaf are post-quantum (ML-DSA, composite, MTC); ``classical`` when
    either is classical; ``unknown`` when neither is recognized."""
    families = {leaf_info["signature_family"], leaf_info["key"]["family"]}
    if CLASSICAL in families:
        return CLASSICAL
    if families <= PQ_FAMILIES:
        return POST_QUANTUM
    return UNKNOWN


def analyze(chain: List[x509.Certificate], source: str, now=None) -> Dict:
    """The whole chain, leaf first, with what the banner needs."""
    certs = [describe(cert, now) for cert in chain]
    leaf = certs[0]
    acme, acme_reason = acme_guess(chain[0])
    weak = []
    for position, info in enumerate(certs):
        # A self-signed root's own signature is never checked by a client.
        if position and info["self_signed"]:
            continue
        weak.extend({"position": position, "code": code} for code in info["weaknesses"])
    return {
        "source": source,
        "leaf": leaf,
        "chain": certs[1:],
        "strength": leaf_strength(leaf),
        "acme": acme,
        "acme_reason": acme_reason,
        "weaknesses": weak,
    }


# --- reading it -------------------------------------------------------------

CERT_FILE_CANDIDATES = (
    "/etc/sysmanage/tls/server.crt",
    "/usr/local/etc/sysmanage/tls/server.crt",
    "/usr/pkg/etc/sysmanage/tls/server.crt",
    "C:/ProgramData/SysManage/tls/server.crt",
)


def configured_files(app_config: Optional[Dict] = None) -> List[str]:
    """Certificate files to read when no handshake is possible:
    ``security.server_certificate_file``, ``api.certFile``, then where each
    platform's nginx configuration points (render_nginx_configs.py)."""
    app_config = app_config or {}
    found = []
    security = app_config.get("security") or {}
    api = app_config.get("api") or {}
    for value in (security.get("server_certificate_file"), api.get("certFile")):
        if value:
            found.append(str(value))
    snap = os.environ.get("SNAP_DATA")
    if snap:
        found.append(os.path.join(snap, "tls", "server.crt"))
    found.extend(CERT_FILE_CANDIDATES)
    return [path for path in dict.fromkeys(found) if os.path.isfile(path)]


def load_file(path: str) -> List[x509.Certificate]:
    """Every certificate in a PEM (or single DER) file, in file order."""
    with open(path, "rb") as handle:
        data = handle.read()
    if b"-----BEGIN CERTIFICATE-----" in data:
        return x509.load_pem_x509_certificates(data)
    return [x509.load_der_x509_certificate(data)]


def handshake(address: str, port: int, server_name: str, timeout=5) -> List[bytes]:
    """DER certificates the server sends, leaf first (only the leaf before
    Python 3.13).  Raises OSError when it cannot connect, ValueError for an
    address that is not loopback."""
    # Describing our OWN front door's chain, valid or not: nothing is trusted
    # and nothing is sent, so the handshake is unverified on purpose.  Only
    # ever to loopback (nginx on this host), so it cannot become a way to
    # talk to another machine without checking who it is (28.4).
    if not ipaddress.ip_address(address).is_loopback:
        raise ValueError(f"not a loopback address: {address!r}")
    context = ssl.create_default_context()  # NOSONAR - unverified by design
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    # nosemgrep: sysmanage-unverified-tls -- loopback self-probe, reads our own chain
    context.check_hostname = False  # NOSONAR - see above
    # nosemgrep: sysmanage-unverified-tls -- loopback self-probe, reads our own chain
    context.verify_mode = ssl.CERT_NONE  # NOSONAR - see above
    with socket.create_connection(
        (address, port), timeout=timeout
    ) as sock, context.wrap_socket(sock, server_hostname=server_name) as tls:
        # Python 3.13+ hands back the whole chain the server sent.
        ders = []
        if hasattr(tls, "get_unverified_chain"):
            ders = list(tls.get_unverified_chain() or [])
        if not ders:
            leaf = tls.getpeercert(binary_form=True)
            ders = [leaf] if leaf else []
    return [bytes(der) for der in ders]


def complete_from_files(
    leaf: x509.Certificate, files: List[str]
) -> Tuple[List[x509.Certificate], bool]:
    """The chain for ``leaf`` from a configured file whose first certificate
    is the same certificate; ``([leaf], False)`` when none is."""
    for path in files:
        try:
            certs = load_file(path)
        except (OSError, ValueError):
            continue
        if certs and certs[0] == leaf:
            return certs, True
    return [leaf], False
