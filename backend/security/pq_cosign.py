# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""An ML-DSA-87 signature beside an existing classical one (ROADMAP 28.18).

WHY
---
Two trust anchors an operator exchanges by hand are Ed25519 keys: the air-gap
collector's manifest-signing key (the repository trusts the media it signs)
and each federation server's identity key (the peer trusts the certificate it
vouches for at enrollment).  Ed25519 is what a large quantum computer breaks.
Bryan decided on 2026-12-25 that both get an ML-DSA-87 signature BESIDE the
Ed25519 one, as engine bundles, license keys and signed commands already have.

THE KEY EXCHANGE
----------------
Each side's public key travels as it always has, as PEM text the operator
copies.  The text now holds two blocks: the Ed25519 ``PUBLIC KEY`` first, then
the ML-DSA-87 ``PUBLIC KEY`` (standard SubjectPublicKeyInfo, OID
2.16.840.1.101.3.4.3.19).  A server older than this layer reads the first
block only (``load_pem_public_key`` stops there), so the two-block text still
imports there unchanged.  The ML-DSA key has to come out of band too: one the
Ed25519 key vouched for would be only as strong as Ed25519.

THE RULES (the dual-accept window)
----------------------------------
The classical signature is checked exactly as before and must verify.  Then:

* a post-quantum signature that is present must verify against the pinned
  ML-DSA key, and one that is malformed is refused whatever is pinned;
* no post-quantum signature, or no ML-DSA key pinned for the signer (a key
  exchanged before this layer), or a host whose crypto library has no ML-DSA
  (and no C fallback, pq_native.py): accepted on the classical signature,
  with a log line saying which, while ``required`` is False.  Callers pass
  their own module-level ``REQUIRE_...`` flag, to be flipped once every peer
  has exchanged the new keys.

The private key is the seed-only PKCS#8 PEM cryptography writes (pq_native's
strict reader), mode 0600, beside the Ed25519 private key it pairs with.
"""

from __future__ import annotations

import base64
import hashlib
import os
import re
from typing import List, Optional, Tuple

from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm

from backend.security import pq_channel, pq_native
from backend.utils.verbosity_logger import get_logger

logger = get_logger("backend.security.pq_cosign")

ALGORITHM = "ML-DSA-87"
PUBLIC_KEY_BYTES = 2592
SIGNATURE_BYTES = 4627
# SubjectPublicKeyInfo DER of an ML-DSA-87 key, before the 2592 key bytes:
# SEQUENCE { SEQUENCE { OID 2.16.840.1.101.3.4.3.19 } BIT STRING }.
_SPKI_PREFIX = bytes.fromhex("30820a32300b060960864801650304031303820a2100")
_BEGIN = re.compile(r"-----BEGIN ([A-Z0-9 ]{1,64})-----\Z")
VERIFIED = "verified"
UNSIGNED = "unsigned"
UNPINNED = "unpinned"
UNSUPPORTED = "unsupported"

_NOTED: set = set()


class PQSignatureError(Exception):
    """A post-quantum signature is malformed or does not verify (or is
    missing while it is required)."""


def _mldsa():
    """cryptography's ML-DSA, or the C fallback, or None (pq_channel.modules)."""
    found = pq_channel.modules()
    return found[1] if found else None


# --- keys -----------------------------------------------------------------


def key_path_beside(classical_private_path: str) -> str:
    """Where the ML-DSA key paired with an Ed25519 private key lives:
    ``collector-ed25519.pem`` -> ``collector-ed25519-mldsa.key``."""
    base, _ext = os.path.splitext(classical_private_path)
    return base + "-mldsa.key"


def load_key(path: str):
    """The ML-DSA-87 private key at ``path``; None if absent or unsupported."""
    mldsa = _mldsa()
    if mldsa is None or not os.path.isfile(path):
        return None
    with open(path, "rb") as handle:
        seed = pq_native.mldsa87_seed_from_pem(handle.read())
    return mldsa.MLDSA87PrivateKey.from_seed_bytes(seed)


