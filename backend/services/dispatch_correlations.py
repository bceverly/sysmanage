# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Dispatch correlations kept in the database (2026-11-25).

``proplus_dispatch`` maps a queued plan's message_id to the engine that
must handle its result.  That map was process memory, but the server runs
several workers: the leader dispatches (ticks are singletons) while any
worker may process the agent's command_result.  A result handled elsewhere
found no entry and was dropped -- an air-gap collection run sat in
MIRRORING with its plan long finished (2026-11-25).

So each correlation is also written to ``dispatch_correlation`` in the
database that holds the host's queue, and a worker that does not have it in
memory claims it from there.  Rows are claimed (deleted) when the result is
routed; one never answered is pruned after ``KEEP``.

A result's correlation is claimed on the result handler's own connection (a
savepoint in its session) when it has one.  Claiming it on a second
connection from the same pool lost results: a tenant pool fitted down to 2
connections per worker was full just after a restart, the second checkout
timed out, and a clone's create result was dropped -- the drill sat in
"building" (lab, 2026-12-04).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Optional, Tuple

from sqlalchemy.orm import Session

from backend.persistence import models

logger = logging.getLogger(__name__)

# The longest plan (an ISO burn) times out after two hours; a week is ample.
KEEP = timedelta(days=7)


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def save(
    bind,
    message_id: str,
    engine: str,
    primary_id: str,
    host_id: str,
    session: Optional[Session] = None,
) -> None:
    """Record one correlation (and prune stale ones).  Never raises: the
    in-memory map still serves a result handled by this worker.  With
    ``session`` (on ``bind``'s database) it is written in a savepoint on that
    session's connection and committed with the caller's work."""
    try:
        if session is not None:
            with session.begin_nested():
                _store(session, message_id, engine, primary_id, host_id)
            return
        with Session(bind=bind) as own:
            _store(own, message_id, engine, primary_id, host_id)
            own.commit()
    except Exception as exc:  # pylint: disable=broad-exception-caught
        logger.warning("dispatch correlation %s not stored: %s", message_id, exc)


def _store(session: Session, message_id, engine, primary_id, host_id) -> None:
    session.merge(
        models.DispatchCorrelation(
            message_id=str(message_id),
            engine=engine,
            primary_id=str(primary_id),
            host_id=str(host_id),
            created_at=_now(),
        )
    )
    session.query(models.DispatchCorrelation).filter(
        models.DispatchCorrelation.created_at < _now() - KEEP
    ).delete(synchronize_session=False)


def take(
    bind, message_id: str, session: Optional[Session] = None
) -> Optional[Tuple[str, str, str]]:
    """Claim the correlation for ``message_id``: (engine, primary_id,
    host_id), or None.  Claimed means deleted -- only one worker routes a
    result.  With ``session`` (the result handler's, on ``bind``'s database)
    it is claimed in a savepoint on that session's connection, committed
    with the handler's work; otherwise in a transaction of its own."""
    try:
        if session is not None:
            with session.begin_nested():
                return _claim(session, message_id)
        with Session(bind=bind) as own:
            found = _claim(own, message_id)
            own.commit()
            return found
    except Exception as exc:  # pylint: disable=broad-exception-caught
        logger.exception(
            "dispatch correlation %s not read, its result is not routed: %s",
            message_id,
            exc,
        )
        return None


# host_of: the correlation exists but could not be read.
UNREADABLE = "unreadable"


def host_of(session: Session, message_id: str) -> Optional[str]:
    """The host a stored correlation's command was sent to, without claiming
    it; None when none is stored, ``UNREADABLE`` when it cannot be read
    (logged; the caller refuses the result)."""
    try:
        with session.begin_nested():
            row = session.get(models.DispatchCorrelation, str(message_id))
            return None if row is None else str(row.host_id)
    except Exception:  # pylint: disable=broad-exception-caught
        logger.exception(
            "dispatch correlation %s not read; its result is refused", message_id
        )
        return UNREADABLE


def _claim(session: Session, message_id: str) -> Optional[Tuple[str, str, str]]:
    row = session.get(models.DispatchCorrelation, str(message_id))
    if row is None:
        return None
    found = (row.engine, row.primary_id, row.host_id)
    claimed = (
        session.query(models.DispatchCorrelation)
        .filter(models.DispatchCorrelation.message_id == str(message_id))
        .delete(synchronize_session=False)
    )
    return found if claimed else None


def forget(bind, message_id: str, session: Optional[Session] = None) -> None:
    """Drop a correlation this worker routed from memory (in ``session``'s
    savepoint when given, as for ``take``)."""
    try:
        if session is not None:
            with session.begin_nested():
                _delete(session, message_id)
            return
        with Session(bind=bind) as own:
            _delete(own, message_id)
            own.commit()
    except Exception as exc:  # pylint: disable=broad-exception-caught
        logger.warning("dispatch correlation %s not cleared: %s", message_id, exc)


def _delete(session: Session, message_id: str) -> None:
    session.query(models.DispatchCorrelation).filter(
        models.DispatchCorrelation.message_id == str(message_id)
    ).delete(synchronize_session=False)
