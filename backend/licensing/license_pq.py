# Copyright (c) 2024-2027 Bryan Everly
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
import hashlib
import json
from typing import Any, List, Optional

from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm

from backend.utils.verbosity_logger import get_logger

logger = get_logger("backend.licensing.license_pq")

ALGORITHM = "ML-DSA-87"
CONTEXT = b"SysManage license v1\n"
# Flipped 2026-12-29: every license in use was reissued with the ML-DSA
# layer (prod and gdr-t14) and the old licenses were revoked.
REQUIRE_PQ_SIGNATURE = True
_MLDSA87_PUBLIC_BYTES = 2592
_MLDSA87_SIGNATURE_BYTES = 4627

# Raw ML-DSA-87 license-signing public keys, base64 (2592 bytes each).  Made
# on the license server by the Pro+ repo's scripts/generate_pq_keypair.py,
# which prints the line to paste here.  Empty until that key exists: keys
# with the layer are then accepted on ECDSA alone, with a note.
_TRUSTED_PQ_KEYS: List[str] = [
    # license.sysmanage.org, generated 2026-12-25.
    (
        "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"
        "PPBArZ+tN2RNcWs4/JqUcYFLrDDeIeN80oiv"
    ),
]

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
        except ValueError as exc:  # binascii.Error is a ValueError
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
    except ValueError as exc:  # binascii.Error is a ValueError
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
