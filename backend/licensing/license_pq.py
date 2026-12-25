# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The post-quantum (ML-DSA-87) signature on a Pro+ license key (ROADMAP 28.18).

WHY
---
A license key is ``header.payload.signature`` with an ECDSA P-521 signature
(validator.py).  ECDSA is what a large quantum computer breaks: whoever could
forge it could issue any tier to any server.  So the license server signs
each key twice, and this module checks the second signature.

THE FORMAT (shared with the Pro+ license server, backend/licensing/generator.py)
-------------------------------------------------------------------------------
The ML-DSA-87 signature travels INSIDE the header, as
``"pq": {"alg": "ML-DSA-87", "kid": <16 hex>, "sig": <base64url>}``.  The ECDSA
signature still covers ``header.payload``, so it covers the ``pq`` entry too,
and a server older than this layer still verifies the key unchanged (it
checks only ``alg``).  The ML-DSA signature covers::

    "SysManage license v1\\n" || canonical(header without "pq") || "\\n" || payload_b64

so both the header's other fields and the payload are bound to it.

THE DUAL-ACCEPT WINDOW
----------------------
* A key WITH the layer must verify against a key in ``_TRUSTED_PQ_KEYS``
  (compiled in, as the engine signing keys are; a rotation lists both).
* A key without it is accepted while ``REQUIRE_PQ_SIGNATURE`` is False, with
  an info line.  Once it is True, a key without a valid ML-DSA signature is
  refused -- but only when its ECDSA key is one of the pinned production keys
  (public_key.is_pinned): a key file an operator configured for their own
  test licenses (``license.public_key_path``) is their own trust decision.
* A build with no trusted ML-DSA key yet, or a library with no ML-DSA (and no
  C fallback, backend/security/pq_native.py), cannot judge the layer: it says
  so and relies on ECDSA until ``REQUIRE_PQ_SIGNATURE`` is True, after which
  it refuses.

Flip ``REQUIRE_PQ_SIGNATURE`` only after every license in use has been
reissued with the layer (a license is long-lived: one issued before the
license server had its ML-DSA key never gains it).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
from typing import Any, List, Optional

from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm

from backend.utils.verbosity_logger import get_logger

logger = get_logger("backend.licensing.license_pq")

ALGORITHM = "ML-DSA-87"
CONTEXT = b"SysManage license v1\n"
REQUIRE_PQ_SIGNATURE = False
_MLDSA87_PUBLIC_BYTES = 2592
_MLDSA87_SIGNATURE_BYTES = 4627

# Raw ML-DSA-87 license-signing public keys, base64 (2592 bytes each).  Made
# on the license server by the Pro+ repo's scripts/generate_pq_keypair.py,
# which prints the line to paste here.  Empty until that key exists: keys
# with the layer are then accepted on ECDSA alone, with a note.
_TRUSTED_PQ_KEYS: List[str] = []

_NOTED: set = set()


class LicensePQError(Exception):
    """The license key's post-quantum signature is missing or does not verify."""


def _note(reason: str) -> None:
    if reason not in _NOTED:
        _NOTED.add(reason)
        logger.info("License key: %s (ECDSA signature verified)", reason)


def signed_bytes(header: dict, payload_b64: str) -> bytes:
    """What the ML-DSA-87 signature covers (see the module docstring)."""
    protected = {k: v for k, v in header.items() if k != "pq"}
    canonical = json.dumps(
        protected, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("utf-8")
    return CONTEXT + canonical + b"\n" + payload_b64.encode("ascii")


def key_id(raw_public: bytes) -> str:
    """The ``kid`` the license server writes: the key's SHA-256, 16 hex."""
    return hashlib.sha256(raw_public).hexdigest()[:16]


def _b64url(value: str) -> bytes:
    padded = value + "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii"))


def _trusted_keys() -> Optional[list]:
    """The trusted ML-DSA-87 public keys; None if this server has no ML-DSA."""
    # pylint: disable-next=import-outside-toplevel
    from backend.security import pq_channel

    found = pq_channel.modules()  # cryptography's, or the C fallback
    if found is None:
        return None
    keys = []
    for encoded in _TRUSTED_PQ_KEYS:
        try:
            raw = base64.b64decode(encoded, validate=True)
            if len(raw) != _MLDSA87_PUBLIC_BYTES:
                raise ValueError(f"expected {_MLDSA87_PUBLIC_BYTES} bytes")
            keys.append(found[1].MLDSA87PublicKey.from_public_bytes(raw))
        except UnsupportedAlgorithm:
            return None
        except (ValueError, binascii.Error) as exc:
            # A bad anchor is a build error; one bad entry must not disable a
            # good one beside it during a rotation.
            logger.error("Ignoring unusable ML-DSA license key: %s", exc)
    return keys


def _parse_layer(layer: Any) -> bytes:
    if not isinstance(layer, dict) or layer.get("alg") != ALGORITHM:
        raise LicensePQError("its post-quantum signature entry is malformed")
    sig = layer.get("sig")
    if not isinstance(sig, str):
        raise LicensePQError("its post-quantum signature entry is malformed")
    try:
        signature = _b64url(sig)
    except (ValueError, binascii.Error) as exc:
        raise LicensePQError("its post-quantum signature is not base64url") from exc
    if len(signature) != _MLDSA87_SIGNATURE_BYTES:
        raise LicensePQError("its post-quantum signature has the wrong length")
    return signature


def _absent(reason: str, required: bool) -> None:
    if required:
        raise LicensePQError(f"{reason}; an ML-DSA-87 signature is required")
    _note(reason)


def check(header: dict, payload_b64: str, ecdsa_key_pinned: bool) -> None:
    """Raise LicensePQError unless the key's post-quantum layer is acceptable.

    Call only after the ECDSA signature verified.  ``ecdsa_key_pinned`` is
    whether that ECDSA key is one this build pins (not an operator's own)."""
    required = REQUIRE_PQ_SIGNATURE and ecdsa_key_pinned
    layer = header.get("pq")
    if layer is None:
        _absent("it carries no post-quantum signature", required)
        return
    signature = _parse_layer(layer)
    keys = _trusted_keys()
    if keys is None:
        _absent("this server's crypto library has no ML-DSA", required)
        return
    if not keys:
        _absent("this build trusts no ML-DSA license key yet", required)
        return
    data = signed_bytes(header, payload_b64)
    for key in keys:
        try:
            key.verify(signature, data)
            return
        except InvalidSignature:
            continue
    raise LicensePQError(
        "its ML-DSA-87 signature does not verify against any trusted license key"
    )