def load_or_create_key(path: str):
    """The ML-DSA-87 key at ``path``, created (0600) when absent.

    None when this host has no ML-DSA.  Never overwrites an existing key.
    Raises ValueError for a file that is not an ML-DSA-87 seed key."""
    mldsa = _mldsa()
    if mldsa is None:
        return None
    if os.path.isfile(path):
        return load_key(path)
    key = mldsa.MLDSA87PrivateKey.generate()
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    try:
        # O_EXCL: two workers starting together must not each write a key.
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return load_key(path)
    with os.fdopen(fd, "wb") as handle:
        handle.write(pq_native.mldsa87_seed_to_pem(key.private_bytes_raw()))
    logger.info("Created an ML-DSA-87 signing key at %s", path)
    return key


def public_raw(private_key) -> bytes:
    """The 2592-byte public key of ``private_key``."""
    return private_key.public_key().public_bytes_raw()


def public_pem(raw_public: bytes) -> str:
    """The ML-DSA-87 public key as a SubjectPublicKeyInfo PEM block."""
    if len(raw_public) != PUBLIC_KEY_BYTES:
        raise ValueError(f"an ML-DSA-87 public key is {PUBLIC_KEY_BYTES} bytes")
    body = base64.b64encode(_SPKI_PREFIX + raw_public).decode("ascii")
    lines = [body[i : i + 64] for i in range(0, len(body), 64)]
    return (
        "-----BEGIN PUBLIC KEY-----\n"
        + "\n".join(lines)
        + "\n-----END PUBLIC KEY-----\n"
    )


def fingerprint(raw_public: bytes) -> str:
    """SHA-256 of the raw public key, lowercase hex (the pin pq_channel uses)."""
    return hashlib.sha256(raw_public).hexdigest()


def _blocks(text) -> List[Tuple[str, bytes, str]]:
    """``(label, DER, the block's text)`` of each PEM block in ``text``."""
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    out: List[Tuple[str, bytes, str]] = []
    label: Optional[str] = None
    body: List[str] = []
    for line in (text or "").splitlines():
        line = line.strip()
        begin = _BEGIN.match(line)
        if begin:
            label, body = begin.group(1), []
        elif label is not None and line == f"-----END {label}-----":
            try:
                der = base64.b64decode("".join(body), validate=True)
            except ValueError:  # binascii.Error is a ValueError
                der = None
            if der is not None:
                block = "\n".join([f"-----BEGIN {label}-----", *body, line])
                out.append((label, der, block))
            label = None
        elif label is not None:
            body.append(line)
    return out


def _is_mldsa(label: str, der: bytes) -> bool:
    return (
        label == "PUBLIC KEY"
        and len(der) == len(_SPKI_PREFIX) + PUBLIC_KEY_BYTES
        and der.startswith(_SPKI_PREFIX)
    )


def pq_public_from_text(text) -> Optional[bytes]:
    """The raw ML-DSA-87 public key in a two-block key text, or None."""
    for label, der, _block in _blocks(text):
        if _is_mldsa(label, der):
            return der[len(_SPKI_PREFIX) :]
    return None


def classical_pem_from_text(text):
    """The first PEM block that is not the ML-DSA key (the Ed25519 one), as
    the same type it came in (str or bytes); the text unchanged when it holds
    no ML-DSA block, so existing error paths see what they always saw."""
    as_bytes = isinstance(text, bytes)
    blocks = _blocks(text)
    if not any(_is_mldsa(label, der) for label, der, _b in blocks):
        return text
    for label, der, block in blocks:
        if not _is_mldsa(label, der):
            return (block + "\n").encode("utf-8") if as_bytes else block + "\n"
    return b"" if as_bytes else ""


