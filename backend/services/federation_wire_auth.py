# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Signed federation requests, version 2 (ROADMAP 28.4).

Every request between a coordinator and a site is signed with the sender's
federation TLS private key and checked against the certificate the receiver
pinned for that peer at enrollment (the pin itself is authenticated by the
out-of-band Ed25519 identity key, see ``federation_identity_service``).

The first signature (``X-Federation-Signature``) covers the request body
only.  It binds no path, no time and no nonce, so a request captured once
verifies forever and on any route.  Version 2 signs::

    sysmanage-federation-request-v2|METHOD|PATH|TIMESTAMP|NONCE|SHA256(body)

and the receiver refuses it when the timestamp is more than
``MAX_CLOCK_SKEW_SECONDS`` away from its own clock or the nonce was already
seen inside that window.  Accepted nonces are kept in the database table
``federation_request_nonce`` (primary key = nonce), so a replay is refused by
every uvicorn worker and after a restart, not only by the process that saw
the original.  Rows are pruned once their window has passed.  When the nonce
cannot be recorded (database down, table missing) the request is refused.

Senders attach both signatures, so a peer that has not been upgraded yet
still verifies the first one.  Receivers check version 2 whenever it is
present; a request carrying only the old signature is refused (since 28.4,
Bryan 2026-12-18) unless ``federation.accept_legacy_signatures: true``
(``config.federation_accept_legacy_signatures()``; logged every time).
``refusal_detail`` gives the refused peer the reason and the fix.

``PATH`` is the request path from ``/api/`` on, so a reverse proxy that
mounts SysManage under a prefix (or strips one) does not break the check.
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import time
from typing import Any, Dict, Mapping, Optional
from urllib.parse import urlsplit

from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from backend.config import config as config_module
from backend.i18n import _
from backend.persistence.models.federation_nonce import FederationRequestNonce
from backend.services import federation_identity_service as identity_svc

logger = logging.getLogger(__name__)

LEGACY_SIGNATURE_HEADER = "X-Federation-Signature"
SIGNATURE_HEADER = "X-Federation-Signature-V2"
TIMESTAMP_HEADER = "X-Federation-Timestamp"
NONCE_HEADER = "X-Federation-Nonce"

SIGNATURE_CONTEXT = "sysmanage-federation-request-v2"
MAX_CLOCK_SKEW_SECONDS = 300
_NONCE_BYTES = 16
_MAX_NONCE_LENGTH = 64

# Verification outcomes.
VERIFIED = "verified"
LEGACY = "legacy"


def canonical_path(path_or_url: str) -> str:
    """The signed path: ``/api/...`` with no query, whatever sits in front.

    A full URL is reduced to its path first.  When ``/api/`` does not occur,
    the whole path is used.
    """
    path = urlsplit(path_or_url or "").path or "/"
    index = path.find("/api/")
    return path[index:] if index >= 0 else path


def signature_message(
    method: str, path: str, timestamp: str, nonce: str, body: bytes
) -> bytes:
    """The exact bytes a version-2 signature covers."""
    digest = hashlib.sha256(body or b"").hexdigest()
    return "|".join(
        (
            SIGNATURE_CONTEXT,
            (method or "").upper(),
            canonical_path(path),
            timestamp,
            nonce,
            digest,
        )
    ).encode("utf-8")


def sign_request_headers(
    method: str, url: str, body: bytes, *, now: Optional[float] = None
) -> Dict[str, str]:
    """Headers that authenticate one outbound federation request.

    Carries both the version-2 signature (with its timestamp and nonce) and
    the old body-only one for peers not yet upgraded.  Returns only what
    could be signed: an empty dict when the key cannot be read, so the
    caller still sends and the receiver decides.
    """
    headers: Dict[str, str] = {}
    legacy = identity_svc.sign_federation_request(body)
    if legacy:
        headers[LEGACY_SIGNATURE_HEADER] = legacy
    timestamp = str(int(now if now is not None else time.time()))
    nonce = secrets.token_hex(_NONCE_BYTES)
    signature = identity_svc.sign_federation_request(
        signature_message(method, url, timestamp, nonce, body)
    )
    if signature:
        headers[SIGNATURE_HEADER] = signature
        headers[TIMESTAMP_HEADER] = timestamp
        headers[NONCE_HEADER] = nonce
    return headers


def _header(headers: Mapping[str, str], name: str) -> str:
    """A header value, matched case-insensitively, or ""."""
    lowered = name.lower()
    for key, value in headers.items():
        if str(key).lower() == lowered:
            return str(value)
    return ""


def _timestamp_fresh(timestamp: str, now: float) -> bool:
    """True when ``timestamp`` is whole seconds inside the skew window."""
    if not timestamp.isdigit():
        return False
    return abs(int(timestamp) - now) <= MAX_CLOCK_SKEW_SECONDS


def _default_nonce_bind():
    """The engine of the database serving this request (tenant-aware)."""
    from backend.persistence import partitions  # noqa: PLC0415

    return partitions.get_request_engine()


def _nonce_engine(db: Any):
    """The engine to record nonces in: the caller's session's, else the
    request's.  A separate connection, so the claim is committed even when
    the request itself later fails or never commits."""
    bind = db.get_bind() if db is not None else _default_nonce_bind()
    return bind.engine if isinstance(bind, Connection) else bind


