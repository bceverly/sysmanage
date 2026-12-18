# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""One sender at a time through the rate hold of four-eyes (ROADMAP 28.5,
Bryan's decision of 2026-12-18 on the decision-24 audit).

The rate hold reads how many hosts a person or API key reached in the window
and then writes the new hosts to ``fleet_command_ledger``.  Two requests from
one sender at the same moment could both read the count before either wrote,
and both go ahead.  ``take`` serializes them per (tenant, sender): it is
called before the read, in the session that writes the ledger rows, and the
lock lasts until that session's transaction ends -- the commit that makes
the rows visible to the next request, or the rollback that discards them.

* PostgreSQL: a transaction-level advisory lock, so every server worker (and
  every server sharing the database) waits on the same lock.
* SQLite (tests, single-worker installs): a lock in this process, released
  when the session's transaction ends.

Inside one request the lock is taken once: a second session the same request
opens (an enqueue that opens its own) does not wait on its own request.

Waiting is bounded (``WAIT_SECONDS``): a request that cannot take the lock in
time is held for a second approver rather than let through unchecked.
"""

import hashlib
import logging
import threading
import time
from typing import Dict, Optional, Tuple

from sqlalchemy import event, text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

# The advisory lock class ("FR"); the key is a hash of tenant and sender.
LOCK_CLASS = 0x4652
WAIT_SECONDS = 5.0
POLL_SECONDS = 0.05
# A process lock older than this is taken to belong to a session that was
# never committed, rolled back or closed: it no longer blocks anyone.
STALE_SECONDS = 120.0


class LockBusy(Exception):
    """The sender's lock could not be taken in time."""


def _key(tenant: Optional[str], principal: str) -> int:
    digest = hashlib.sha256(f"{tenant or ''}|{principal}".encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big", signed=True)  # a signed int4


class _ProcessLocks:
    """Per-key locks in this process, owned by a transaction, not a thread
    (a commit may come from another thread than the one that took it)."""

    def __init__(self):
        self._cond = threading.Condition()
        self._held: Dict[int, Tuple[object, float]] = {}

    def acquire(self, key: int, owner: object, wait: float) -> bool:
        deadline = time.monotonic() + wait
        with self._cond:
            while True:
                held = self._held.get(key)
                now = time.monotonic()
                if held is None or held[0] is owner or now - held[1] > STALE_SECONDS:
                    if held is not None and held[0] is not owner:
                        logger.warning(
                            "fleet rate lock %s held over %ss; taken over", key,
                            STALE_SECONDS,
                        )  # fmt: skip
                    self._held[key] = (owner, now)
                    return True
                if now >= deadline:
                    return False
                self._cond.wait(min(deadline - now, POLL_SECONDS * 4))

    def release(self, key: int, owner: object) -> None:
        with self._cond:
            held = self._held.get(key)
            if held is not None and held[0] is owner:
                del self._held[key]
                self._cond.notify_all()

    def holder(self, key: int) -> Optional[object]:
        with self._cond:
            held = self._held.get(key)
            return None if held is None else held[0]


_PROCESS = _ProcessLocks()


def _live(holding) -> bool:
    """The (session, transaction) a request took its lock in is still open."""
    if holding is None:
        return False
    session, transaction = holding
    return session.get_transaction() is transaction and transaction.is_active


def _postgres_lock(db: Session, key: int, wait: float) -> bool:
    deadline = time.monotonic() + wait
    while True:
        taken = db.execute(
            text("SELECT pg_try_advisory_xact_lock(:c, :k)"),
            {"c": LOCK_CLASS, "k": key},
        ).scalar()
        if taken:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(POLL_SECONDS)


def _process_lock(db: Session, transaction, key: int, wait: float) -> bool:
    if not _PROCESS.acquire(key, transaction, wait):
        return False

    def _release(_session, ended):
        if ended is transaction:
            _PROCESS.release(key, transaction)

    event.listen(db, "after_transaction_end", _release)
    return True


def take(db, ctx, principal: str, wait: Optional[float] = None) -> bool:
    """Take the sender's lock in ``db``'s transaction (see the module
    docstring).  True when held now -- or when ``db`` is not a real session
    (unit tests with mocks), where there is nothing to serialize.  Raises
    ``LockBusy`` when it could not be taken within ``wait`` seconds."""
    if not isinstance(db, Session):
        return False
    # pylint: disable-next=import-outside-toplevel
    from backend.persistence.tenant_context import get_active_tenant  # noqa: PLC0415

    key = _key(get_active_tenant(), principal)
    holding = getattr(ctx, "lock_holding", None)
    if _live(holding):
        return True  # this request holds it, in this session or another
    db.connection()  # begin the transaction the lock belongs to
    transaction = db.get_transaction()
    limit = WAIT_SECONDS if wait is None else wait
    if db.get_bind().dialect.name == "postgresql":
        taken = _postgres_lock(db, key, limit)
    else:
        taken = _process_lock(db, transaction, key, limit)
    if not taken:
        logger.warning(
            "fleet rate hold: %s could not take the sender lock in %ss; "
            "the request is held for approval",
            principal,
            limit,
        )
        raise LockBusy(principal)
    if ctx is not None:
        ctx.lock_holding = (db, transaction)
    return True


def holder(tenant: Optional[str], principal: str) -> Optional[object]:
    """The transaction holding the process lock for this sender (tests)."""
    return _PROCESS.holder(_key(tenant, principal))