def key_text(classical_pem, raw_public: Optional[bytes]) -> str:
    """The text an operator copies: the Ed25519 PEM, then the ML-DSA PEM."""
    if isinstance(classical_pem, bytes):
        classical_pem = classical_pem.decode("utf-8")
    text = classical_pem if classical_pem.endswith("\n") else classical_pem + "\n"
    if raw_public:
        text += public_pem(raw_public)
    return text


def ensure_key_beside(private_path: str, public_path: str, write) -> Optional[bytes]:
    """Create the ML-DSA-87 key paired with the Ed25519 key at
    ``private_path`` if absent, and make sure the ``public_path`` text carries
    its public half as a second PEM block (``write(path, bytes, mode)`` is the
    caller's atomic writer).  Returns the raw public key, or None on a host
    with no ML-DSA.  Raises OSError / ValueError for an unusable key file."""
    key = load_or_create_key(key_path_beside(private_path))
    if key is None:
        return None
    raw = public_raw(key)
    with open(public_path, "r", encoding="utf-8") as handle:
        current = handle.read()
    if pq_public_from_text(current) != raw:
        text = key_text(classical_pem_from_text(current), raw)
        write(public_path, text.encode("utf-8"), 0o644)
    return raw


# --- signatures -------------------------------------------------------------


def sign(private_key, context: bytes, message: bytes) -> str:
    """Base64 ML-DSA-87 signature over ``context || message``."""
    return base64.b64encode(private_key.sign(context + message)).decode("ascii")


def _decode_signature(signature_b64) -> bytes:
    if not isinstance(signature_b64, str):
        raise PQSignatureError("its post-quantum signature is not a string")
    try:
        signature = base64.b64decode(signature_b64.encode("ascii"), validate=True)
    except ValueError as exc:  # binascii.Error is a ValueError
        raise PQSignatureError("its post-quantum signature is not base64") from exc
    if len(signature) != SIGNATURE_BYTES:
        raise PQSignatureError("its post-quantum signature has the wrong length")
    return signature


def _note(what: str, status: str) -> None:
    if (what, status) not in _NOTED:
        _NOTED.add((what, status))
        reason = {
            UNSIGNED: "carries no post-quantum signature",
            UNPINNED: "has a post-quantum signature but no ML-DSA key is trusted for its signer",
            UNSUPPORTED: "has a post-quantum signature this host's crypto library cannot check",
        }[status]
        logger.warning("%s %s; accepted on its Ed25519 signature", what, reason)


def _absent(what: str, status: str, required: bool) -> str:
    if required:
        raise PQSignatureError(f"{what}: an ML-DSA-87 signature is required ({status})")
    _note(what, status)
    return status


def check(
    pinned_raw: Optional[bytes],
    signature_b64,
    context: bytes,
    message: bytes,
    *,
    what: str,
    required: bool = False,
) -> str:
    """Judge the post-quantum signature beside a classical one that verified.

    Returns VERIFIED, or (only while not ``required``) UNSIGNED, UNPINNED or
    UNSUPPORTED.  Raises PQSignatureError for a signature that is malformed
    or does not verify against ``pinned_raw``.  ``what`` names the object in
    the log and the error (it is never a secret)."""
    if signature_b64 in (None, ""):
        return _absent(what, UNSIGNED, required)
    signature = _decode_signature(signature_b64)
    if not pinned_raw:
        return _absent(what, UNPINNED, required)
    mldsa = _mldsa()
    if mldsa is None:
        return _absent(what, UNSUPPORTED, required)
    try:
        public = mldsa.MLDSA87PublicKey.from_public_bytes(pinned_raw)
    except UnsupportedAlgorithm:
        return _absent(what, UNSUPPORTED, required)
    except ValueError as exc:
        raise PQSignatureError(f"{what}: the pinned ML-DSA key is unusable") from exc
    try:
        public.verify(signature, context + message)
    except InvalidSignature as exc:
        raise PQSignatureError(
            f"{what}: its ML-DSA-87 signature does not verify against the pinned key"
        ) from exc
    return VERIFIED