def _claim_nonce(nonce: str, now: float, db: Any = None) -> bool:
    """Record ``nonce`` in the shared table; False when it was already
    accepted inside the window, or when it cannot be recorded at all."""
    table = FederationRequestNonce.__table__
    current = int(now)
    try:
        with _nonce_engine(db).begin() as conn:
            conn.execute(table.delete().where(table.c.expires_at < current))
            conn.execute(
                table.insert().values(
                    nonce=nonce, expires_at=current + 2 * MAX_CLOCK_SKEW_SECONDS
                )
            )
        return True
    except IntegrityError:
        return False
    except SQLAlchemyError:
        logger.warning(
            "Federation request refused: its nonce could not be recorded in "
            "federation_request_nonce (is the database reachable and migrated?)",
            exc_info=True,
        )
        return False


def _verify_v2(
    headers: Mapping[str, str],
    method: str,
    path: str,
    body: bytes,
    peer_cert_pem: str,
    now: float,
    db: Any = None,
) -> bool:
    """Check a version-2 signature, its freshness and its nonce."""
    signature = _header(headers, SIGNATURE_HEADER)
    timestamp = _header(headers, TIMESTAMP_HEADER)
    nonce = _header(headers, NONCE_HEADER)
    if not (signature and timestamp and nonce) or len(nonce) > _MAX_NONCE_LENGTH:
        logger.warning("Federation request refused: incomplete signature headers")
        return False
    if not _timestamp_fresh(timestamp, now):
        logger.warning(
            "Federation request refused: timestamp %s is outside the %d second "
            "window (check both servers' clocks)",
            timestamp[:20],
            MAX_CLOCK_SKEW_SECONDS,
        )
        return False
    message = signature_message(method, path, timestamp, nonce, body)
    if not identity_svc.verify_federation_request(message, signature, peer_cert_pem):
        logger.warning(
            "Federation request refused: signature does not verify against the "
            "pinned peer certificate (%s %s)",
            (method or "").upper(),
            canonical_path(path),
        )
        return False
    if not _claim_nonce(nonce, now, db):
        logger.warning(
            "Federation request refused: replayed nonce (%s %s)",
            (method or "").upper(),
            canonical_path(path),
        )
        return False
    return True


def verify_request(
    headers: Mapping[str, str],
    method: str,
    path: str,
    body: bytes,
    peer_cert_pem: Optional[str],
    *,
    now: Optional[float] = None,
    db: Any = None,
) -> Optional[str]:
    """Authenticate an inbound federation request against a pinned cert.

    ``db`` is the request's session: the nonce is recorded in its database
    (on a connection of its own).  Without one, the request's engine is
    used.  This touches the database, so async callers should run it in
    the thread pool.

    Returns ``VERIFIED`` for a good version-2 signature, ``LEGACY`` for a
    request that carries only a good old signature while those are still
    accepted, and ``None`` when the request must be refused.  Never raises.
    """
    if not peer_cert_pem:
        logger.warning("Federation request refused: no pinned peer certificate")
        return None
    current = now if now is not None else time.time()
    try:
        if _header(headers, SIGNATURE_HEADER):
            ok = _verify_v2(headers, method, path, body, peer_cert_pem, current, db)
            return VERIFIED if ok else None
        legacy = _header(headers, LEGACY_SIGNATURE_HEADER)
        if not config_module.federation_accept_legacy_signatures():
            logger.warning(
                "Federation request refused: it carries only the old body-only "
                "signature (no %s), which is no longer accepted (%s %s).  Upgrade "
                "the sending SysManage server, or set "
                "federation.accept_legacy_signatures: true on this server "
                "until it is upgraded",
                SIGNATURE_HEADER,
                (method or "").upper(),
                canonical_path(path),
            )
            return None
        if identity_svc.verify_federation_request(body, legacy, peer_cert_pem):
            logger.warning(
                "Federation request accepted with a legacy body-only signature "
                "(%s %s); upgrade the peer so its requests carry %s",
                (method or "").upper(),
                canonical_path(path),
                SIGNATURE_HEADER,
            )
            return LEGACY
        logger.warning(
            "Federation request refused: missing or invalid signature (%s %s)",
            (method or "").upper(),
            canonical_path(path),
        )
        return None
    except Exception:  # pylint: disable=broad-exception-caught
        logger.warning("Federation request signature check failed", exc_info=True)
        return None


def legacy_only(headers: Mapping[str, str]) -> bool:
    """Whether a request carries the old signature and no version-2 one."""
    return bool(_header(headers, LEGACY_SIGNATURE_HEADER)) and not _header(
        headers, SIGNATURE_HEADER
    )


def refusal_detail(headers: Mapping[str, str]) -> Optional[str]:
    """The reason (and fix) for a refused request that was signed only the
    old way while those are refused; ``None`` for any other refusal, which
    keeps the generic "invalid or missing signature" answer."""
    if not legacy_only(headers) or config_module.federation_accept_legacy_signatures():
        return None
    return _(
        "This federation request carries only the old signature, which this "
        "server no longer accepts. Upgrade the sending SysManage server, or set "
        "federation.accept_legacy_signatures: true on the receiving server "
        "until it is upgraded."
    )
