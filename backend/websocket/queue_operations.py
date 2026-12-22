# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Core Queue Operations for SysManage.
Handles message enqueuing, dequeuing, and status updates.
"""

import json
import random
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

from sqlalchemy import and_, asc, or_
from sqlalchemy.orm import Session, sessionmaker

from backend.i18n import _
from backend.persistence.db import get_db
from backend.persistence.models import MessageQueue
from backend.utils.verbosity_logger import get_logger
from backend.websocket import queue_enqueue_guards as enqueue_guards
from backend.websocket import queue_secrets
from backend.websocket.queue_enums import Priority, QueueDirection, QueueStatus

logger = get_logger(__name__)

# Statuses an outbound command can be in when the agent's acknowledgment or
# result arrives LATE: the no-ack sweep scheduled a retry (pending), a resend
# is mid-flight (in_progress), or the retries ran out (failed / expired).
LATE_CLOSABLE = (
    QueueStatus.PENDING,
    QueueStatus.IN_PROGRESS,
    QueueStatus.FAILED,
    QueueStatus.EXPIRED,
)


def close_out_late(message, how: str) -> None:
    """Mark an outbound command COMPLETED because the agent proved it got it.

    Production, 2026-10-16: an ``apply_updates`` to a host reconnecting after
    a server upgrade ran out of retries ("No acknowledgment received within
    60 seconds") a minute before its acknowledgment arrived, then reported
    11 of 11 updates installed -- and the row stayed FAILED, so the UI said
    the work failed.  Discarding a late acknowledgment while a retry was
    scheduled also re-sent a command the agent had already run.  The prior
    error is kept, prefixed, so the history still shows the retries.
    """
    was = message.status
    message.status = QueueStatus.COMPLETED
    message.completed_at = datetime.now(timezone.utc).replace(tzinfo=None)
    note = f"completed by a late {how} (was {was})"
    message.error_message = (
        f"{note}; earlier: {message.error_message}" if message.error_message else note
    )[:2000]
    queue_secrets.scrub(message)
    logger.info(
        "LATE %s: message %s for host %s closed as completed (was %s)",
        how.upper(),
        message.message_id,
        message.host_id,
        was,
    )


def _envelope_message_id(message) -> Any:
    try:
        data = message.message_data
        data = json.loads(data) if isinstance(data, str) else data
        return (data or {}).get("message_id")
    except (TypeError, ValueError):
        return None


def _open_enqueue_session(host_id) -> Session:
    """Open the session a self-managed enqueue writes through.

    Phase 13.1 #2 (per-tenant queues): a host-targeted message is written
    to that host's TENANT queue.  ``tenant_engine_for_host`` returns None
    for unbound hosts / collapsed mode, so we stay on the default
    ``get_db()`` path (and existing behavior) until a host is actually
    bound to a tenant.  (Messages with host_id=None -- host determined
    during processing -- stay on the main queue; they can't be routed
    without a host.)
    """
    from backend.persistence.partitions import (  # noqa: PLC0415
        tenant_engine_for_host,
    )

    tenant_engine = tenant_engine_for_host(host_id)
    if tenant_engine is None:
        return next(get_db())
    return sessionmaker(bind=tenant_engine)()


def _write_queue_item(db: Session, message_id: str, session_provided: bool) -> None:
    """Self-managed session: commit.  A provided session: flush.

    The caller commits a provided session.  (Phase 22: a read-back of the
    row after each write was 21% of the enqueue's time in the 20-tenant
    profile -- it re-read what this session had just written, and a failed
    write raises here anyway.)
    """
    try:
        if session_provided:
            db.flush()
        else:
            db.commit()
    except Exception as write_error:
        logger.exception(
            "Writing message %s to the queue failed: %s",
            message_id,
            write_error,
        )
        raise


class QueueOperations:
    """Core operations for message queue management."""

    def enqueue_message(  # pylint: disable=too-many-positional-arguments  # NOSONAR
        self,
        message_type: str,
        message_data: Dict[str, Any],
        direction: str | QueueDirection,
        host_id: str | None = None,
        priority: str | Priority = Priority.NORMAL,
        message_id: str | None = None,
        scheduled_at: datetime | None = None,
        max_retries: int = 3,
        correlation_id: str | None = None,
        reply_to: str | None = None,
        db: Session | None = None,
        host_verified: bool = False,
        carries_secrets: bool = False,
    ) -> str:
        """
        Add a message to the server queue.

        ``host_verified`` skips the "does this host exist" query for an INBOUND
        message from a session that has just proven its host (Phase 22.0/22.2:
        one round trip per agent message, on the thread serving every agent).

        Args:
            message_type: Type of message (e.g., 'command', 'broadcast')
            message_data: Message payload as dictionary
            direction: Message direction (inbound/outbound)
            host_id: Target host ID (None for broadcast messages)
            priority: Message priority (low/normal/high/urgent)
            message_id: Optional custom message ID (UUID will be generated if not provided)
            scheduled_at: Optional time to process message (for delays)
            max_retries: Maximum retry attempts
            correlation_id: Optional correlation ID for request/response tracking
            reply_to: Optional message ID this is replying to
            db: Optional database session (will create if not provided)
            carries_secrets: The body holds a secret in clear; it is replaced
                with a marker once the message settles (``queue_secrets``,
                which also recognizes the usual secret-bearing commands)

        Returns:
            str: Message ID of queued message
        """
        if message_id is None:
            message_id = str(uuid.uuid4())

        # Ensure direction, priority, and message_type are strings
        direction = getattr(direction, "value", direction)
        priority = getattr(priority, "value", priority)
        message_type = getattr(message_type, "value", message_type)

        # Classified before anything is added below (the signature and the
        # volume owner ciphertext are not secrets in clear).
        carries_secrets = carries_secrets or (
            direction == QueueDirection.OUTBOUND
            and queue_secrets.carries_secrets(message_data)
        )

        # ROADMAP 28.4: a message for a host is signed HERE, where it is
        # queued, so a row that bypassed this code carries no signature and
        # an agent holding command keys refuses it.
        if direction == QueueDirection.OUTBOUND and host_id is not None:
            from backend.security import command_keys  # noqa: PLC0415
            from backend.services import volume_owner_dispatch  # noqa: PLC0415

            # A command that installs macOS carries the Mac's volume owner
            # password, encrypted to the host, under the signature (2026-12-20).
            message_data = volume_owner_dispatch.attach(db, host_id, message_data)
            message_data = command_keys.sign_envelope(
                message_data, host_id, scheduled_at
            )

        # Serialize message data
        serialized_data = json.dumps(message_data, default=str)

        session_provided = db is not None
        if not session_provided:
            db = _open_enqueue_session(host_id)

        try:
            if direction == "outbound" and host_id is not None:
                # Four-eyes (28.5): a person or API key sending commands to
                # more hosts one at a time than the tenant's threshold is held
                # (raises fleet_rate_hold.RateHeld before anything is queued).
                # Counted in the session that queues it, so the ledger row and
                # the sender's lock end with the queue row's transaction --
                # also when this opened its own session (that was not counted).
                from backend.services import (  # noqa: PLC0415  pylint: disable=import-outside-toplevel
                    fleet_rate_hold,
                )

                fleet_rate_hold.on_command(db, host_id, message_type, message_data)

            duplicate_id = enqueue_guards.duplicate_of(
                db,
                enqueue_guards.EnqueueTarget(
                    message_type, message_data, direction, host_id, host_verified
                ),
                message_id,
            )
            if duplicate_id is not None:
                return duplicate_id

            queue_item = MessageQueue(
                host_id=host_id,
                message_id=message_id,
                direction=direction,
                message_type=message_type,
                message_data=serialized_data,
                status=QueueStatus.PENDING,
                priority=priority,
                max_retries=max_retries,
                scheduled_at=scheduled_at,
                correlation_id=correlation_id,
                reply_to=reply_to,
                created_at=datetime.now(timezone.utc).replace(tzinfo=None),
                carries_secrets=carries_secrets,
            )

            db.add(queue_item)

            # Add debug logging before commit
            logger.debug(
                "About to commit message %s (type=%s) to database, session_provided=%s",
                message_id,
                message_type,
                session_provided,
            )

            _write_queue_item(db, message_id, session_provided)

            logger.debug(
                _(
                    "Enqueued message: id=%(message_id)s, type=%(message_type)s, direction=%(direction)s, host_id=%(host_id)s"
                ),
                {
                    "message_id": message_id,
                    "message_type": message_type,
                    "direction": direction,
                    "host_id": host_id,
                },
            )

        except Exception:
            if not session_provided:
                db.rollback()
            raise
        finally:
            if not session_provided:
                db.close()

        return message_id

    def dequeue_messages_for_host(  # pylint: disable=too-many-positional-arguments
        self,
        host_id: str,
        direction: str | QueueDirection = QueueDirection.OUTBOUND,
        limit: int = 10,
        priority_order: bool = True,
        db: Session = None,
    ) -> List[MessageQueue]:
        """
        Get pending messages for a specific host.

        Args:
            host_id: Target host ID
            direction: Message direction to dequeue
            limit: Maximum number of messages to return
            priority_order: Whether to order by priority (urgent first)
            db: Optional database session

        Returns:
            List[MessageQueue]: Ready messages ordered by priority/creation time
        """
        if hasattr(direction, "value"):
            direction = direction.value

        now = datetime.now(timezone.utc).replace(tzinfo=None)

        session_provided = db is not None
        if not session_provided:
            db = next(get_db())

        try:
            query = db.query(MessageQueue).filter(
                and_(
                    MessageQueue.host_id == host_id,
                    MessageQueue.direction == direction,
                    MessageQueue.status == QueueStatus.PENDING,
                    MessageQueue.expired_at.is_(None),
                    or_(
                        MessageQueue.scheduled_at.is_(None),
                        MessageQueue.scheduled_at <= now,
                    ),
                )
            )

            # Order by creation time first; if priority_order is requested,
            # additional sorting by priority is done in Python after the query
            query = query.order_by(asc(MessageQueue.created_at))

            messages = query.limit(limit).all()

            # Sort by priority if requested
            if priority_order and messages:
                priority_map = {
                    Priority.URGENT: 4,
                    Priority.HIGH: 3,
                    Priority.NORMAL: 2,
                    Priority.LOW: 1,
                }
                # Higher priority first, then OLDER first.  (One key with
                # reverse=True also reversed the time order: within a priority
                # the newest message was taken first -- the same bug the agent's
                # queue had.)
                messages.sort(
                    key=lambda m: (-priority_map.get(m.priority, 0), m.created_at)
                )

            return messages

        finally:
            if not session_provided:
                db.close()

    def dequeue_broadcast_messages(
        self,
        direction: str | QueueDirection = QueueDirection.OUTBOUND,
        limit: int = 10,
        db: Session = None,
    ) -> List[MessageQueue]:
        """
        Get pending broadcast messages (messages without specific host_id).

        Args:
            direction: Message direction to dequeue
            limit: Maximum number of messages to return
            db: Optional database session

        Returns:
            List[MessageQueue]: Ready broadcast messages
        """
        if hasattr(direction, "value"):
            direction = direction.value

        now = datetime.now(timezone.utc).replace(tzinfo=None)

        session_provided = db is not None
        if not session_provided:
            db = next(get_db())

        try:
            query = (
                db.query(MessageQueue)
                .filter(
                    and_(
                        MessageQueue.host_id.is_(None),  # Broadcast messages
                        MessageQueue.direction == direction,
                        MessageQueue.status == QueueStatus.PENDING,
                        or_(
                            MessageQueue.scheduled_at.is_(None),
                            MessageQueue.scheduled_at <= now,
                        ),
                    )
                )
                .order_by(asc(MessageQueue.created_at))
                .limit(limit)
            )

            return query.all()

        finally:
            if not session_provided:
                db.close()

    def mark_processing(self, message_id: str, db: Session = None) -> bool:
        """
        Mark a message as currently being processed.

        Args:
            message_id: ID of message to mark as in progress
            db: Optional database session

        Returns:
            bool: True if successfully marked, False if message not found or already processed
        """
        session_provided = db is not None
        if not session_provided:
            db = next(get_db())

        try:
            # Phase 22.2: claim with ONE conditional UPDATE.  The old read-
            # then-write let two workers both see PENDING and both process the
            # message; now exactly one UPDATE matches the row.
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            claimed = (
                db.query(MessageQueue)
                .filter(
                    MessageQueue.message_id == message_id,
                    MessageQueue.status == QueueStatus.PENDING,
                )
                .update(
                    {"status": QueueStatus.IN_PROGRESS, "started_at": now},
                    # "evaluate": no extra SELECT per claim (Phase 22.2).
                    synchronize_session="evaluate",
                )
            )
            if not claimed:
                status = (
                    db.query(MessageQueue.status)
                    .filter(MessageQueue.message_id == message_id)
                    .scalar()
                )
                if status is None:
                    logger.warning(
                        "mark_processing: Message %s not found in database",
                        message_id,
                    )
                else:
                    logger.warning(
                        "mark_processing: Message %s has status %s (expected PENDING)",
                        message_id,
                        status,
                    )
                return False

            # Always flush to ensure the status change is visible to other queries
            # within the same session/transaction
            db.flush()

            if not session_provided:
                db.commit()

            logger.debug(_("Marked message as processing: %s"), message_id)
            return True

        except Exception as e:
            if not session_provided:
                db.rollback()
            logger.exception(
                _("Failed to mark message %(message_id)s as processing: %(error)s"),
                {"message_id": message_id, "error": str(e)},
            )
            return False
        finally:
            if not session_provided:
                db.close()

    def mark_completed(self, message_id: str, db: Session = None) -> bool:
        """
        Mark a message as successfully processed.

        Args:
            message_id: ID of message to mark as completed
            db: Optional database session

        Returns:
            bool: True if successfully marked, False if message not found
        """
        session_provided = db is not None
        if not session_provided:
            db = next(get_db())

        try:
            # One UPDATE, no load-then-write (Phase 22.2: per-message status
            # bookkeeping was 12% of the inbound drain's time).
            updated = (
                db.query(MessageQueue)
                .filter(MessageQueue.message_id == message_id)
                .update(
                    {
                        "status": QueueStatus.COMPLETED,
                        "completed_at": datetime.now(timezone.utc).replace(tzinfo=None),
                    },
                    synchronize_session="evaluate",
                )
            )
            if not updated:
                return False
            # A flagged body is scrubbed by the next expiry pass
            # (queue_secrets.scrub_settled): a lookup here would cost every
            # inbound message a round trip.

            if not session_provided:
                db.commit()

            logger.debug(_("Marked message as completed: %s"), message_id)
            return True

        except Exception as e:
            if not session_provided:
                db.rollback()
            logger.exception(
                _("Failed to mark message %(message_id)s as completed: %(error)s"),
                {"message_id": message_id, "error": str(e)},
            )
            return False
        finally:
            if not session_provided:
                db.close()

    # How far back a result may reach for its command.  A result arriving
    # later than this is not "late", it is from another era -- leave it.
    RESULT_LOOKBACK = timedelta(days=2)
    RESULT_CANDIDATES_LIMIT = 200

    def complete_on_result(self, command_id: str, host_id, db: Session) -> bool:
        """A command result proves receipt: close the command's queue row.

        The agent echoes the ENVELOPE's ``message_id`` as ``command_id``, which
        is the queue row's id for most commands but not for ones built with
        ``create_command_message`` (e.g. ``apply_updates``), so both are
        matched.  Only the reporting host's own outbound commands are
        considered, and only ones not already completed.  Caller commits.
        """
        if not command_id or host_id is None:
            return False
        try:
            host_id = uuid.UUID(str(host_id))
        except ValueError:
            return False
        row = (
            db.query(MessageQueue)
            .filter(
                MessageQueue.message_id == str(command_id),
                MessageQueue.host_id == host_id,
                MessageQueue.direction == QueueDirection.OUTBOUND,
            )
            .first()
        )
        if row is None:
            since = (
                datetime.now(timezone.utc).replace(tzinfo=None) - self.RESULT_LOOKBACK
            )
            candidates = (
                db.query(MessageQueue)
                .filter(
                    MessageQueue.host_id == host_id,
                    MessageQueue.direction == QueueDirection.OUTBOUND,
                    MessageQueue.status.in_((QueueStatus.SENT,) + LATE_CLOSABLE),
                    MessageQueue.created_at >= since,
                )
                .order_by(MessageQueue.created_at.desc())
                .limit(self.RESULT_CANDIDATES_LIMIT)
                .all()
            )
            row = next(
                (c for c in candidates if _envelope_message_id(c) == str(command_id)),
                None,
            )
        if row is None or row.status == QueueStatus.COMPLETED:
            return False
        if row.status == QueueStatus.SENT:
            row.status = QueueStatus.COMPLETED
            row.completed_at = datetime.now(timezone.utc).replace(tzinfo=None)
            queue_secrets.scrub(row)
            return True
        close_out_late(row, "result")
        return True

    def mark_sent(self, message_id: str, db: Session = None) -> bool:
        """
        Mark a message as sent to the agent, awaiting acknowledgment.

        This status indicates the message was successfully transmitted over the
        websocket, but we haven't received confirmation the agent processed it.

        Args:
            message_id: ID of message to mark as sent
            db: Optional database session

        Returns:
            bool: True if successfully marked, False if message not found
        """
        session_provided = db is not None
        if not session_provided:
            db = next(get_db())

        try:
            message = db.query(MessageQueue).filter_by(message_id=message_id).first()

            if not message:
                return False
            if message.status == QueueStatus.COMPLETED:
                # A late acknowledgment of an EARLIER delivery closed it while
                # this resend was in flight; SENT would restart the no-ack
                # retries for work the agent already confirmed.
                return True

            message.status = QueueStatus.SENT
            message.started_at = datetime.now(timezone.utc).replace(tzinfo=None)

            if not session_provided:
                db.commit()

            logger.debug(_("Marked message as sent (awaiting ack): %s"), message_id)
            return True

        except Exception as e:
            if not session_provided:
                db.rollback()
            logger.exception(
                _("Failed to mark message %(message_id)s as sent: %(error)s"),
                {"message_id": message_id, "error": str(e)},
            )
            return False
        finally:
            if not session_provided:
                db.close()

    def mark_acknowledged(self, message_id: str, db: Session = None) -> bool:
        """
        Mark a sent message as acknowledged by the agent.

        This marks the message as COMPLETED since the agent confirmed receipt.

        Args:
            message_id: ID of message that was acknowledged
            db: Optional database session

        Returns:
            bool: True if successfully marked, False if message not found or wrong status
        """
        session_provided = db is not None
        if not session_provided:
            db = next(get_db())

        try:
            message = db.query(MessageQueue).filter_by(message_id=message_id).first()

            if not message:
                logger.warning(_("Cannot acknowledge unknown message: %s"), message_id)
                return False

            if message.status == QueueStatus.COMPLETED:
                return True  # idempotent: a duplicate ack of finished work
            if message.status == QueueStatus.SENT:
                message.status = QueueStatus.COMPLETED
                message.completed_at = datetime.now(timezone.utc).replace(tzinfo=None)
                queue_secrets.scrub(message)
                if not session_provided:
                    db.commit()
                logger.info(_("Message acknowledged by agent: %s"), message_id)
                return True
            if message.direction != QueueDirection.OUTBOUND:
                return False
            close_out_late(message, "acknowledgment")
            if not session_provided:
                db.commit()
            return True

        except Exception as e:
            if not session_provided:
                db.rollback()
            logger.exception(
                _("Failed to mark message %(message_id)s as acknowledged: %(error)s"),
                {"message_id": message_id, "error": str(e)},
            )
            return False
        finally:
            if not session_provided:
                db.close()

    # Phase 22.2: the no-ack sweep is bounded and claims each row atomically.
    # It used to load EVERY stale SENT row at once (a 10k-host push nobody
    # acknowledged = 10k rows, 10k warnings) and, with several workers, two
    # workers could both retry one message and double its retry count.
    NO_ACK_SWEEP_LIMIT = 500

    def retry_unacknowledged_messages(  # NOSONAR
        self, timeout_seconds: int = 60, db: Session = None
    ) -> int:
        """
        Schedule a retry for SENT messages not acknowledged within the timeout
        (the send succeeded but the agent disconnected or crashed first).

        At most ``NO_ACK_SWEEP_LIMIT`` per call, oldest first; each row is
        claimed with one conditional UPDATE so only one worker retries it.

        Returns:
            int: Number of messages marked for retry
        """
        session_provided = db is not None
        if not session_provided:
            db = next(get_db())

        try:
            cutoff_time = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(
                seconds=timeout_seconds
            )
            stale = (
                db.query(MessageQueue.message_id, MessageQueue.message_data)
                .filter(
                    MessageQueue.status == QueueStatus.SENT,
                    MessageQueue.started_at < cutoff_time,
                )
                .order_by(asc(MessageQueue.started_at))
                .limit(self.NO_ACK_SWEEP_LIMIT)
                .all()
            )

            retry_count = 0
            for message_id, message_data in stale:
                claimed = (
                    db.query(MessageQueue)
                    .filter(
                        MessageQueue.message_id == message_id,
                        MessageQueue.status == QueueStatus.SENT,
                    )
                    .update(
                        {"status": QueueStatus.IN_PROGRESS},
                        synchronize_session="fetch",
                    )
                )
                if not claimed:
                    continue  # acknowledged meanwhile, or another worker has it
                _log_no_ack(message_id, message_data)
                if self.mark_failed(
                    message_id,
                    error_message=_("No acknowledgment received within %d seconds")
                    % timeout_seconds,
                    retry=True,
                    db=db,
                ):
                    retry_count += 1

            if not session_provided:
                db.commit()

            if retry_count > 0:
                logger.warning(
                    _("Scheduled %d unacknowledged messages for retry"), retry_count
                )

            return retry_count

        except Exception as e:
            if not session_provided:
                db.rollback()
            logger.exception(_("Error retrying unacknowledged messages: %s"), str(e))
            return 0
        finally:
            if not session_provided:
                db.close()

    def mark_failed(
        self,
        message_id: str,
        error_message: str = None,
        retry: bool = True,
        db: Session = None,
    ) -> bool:
        """
        Mark a message as failed and optionally retry.

        Args:
            message_id: ID of message to mark as failed
            error_message: Optional error description
            retry: Whether to retry the message if retries are available
            db: Optional database session

        Returns:
            bool: True if successfully marked, False if message not found
        """
        session_provided = db is not None
        if not session_provided:
            db = next(get_db())

        try:
            message = db.query(MessageQueue).filter_by(message_id=message_id).first()

            if not message:
                return False
            if message.status == QueueStatus.COMPLETED:
                # Closed by a (late) acknowledgment or result meanwhile: a
                # send failure on a redundant resend must not reopen it.
                return True

            message.retry_count += 1
            message.last_error_at = datetime.now(timezone.utc).replace(tzinfo=None)

            if error_message:
                message.error_message = error_message

            # Check if we should retry or mark as permanently failed
            if retry and message.retry_count < message.max_retries:
                # Reset to pending for retry with exponential backoff
                message.status = QueueStatus.PENDING
                # Max 1 hour, jittered +/-20% (Phase 22.2): messages that
                # failed together (a database blip) must not all come back in
                # the same second and fail together again.
                backoff_seconds = min(
                    60 * (2 ** (message.retry_count - 1)), 3600
                ) * random.uniform(
                    0.8, 1.2
                )  # nosec B311  # NOSONAR - jitter, not security
                message.scheduled_at = datetime.now(timezone.utc).replace(
                    tzinfo=None
                ) + timedelta(seconds=backoff_seconds)
                message.started_at = None  # Reset processing timestamp

                logger.debug(
                    _(
                        "Message %(message_id)s failed (attempt %(attempt)d/%(max_retries)d), scheduled for retry in %(backoff)d seconds"
                    ),
                    {
                        "message_id": message_id,
                        "attempt": message.retry_count,
                        "max_retries": message.max_retries,
                        "backoff": backoff_seconds,
                    },
                )
            else:
                # Max retries reached or retry disabled
                message.status = QueueStatus.FAILED
                message.completed_at = datetime.now(timezone.utc).replace(tzinfo=None)
                queue_secrets.scrub(message)

                logger.warning(
                    _(
                        "Message %(message_id)s permanently failed after %(attempts)d attempts: %(error)s"
                    ),
                    {
                        "message_id": message_id,
                        "attempts": message.retry_count,
                        "error": error_message,
                    },
                )

            if not session_provided:
                db.commit()

            return True

        except Exception as e:
            if not session_provided:
                db.rollback()
            logger.exception(
                _("Failed to mark message %(message_id)s as failed: %(error)s"),
                {"message_id": message_id, "error": str(e)},
            )
            return False
        finally:
            if not session_provided:
                db.close()

    def deserialize_message_data(self, message: MessageQueue) -> Dict[str, Any]:
        """
        Deserialize message data from JSON.

        Args:
            message: MessageQueue instance

        Returns:
            Dict[str, Any]: Deserialized message data
        """
        try:
            return json.loads(message.message_data)
        except (json.JSONDecodeError, TypeError) as e:
            logger.exception(
                _("Failed to deserialize message %(message_id)s: %(error)s"),
                {"message_id": message.message_id, "error": str(e)},
            )
            return {}


def _log_no_ack(message_id, message_data) -> None:
    """One line per unacknowledged message at debug level; create_child_host
    keeps its warning (a VM half-created on an agent is worth a look)."""
    try:
        data = (
            json.loads(message_data) if isinstance(message_data, str) else message_data
        ) or {}
        command = data.get("data", {})
        if command.get("command_type") == "create_child_host":
            logger.warning(
                "NO ACK RECEIVED for create_child_host: message_id=%s, "
                "distribution=%s - scheduling retry",
                message_id,
                command.get("parameters", {}).get("distribution", "unknown"),
            )
            return
        logger.debug(
            "No ack for %s (%s); scheduling retry",
            message_id,
            command.get("command_type", "unknown"),
        )
    except (ValueError, AttributeError, TypeError):
        logger.debug("No ack for %s; scheduling retry", message_id)
