# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Secret deletes OpenBAO refused, retried until done (ROADMAP 28.5, Bryan's
decision 2026-12-21).

The automation engine deletes a secret parameter's value from OpenBAO once
nothing needs it: a held run sent, rejected or expired, a script or schedule
replaced or deleted (``automation_secrets.delete``).  When OpenBAO is down at
that moment the delete fails, and the value used to stay in OpenBAO with
nothing pointing at it.  Now the path -- never the value -- is kept in the
tenant's database (``automation_secret_delete``), and a background tick
retries it:

* leader only (``singleton_task``), so one worker retries;
* every tenant database, in that tenant's scope (as
  ``config_mgmt_assignment_tick``), so a tenant's paths are deleted with its
  own OpenBAO mount and token;
* with backoff (1 minute, doubling, at most 6 hours), so a long outage does
  not spin; a row is claimed by a conditional UPDATE that moves its next
  attempt on, so even two passes at once try it once;
* a failed retry is logged at warning once per row, then at debug;
* done when OpenBAO deletes it or reports it already gone; the row goes.

``pending_count`` is shown on the OpenBAO status card (``GET
/api/openbao/status``).

The same tick removes the Mac volume owner passwords of hosts that no longer
exist (``sweep_volume_owner_orphans``, 28.17), and ``host_removal`` keeps a
volume owner path here when OpenBAO refused its delete.
"""

import asyncio
import logging
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Dict, Optional

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from backend.persistence.models import AutomationSecretDelete
from backend.persistence.partitions import get_request_engine, iter_host_databases
from backend.persistence.tenant_context import tenant_scope
from backend.startup.leadership import singleton_task
from backend.startup.tick_runner import run_periodic

logger = logging.getLogger(__name__)

TICK_INTERVAL_SECONDS = 60
ERROR_BACKOFF_SECONDS = 120
RETRY_FIRST_SECONDS = 60
RETRY_MAX_SECONDS = 6 * 3600
BATCH = 100

_TASK: Optional[asyncio.Task] = None


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def backoff(attempts: int) -> timedelta:
    """How long after its ``attempts``-th failed try a path is tried again."""
    exponent = min(max(int(attempts), 0), 20)
    return timedelta(seconds=min(RETRY_FIRST_SECONDS * 2**exponent, RETRY_MAX_SECONDS))


@contextmanager
def _session(engine=None):
    session = sessionmaker(bind=engine or get_request_engine())()
    try:
        yield session
    finally:
        session.close()


def record(reference: str, now: Optional[datetime] = None) -> bool:
    """Keep ``reference`` (an OpenBAO path) to delete later, in the active
    tenant's database.  Never raises; False when it could not be kept (then
    the path is logged, so an administrator can delete it by hand)."""
    if not reference:
        return False
    now = now or _now()
    try:
        with _session() as session:
            known = (
                session.query(AutomationSecretDelete.id)
                .filter(AutomationSecretDelete.secret_ref == reference)
                .first()
            )
            if known is None:
                session.add(
                    AutomationSecretDelete(
                        id=str(uuid.uuid4()),
                        secret_ref=reference,
                        created_at=now,
                        attempts=0,
                        next_attempt_at=now + backoff(0),
                        warned=False,
                    )
                )
                try:
                    session.commit()
                except IntegrityError:
                    session.rollback()  # recorded at the same moment elsewhere
        return True
    except Exception as error:  # pylint: disable=broad-exception-caught
        # The database error names the path at most: the value is never here.
        logger.exception(
            "Could not keep the OpenBAO path %s to delete later (%s); "
            "delete it from OpenBAO by hand",
            # codeql[py/clear-text-logging-sensitive-data] the OpenBAO path to delete, never the secret's value
            reference,
            type(error).__name__,
        )
        return False


def pending_count() -> Optional[int]:
    """How many paths wait to be deleted in the active tenant's database;
    None when it cannot be read (the table is not there yet)."""
    try:
        with _session() as session:
            return session.query(AutomationSecretDelete).count()
    except Exception as error:  # pylint: disable=broad-exception-caught
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure -- an exception class name, no path or value
        logger.debug("Pending secret deletes not counted: %s", type(error).__name__)
        return None


def _claim(engine, row_id: str, due_at: datetime, attempts: int, now) -> bool:
    """Take this attempt of a row: True for exactly one caller."""
    with _session(engine) as session:
        changed = (
            session.query(AutomationSecretDelete)
            .filter(
                AutomationSecretDelete.id == row_id,
                AutomationSecretDelete.next_attempt_at == due_at,
                AutomationSecretDelete.attempts == attempts,
            )
            .update(
                {
                    "attempts": attempts + 1,
                    "next_attempt_at": now + backoff(attempts + 1),
                },
                synchronize_session=False,
            )
        )
        session.commit()
        return changed == 1


def _finish(engine, row_id: str) -> None:
    with _session(engine) as session:
        session.query(AutomationSecretDelete).filter(
            AutomationSecretDelete.id == row_id
        ).delete(synchronize_session=False)
        session.commit()


def _failed(engine, row, error_name: str) -> None:
    """Log a failed retry: at warning the first time for this row."""
    if row.warned:
        logger.debug(
            "Retry %d of deleting %s from OpenBAO failed: %s",
            row.attempts + 1,
            # codeql[py/clear-text-logging-sensitive-data] the OpenBAO path to delete, never the secret's value
            row.secret_ref,
            error_name,
        )
        return
    logger.warning(
        "Could not delete %s from OpenBAO (%s); retrying with backoff (logged once)",
        # codeql[py/clear-text-logging-sensitive-data] the OpenBAO path to delete, never the secret's value
        row.secret_ref,
        error_name,
    )
    with _session(engine) as session:
        session.query(AutomationSecretDelete).filter(
            AutomationSecretDelete.id == row.id
        ).update({"warned": True}, synchronize_session=False)
        session.commit()


def _retry_one(engine, row, now, vault, summary) -> None:
    # pylint: disable=import-outside-toplevel
    from backend.services import (  # noqa: PLC0415
        automation_secrets,
        tenant_secret_scope,
    )

    if tenant_secret_scope.is_foreign(row.secret_ref):
        # Never this tenant's to delete; cannot happen unless the row was
        # copied between databases.  Dropped, and said so.
        logger.warning(
            "Dropped a pending OpenBAO delete of another tenant's path: %s",
            # codeql[py/clear-text-logging-sensitive-data] the OpenBAO path to delete, never the secret's value
            row.secret_ref,
        )
        _finish(engine, row.id)
        return
    if not _claim(engine, row.id, row.next_attempt_at, row.attempts, now):
        return  # another pass took it
    outcome = automation_secrets.try_delete(row.secret_ref, vault=vault)
    if outcome is None:
        _finish(engine, row.id)
        summary["done"] += 1
        if row.warned:
            # codeql[py/clear-text-logging-sensitive-data] the OpenBAO path that was deleted, never the secret's value
            logger.info("Deleted %s from OpenBAO after a retry", row.secret_ref)
        return
    summary["failed"] += 1
    _failed(engine, row, outcome)


def retry_due(engine=None, now=None, vault=None) -> Dict[str, int]:
    """Retry every path due in one database (the active tenant's unless
    ``engine``).  ``{"done": n, "failed": n}``."""
    now = now or _now()
    summary = {"done": 0, "failed": 0}
    with _session(engine) as session:
        due = (
            session.query(AutomationSecretDelete)
            .filter(AutomationSecretDelete.next_attempt_at <= now)
            .order_by(AutomationSecretDelete.next_attempt_at)
            .limit(BATCH)
            .all()
        )
        session.expunge_all()
    for row in due:
        _retry_one(engine, row, now, vault, summary)
    return summary


def sweep_volume_owner_orphans(engine=None, now=None) -> int:
    """Mac volume owner passwords of hosts that no longer exist (28.17): a
    host deleted by any path other than ``host_removal.remove_host`` left
    its row and its OpenBAO entry behind.  The row goes and its path is
    kept here, due now, in the same commit, so the retry pass below deletes
    the entry (and keeps retrying while OpenBAO is down).  The count."""
    # pylint: disable-next=import-outside-toplevel
    from backend.services import volume_owner_credentials  # noqa: PLC0415

    now = now or _now()
    with _session(engine) as session:
        paths = volume_owner_credentials.sweep_orphans(session)
        for path in paths:
            known = (
                session.query(AutomationSecretDelete.id)
                .filter(AutomationSecretDelete.secret_ref == path)
                .first()
            )
            if known is None:
                session.add(
                    AutomationSecretDelete(
                        id=str(uuid.uuid4()),
                        secret_ref=path,
                        created_at=now,
                        attempts=0,
                        next_attempt_at=now,
                        warned=False,
                    )
                )
        session.commit()
    if paths:
        logger.info("Removed %d volume owner password(s) of deleted hosts", len(paths))
    return len(paths)


def _sweep(engine, label: str) -> None:
    try:
        sweep_volume_owner_orphans(engine)
    except Exception:  # pylint: disable=broad-exception-caught
        # A database label and a database error, never a value.
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure -- see above
        logger.exception("Sweeping volume owner passwords failed for %s", label)


def run_one_tick() -> Dict[str, int]:
    """One pass over every tenant database.  Never raises."""
    total = {"done": 0, "failed": 0}
    for label, tenant, db_session in iter_host_databases():
        try:
            engine = db_session.get_bind()
            with tenant_scope(tenant):
                _sweep(engine, label)
                summary = retry_due(engine)
            for key, value in summary.items():
                total[key] += value
        except Exception:  # pylint: disable=broad-exception-caught
            # A database label and a database error; OpenBAO errors never
            # get here (try_delete returns their class name), nor any value.
            # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure -- see above
            logger.exception("Retrying secret deletes failed for %s", label)
        finally:
            db_session.close()
    return total


async def secret_delete_tick_service() -> None:
    await run_periodic(
        "Automation secret delete retries",
        run_one_tick,
        TICK_INTERVAL_SECONDS,
        ERROR_BACKOFF_SECONDS,
        logger=logger,
    )


def start():
    """Start the retry tick on the leader; the task, or None.  Never fatal."""
    global _TASK  # pylint: disable=global-statement
    if _TASK is not None and not _TASK.done():
        return _TASK
    coro = secret_delete_tick_service()
    try:
        _TASK = singleton_task(coro)
        return _TASK
    except Exception as exc:  # pylint: disable=broad-exception-caught
        coro.close()  # never scheduled: no "coroutine was never awaited"
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure -- a task start error; no path or value is in scope
        logger.warning("Secret delete retries did not start: %s", exc)
        return None
