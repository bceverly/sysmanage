# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Sign the messages already waiting in the queue when this installation's
command-signing keys are first made (ROADMAP 28.4).

Messages are signed where they are queued (queue_operations.enqueue_message),
never where they are sent: a row written straight into the database must stay
unsigned, so agents holding command keys refuse it.  But that also left every
message queued BEFORE the upgrade unsigned -- a maintenance-window job or a
command for an offline host, held for up to ``held_max_age_hours`` -- and the
agents, which receive the keys on their next connection, then refused them.

So once, at the moment the keys are first created (command_keys._first_key,
i.e. the first message queued after the upgrade), the outbound messages still
waiting are signed.  Nothing else ever runs this: a row planted later stays
unsigned and refused, and one planted before the keys existed was planted
when the server signed nothing at all.
"""

from __future__ import annotations

import json
import threading

from backend.persistence.models import MessageQueue
from backend.utils.verbosity_logger import get_logger
from backend.websocket.queue_enums import QueueDirection, QueueStatus

logger = get_logger("backend.security.queued_before_keys")

WAITING = (QueueStatus.PENDING, QueueStatus.IN_PROGRESS, QueueStatus.SENT)


def _sign_rows(session) -> int:
    from backend.security import command_keys  # noqa: PLC0415

    signed = 0
    rows = (
        session.query(MessageQueue)
        .filter(
            MessageQueue.direction == QueueDirection.OUTBOUND,
            MessageQueue.status.in_(WAITING),
            MessageQueue.host_id.isnot(None),
        )
        .all()
    )
    for row in rows:
        try:
            data = json.loads(row.message_data)
        except (TypeError, ValueError):
            continue
        if not isinstance(data, dict) or data.get("signature") is not None:
            continue
        data = command_keys.sign_envelope(data, row.host_id, row.scheduled_at)
        if data.get("signature") is None:
            return signed  # this server cannot sign after all
        row.message_data = json.dumps(data, default=str)
        signed += 1
    session.commit()
    return signed


def sign_waiting_messages(databases=None) -> int:
    """Sign every unsigned outbound message still waiting, in the bootstrap
    and every tenant database.  Returns how many were signed; never raises."""
    if databases is None:
        from backend.persistence.partitions import (  # noqa: PLC0415
            iter_host_databases,
        )

        databases = iter_host_databases()
    total = 0
    for label, _, session in databases:
        try:
            total += _sign_rows(session)
        except Exception as error:  # pylint: disable=broad-exception-caught
            session.rollback()
            logger.error("Could not sign the messages queued in %s: %s", label, error)
        finally:
            session.close()
    if total:
        logger.info("Signed %d message(s) queued before the command keys", total)
    return total


def start() -> None:
    """Run the sweep in the background: the caller is queuing a message."""
    threading.Thread(
        target=sign_waiting_messages, name="sign-queued-before-keys", daemon=True
    ).start()
