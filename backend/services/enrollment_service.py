# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Tenant enrollment tokens -- OSS shim (Pro+ relocation, Phase 2).

An admin generates a tenant-scoped enrollment token; an agent presents it at
registration to enroll into that tenant.  The token logic (generation, hashing,
listing, revocation, validation/consumption) moved into the licensed
``multitenancy_engine`` -- the OSS build has no copy -- so these are thin
delegators (session-in, passed straight through to the engine).

The control-plane CRUD operations (generate/list/revoke) require the engine and
raise a clear error without it (they're only reachable when multi-tenancy is
enabled).  The registration read path (:func:`validate_and_consume`) degrades to
``None`` -- a single-tenant / unlicensed server has no enrollment tokens.
"""

from datetime import datetime, timedelta, timezone
from typing import List, Optional, Tuple

from backend.multitenancy import seam

# 28.4 (Bryan, 2026-12-18): an admin-made token that names no lifetime
# expires after this many days.  "Never" stays possible, but only when asked
# for explicitly (``never_expires``); it is no longer what a blank field means.
DEFAULT_TOKEN_DAYS = 30
MAX_TOKEN_DAYS = 3650


def token_expiry(
    expires_in_days: Optional[int], never_expires: bool = False
) -> Optional[datetime]:
    """When a new admin-made token expires (naive UTC), or None for never.

    ``expires_in_days`` None (or 0) means the default, DEFAULT_TOKEN_DAYS;
    only ``never_expires`` makes a token that never expires.  Raises
    ValueError for a negative count or one above MAX_TOKEN_DAYS (the caller
    answers 400)."""
    if never_expires:
        return None
    days = expires_in_days or DEFAULT_TOKEN_DAYS
    if days < 0 or days > MAX_TOKEN_DAYS:
        raise ValueError(days)
    return datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=days)


# ROADMAP 28.23, first contact without classical trust: a token carries the
# SHA-256 of this server's ML-DSA identity key after this marker, so a new
# agent pins the key from the token it was given out of band and never trusts
# one it learned over a classical connection.  The secret is url-safe base64,
# which has no ".", so the split is unambiguous.  The server stores and looks
# up only the secret: older tokens and older agents (which send the whole
# string) work unchanged.
PQ_MARKER = ".pq1."


def split_token(text: str) -> Tuple[str, Optional[str]]:
    """``(secret, key_sha256 or None)`` from a token as an agent holds it."""
    secret, marker, fingerprint = (text or "").partition(PQ_MARKER)
    if not marker:
        return text, None
    fingerprint = fingerprint.strip().lower()
    if len(fingerprint) != 64 or any(c not in "0123456789abcdef" for c in fingerprint):
        return secret, None
    return secret, fingerprint


def _with_fingerprint(plaintext: str) -> str:
    from backend.websocket import pq_link  # noqa: PLC0415  (crypto on demand)

    try:
        fingerprint = pq_link.key_sha256()
    except Exception:  # pylint: disable=broad-exception-caught
        fingerprint = None
    return f"{plaintext}{PQ_MARKER}{fingerprint}" if fingerprint else plaintext


def _engine_or_raise():
    engine = seam.engine_module()
    if engine is None:
        raise RuntimeError(
            "Enrollment tokens require the licensed multi-tenancy engine, which "
            "is not loaded. Multi-tenancy is a Pro+ MULTITENANT_SAAS capability."
        )
    return engine


def generate_token(
    session,
    tenant_id: str,
    *,
    label: Optional[str] = None,
    expires_at=None,
    max_uses: Optional[int] = None,
    created_by: Optional[str] = None,
    site_id: Optional[str] = None,
    access_group_id: Optional[str] = None,
):
    """Create a token for ``tenant_id``; return (plaintext, row).

    ``site_id`` / ``access_group_id`` (Phase 18.1 S4) optionally make the token
    place the enrolled host into that site / access group.  The plaintext
    returned carries this server's post-quantum key fingerprint when it has
    one (see :data:`PQ_MARKER`).
    """
    plaintext, row = _engine_or_raise().generate_token(
        session,
        tenant_id,
        label=label,
        expires_at=expires_at,
        max_uses=max_uses,
        created_by=created_by,
        site_id=site_id,
        access_group_id=access_group_id,
    )
    return _with_fingerprint(plaintext), row


def list_tokens(session, tenant_id: str) -> List:
    """Return a tenant's enrollment tokens (newest first); never the plaintext."""
    return _engine_or_raise().list_tokens(session, tenant_id)


def revoke_token(session, tenant_id: str, token_id: str) -> bool:
    """Revoke a token (disables it immediately).  Returns True if found."""
    return _engine_or_raise().revoke_token(session, tenant_id, token_id)


def validate_and_consume(session, plaintext: str) -> Optional[dict]:
    """Resolve a plaintext token to its placement, consuming one use.

    Returns a dict ``{"tenant_id", "site_id", "access_group_id"}`` (site /
    access-group ``None`` unless the token carries them -- Phase 18.1 S4), or
    ``None`` when multi-tenancy isn't active (no tokens exist) or the token is
    unknown/invalid; the engine handles the valid case.
    """
    engine = seam.engine_module()
    if engine is None:
        return None
    return engine.validate_and_consume(session, split_token(plaintext)[0])


def resolve(session, plaintext: str) -> Optional[dict]:
    """The placement a token names, without taking a use: an enrolled agent
    sends its token on every start (2026-12-01).  An older engine has no
    such call: it consumes here, as before."""
    engine = seam.engine_module()
    look = getattr(engine, "resolve_token", None) if engine is not None else None
    if look is None:
        return validate_and_consume(session, plaintext)
    return look(session, split_token(plaintext)[0])


def consume(session, plaintext: str) -> bool:
    """Take one use, for a registration that creates a host.  False when the
    token is expired or out of uses (an older engine consumed in resolve)."""
    engine = seam.engine_module()
    take = getattr(engine, "consume_token", None) if engine is not None else None
    return True if take is None else bool(take(session, split_token(plaintext)[0]))
