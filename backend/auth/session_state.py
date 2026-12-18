# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Session lifetime and revocation (ROADMAP 28.5).

A session token (``backend/auth/auth_handler.py``) is a signed JWT, so on its
own it stays good until it expires: before 28.5 signing out, a password
change, an administrator disabling the account or revoking a tenant grant
left every token already issued working for up to an hour (the access token)
or a day (the refresh token, which minted new ones).

Every request with a session token now asks this module whether the session
is still live:

* its sign-in (``sid``) has not been signed out (``revoked_session``);
* its user still exists, is active, and the token was issued after the
  account was created (a deleted account's address reused by a new account
  does not inherit the old account's tokens) and after the account's
  ``sessions_valid_after`` (set by ``revoke_user_sessions``);
* the recovery account (``security.admin_userid``, which has no database
  row) is still configured;
* in multi-tenant mode, the user still holds a live grant to the tenant the
  token names.

A failed-login lockout does NOT end sessions: anyone can trigger one by
guessing at an account, and it would sign the real user out.  An
administrator locking the account does (``revoke_user_sessions``).  Role
changes need no revocation: every request reads the user's roles from the
database.

The answers are cached per token for a few seconds (``CACHE_SECONDS``), so a
busy console does not query the database on every request; this process
forgets its cache at once when it revokes anything, and another server
worker sees a revocation within ``CACHE_SECONDS``.  Any error reading the
state refuses the session (fail closed), and is logged.
"""

import calendar
import logging
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

CACHE_SECONDS = 5.0
_CACHE_LIMIT = 10000

_cache: Dict[Tuple[Any, ...], Tuple[float, bool]] = {}
_cache_lock = threading.Lock()


def clear_cache() -> None:
    """Forget every cached answer (after a revocation; in tests)."""
    with _cache_lock:
        _cache.clear()


def _now_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _epoch(moment: Optional[datetime]) -> Optional[float]:
    """Seconds since the epoch for a naive-UTC (or aware) datetime."""
    if moment is None:
        return None
    if moment.tzinfo is not None:
        moment = moment.astimezone(timezone.utc).replace(tzinfo=None)
    return calendar.timegm(moment.timetuple()) + moment.microsecond / 1e6


def _cache_key(payload: Dict[str, Any]) -> Tuple[Any, ...]:
    return (
        payload.get("user_id"),
        payload.get("sid"),
        payload.get("iat"),
        payload.get("tenant_id"),
        payload.get("typ"),
    )


def cached_answer(payload: Dict[str, Any]) -> Optional[bool]:
    """The cached liveness of this token, or None when it must be checked."""
    key = _cache_key(payload)
    with _cache_lock:
        entry = _cache.get(key)
    if entry is None or entry[0] < time.monotonic():
        return None
    return entry[1]


def _remember(payload: Dict[str, Any], live: bool) -> None:
    with _cache_lock:
        if len(_cache) >= _CACHE_LIMIT:
            _cache.clear()
        _cache[_cache_key(payload)] = (time.monotonic() + CACHE_SECONDS, live)


def _main_session():
    # Late imports: this module is imported by auth_bearer, which must stay
    # importable without the database stack.
    from sqlalchemy.orm import sessionmaker  # noqa: PLC0415

    from backend.persistence import db as db_module  # noqa: PLC0415

    return sessionmaker(
        autocommit=False, autoflush=False, bind=db_module.get_engine()
    )()


def recovery_account_configured(userid: Optional[str]) -> bool:
    """Whether ``userid`` is the configured recovery account.  Removing
    ``security.admin_userid`` from the configuration (as the security banner
    asks once a real administrator exists) ends its sessions too.  Its
    password is not re-read here: that is a vault read per check."""
    from backend.config import config  # noqa: PLC0415

    security = config.get_config().get("security", {}) or {}
    admin_userid = security.get("admin_userid")
    return bool(admin_userid) and userid == admin_userid


def _sid_revoked(session, sid: Optional[str]) -> bool:
    from backend.persistence.models import RevokedSession  # noqa: PLC0415

    if not sid:
        return False
    return (
        session.query(RevokedSession.sid).filter(RevokedSession.sid == sid).first()
        is not None
    )


def _user_allows(user, issued_at: float) -> bool:
    """Whether ``user`` (a User row) still accepts a token issued then."""
    if user.active is False:
        return False
    created = _epoch(getattr(user, "created_at", None))
    # One second of slack: created_at and iat come from different clocks'
    # resolutions (a database default vs time.time()).
    if created is not None and issued_at < created - 1.0:
        return False
    valid_after = _epoch(getattr(user, "sessions_valid_after", None))
    return valid_after is None or issued_at >= valid_after


def _tenant_grant_live(userid: str, tenant_id: Optional[str]) -> bool:
    from backend.config import config  # noqa: PLC0415

    if not tenant_id or not config.is_multitenancy_enabled():
        return True
    from backend.persistence.partitions import (  # noqa: PLC0415
        PARTITION_REGISTRY,
        get_sessionmaker,
    )
    from backend.services import registry_service  # noqa: PLC0415

    registry = get_sessionmaker(partition=PARTITION_REGISTRY)()
    try:
        registry_user_id = registry_service.resolve_registry_user_id(registry, userid)
        return registry_user_id is not None and bool(
            registry_service.has_active_grant(registry, registry_user_id, tenant_id)
        )
    finally:
        registry.close()


def _check(payload: Dict[str, Any]) -> bool:
    from backend.persistence.models import User  # noqa: PLC0415

    userid = payload.get("user_id")
    try:
        issued_at = float(payload.get("iat"))
    except (TypeError, ValueError):
        return False
    if not userid:
        return False
    session = _main_session()
    try:
        if _sid_revoked(session, payload.get("sid")):
            return False
        user = session.query(User).filter(User.userid == userid).first()
        if user is None:
            if not recovery_account_configured(userid):
                return False
        elif not _user_allows(user, issued_at):
            return False
    finally:
        session.close()
    return _tenant_grant_live(userid, payload.get("tenant_id"))


def session_is_live(payload: Dict[str, Any]) -> bool:
    """Whether the session a decoded token belongs to is still live.  Reads
    the database on a cache miss, so call it off the event loop."""
    answer = cached_answer(payload)
    if answer is not None:
        return answer
    try:
        live = _check(payload)
    except Exception as error:  # pylint: disable=broad-exception-caught
        logger.error("Could not read the session's state; refusing it: %s", error)
        return False
    _remember(payload, live)
    return live


def revoke_session(sid: Optional[str], expires_at: Optional[float]) -> None:
    """Sign one sign-in out: its access and refresh tokens stop working.

    ``expires_at`` (epoch seconds) is when its refresh token would have
    expired; the row is kept until then.  Expired rows are pruned here."""
    from backend.persistence.models import RevokedSession  # noqa: PLC0415

    if not sid:
        return
    now = _now_naive()
    if expires_at:
        until = datetime.fromtimestamp(float(expires_at), timezone.utc).replace(
            tzinfo=None
        )
    else:
        until = now
    session = _main_session()
    try:
        session.query(RevokedSession).filter(RevokedSession.expires_at < now).delete(
            synchronize_session=False
        )
        if session.get(RevokedSession, sid) is None:
            session.add(RevokedSession(sid=sid, revoked_at=now, expires_at=until))
        session.commit()
    finally:
        session.close()
    clear_cache()


def refresh_lifetime_end(issued_at: Optional[float] = None) -> float:
    """When a refresh token issued at ``issued_at`` (default now) expires."""
    from backend.config import config  # noqa: PLC0415

    start = issued_at if issued_at is not None else time.time()
    return start + config.get_jwt_refresh_timeout()


def revoke_user_sessions(user) -> None:
    """End every session ``user`` (a User row) holds now.  The caller
    commits: this only sets ``sessions_valid_after``."""
    if user is None:
        return
    user.sessions_valid_after = _now_naive()
    clear_cache()
