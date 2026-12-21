# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A Mac's volume owner password, encrypted to that Mac's own key.

The password leaves the server only inside a signed command, and commands
are stored twice on the way: in the server's message queue (PostgreSQL) and
in the agent's own queue database on the Mac's disk.  So it is never sent in
clear: it is encrypted to the public key of the host's client certificate,
whose private half the agent made itself and never sent anywhere (25.10,
``POST /api/agent/certificate`` signs the agent's request).  Only that agent
can read it; the queue rows, the agent's database and any log hold
ciphertext.

Scheme (ECIES): an ephemeral key on the certificate's curve, ECDH with the
certificate's public key, HKDF-SHA256 to a 256-bit key, AES-256-GCM.  The
plaintext is ``username NUL password`` (UTF-8), not JSON, so the agent never
has to hold the password in a Python ``str``.

Only an elliptic-curve certificate is used: the certificates the server once
made for itself at approval (RSA, the private key discarded) are not keys the
agent holds.  A host without a current EC certificate gets no password; the
caller says why.
"""

import base64
import os
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

VERSION = 1
ALGORITHM = "ECDH-ES+HKDF-SHA256+A256GCM"
# HKDF info and the AEAD's associated data: the agent uses the same bytes
# (sysmanage-agent src/security/volume_owner_crypto.py).
CONTEXT = b"sysmanage volume owner v1"
_CURVES = ("secp256r1", "secp384r1", "secp521r1")


class NoHostKey(Exception):
    """The host has no certificate key the password can be encrypted to;
    ``code`` says why (for the UI and the agent's answer)."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _naive_utc(when: datetime) -> datetime:
    if when.tzinfo is not None:
        when = when.astimezone(timezone.utc).replace(tzinfo=None)
    return when


def host_public_key(host: Any, now: Optional[datetime] = None):
    """The EC public key of ``host``'s current client certificate, or raise
    ``NoHostKey`` (``no_host_certificate``, ``host_certificate_expired``,
    ``host_certificate_not_agent_key``)."""
    pem = getattr(host, "client_certificate", None)
    if not pem:
        raise NoHostKey("no_host_certificate")
    try:
        cert = x509.load_pem_x509_certificate(
            pem.encode() if isinstance(pem, str) else pem
        )
    except ValueError as error:
        raise NoHostKey("no_host_certificate") from error
    now = _naive_utc(now or datetime.now(timezone.utc))
    if _naive_utc(cert.not_valid_after_utc) <= now:
        raise NoHostKey("host_certificate_expired")
    key = cert.public_key()
    if not isinstance(key, ec.EllipticCurvePublicKey) or key.curve.name not in _CURVES:
        raise NoHostKey("host_certificate_not_agent_key")
    return key


def _derive(shared: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=CONTEXT).derive(
        shared
    )


def encrypt_for_host(host: Any, username: str, password: str) -> Dict[str, Any]:
    """The envelope the command carries: only ``host``'s agent can open it."""
    public = host_public_key(host)
    ephemeral = ec.generate_private_key(public.curve)
    key = _derive(ephemeral.exchange(ec.ECDH(), public))
    nonce = os.urandom(12)
    plaintext = username.encode("utf-8") + b"\x00" + password.encode("utf-8")
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, CONTEXT)
    epk = ephemeral.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return {
        "v": VERSION,
        "alg": ALGORITHM,
        "epk": _b64(epk),
        "nonce": _b64(nonce),
        "ciphertext": _b64(ciphertext),
        "cert_serial": getattr(host, "certificate_serial", None),
    }


def decrypt_with_key(private_key, envelope: Dict[str, Any]) -> bytes:
    """The plaintext of ``envelope`` (tests, and the agent's twin of this)."""
    epk = serialization.load_der_public_key(base64.b64decode(envelope["epk"]))
    key = _derive(private_key.exchange(ec.ECDH(), epk))
    return AESGCM(key).decrypt(
        base64.b64decode(envelope["nonce"]),
        base64.b64decode(envelope["ciphertext"]),
        CONTEXT,
    )
