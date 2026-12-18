# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Enqueue-time checks for the SysManage message queue.

Split out of ``backend.websocket.queue_operations``: before a message is
written, ``duplicate_of`` validates the target host, refuses commands the
agent cannot route, and finds an already-queued copy of the same message.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict

from sqlalchemy.orm import Session

from backend.i18n import _
from backend.persistence.models import Host, MessageQueue
from backend.utils.verbosity_logger import get_logger
from backend.websocket.queue_enums import QueueDirection, QueueStatus

logger = get_logger("backend.websocket.queue_operations")


@dataclass
class EnqueueTarget:
    """What is being queued, and for whom."""

    message_type: str
    message_data: Dict[str, Any]
    direction: str
    host_id: str | None
    host_verified: bool

    @property
    def is_host_command(self) -> bool:
        """An outbound command addressed to one host."""
        return (
            self.message_type == "command"
            and self.direction == QueueDirection.OUTBOUND
            and self.host_id is not None
        )


def _validated_host(db: Session, target: EnqueueTarget):
    """Validate host_id exists if provided; the host row, or None."""
    skip_check = target.host_verified and target.direction == QueueDirection.INBOUND
    if target.host_id is None or skip_check:
        return None
    host = db.query(Host).filter(Host.id == target.host_id).first()
    if not host:
        raise ValueError(
            _("Host ID {host_id} not found").format(host_id=target.host_id)
        )
    return host


def _same_execution_command(db: Session, host_id, execution_id):
    """First check: Same execution_id already queued."""
    return (
        db.query(MessageQueue)
        .filter(
            MessageQueue.host_id == host_id,
            MessageQueue.message_type == "command",
            MessageQueue.direction == QueueDirection.OUTBOUND,
            MessageQueue.status.in_([QueueStatus.PENDING, QueueStatus.IN_PROGRESS]),
            MessageQueue.message_data.contains(
                f'"execution_id": "{execution_id}"', autoescape=True
            ),
        )
        .first()
    )


def _similar_recent_command(db: Session, host_id, script_content):
    """Second check: Same script content within 10 seconds.

    Prevents rapid duplicate requests.
    """
    recent_threshold = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(
        seconds=10
    )
    return (
        db.query(MessageQueue)
        .filter(
            MessageQueue.host_id == host_id,
            MessageQueue.message_type == "command",
            MessageQueue.direction == QueueDirection.OUTBOUND,
            MessageQueue.status.in_(
                [
                    QueueStatus.PENDING,
                    QueueStatus.IN_PROGRESS,
                    QueueStatus.SENT,
                ]
            ),
            MessageQueue.created_at > recent_threshold,
            # First 100 chars; a % or _ in a script is a character, not a
            # wildcard that matches another queued script (28.5).
            MessageQueue.message_data.contains(
                f'"script_content": "{script_content[:100]}"', autoescape=True
            ),
        )
        .first()
    )


def _duplicate_script_execution(db: Session, target: EnqueueTarget):
    """Duplicate script execution command already queued; its message_id."""
    message_data = target.message_data
    execution_id = message_data.get("execution_id")
    script_content = message_data.get("parameters", {}).get("script_content")

    existing_command = _same_execution_command(db, target.host_id, execution_id)
    if existing_command:
        logger.warning(
            "Duplicate script execution command for execution_id %s already queued (message_id: %s), skipping",
            execution_id,
            existing_command.message_id,
        )
        return existing_command.message_id

    if not script_content:
        return None
    similar_command = _similar_recent_command(db, target.host_id, script_content)
    if similar_command:
        logger.warning(
            "Duplicate script execution with similar content within 10 seconds (message_id: %s), skipping new execution_id %s",
            similar_command.message_id,
            execution_id,
        )
        return similar_command.message_id
    return None


def _already_queued(db: Session, message_id: str) -> bool:
    """Check for duplicate message_id to prevent re-enqueuing the same message.

    This can happen when agents retry/reconnect and resend messages.  One
    column, not the whole row as an object: this runs for every agent
    message on the thread serving every agent, and loading the whole row
    (payload and all) as an object was most of the enqueue's cost in the
    Phase 22 profile.
    """
    existing = (
        db.query(MessageQueue.status)
        .filter(MessageQueue.message_id == message_id)
        .first()
    )
    if not existing:
        return False
    logger.debug(
        "Message %s already exists in queue (status=%s), skipping duplicate enqueue",
        message_id,
        existing[0],
    )
    return True


def duplicate_of(db: Session, target: EnqueueTarget, message_id: str) -> str | None:
    """Run the enqueue checks; the message_id to return instead, or None.

    Raises ValueError for an unknown host, and whatever
    ``assert_host_supports`` raises for a command the host cannot route.
    """
    host = _validated_host(db, target)

    # Phase 19: refuse a command the agent has told us it cannot route.
    # Gated HERE rather than at the ~53 call sites of
    # ``create_command_message`` because this is the one place a target
    # host and a command type are both in hand -- so a new endpoint
    # cannot forget the check, and none of the existing ones change.
    if target.is_host_command:
        from backend.services.agent_capability_service import (  # noqa: PLC0415
            assert_host_supports,
            command_type_of,
        )

        assert_host_supports(host, command_type_of(target.message_data))

    # Check for duplicate script execution commands to prevent multiple queuing
    if target.is_host_command and "execution_id" in target.message_data:
        duplicate_id = _duplicate_script_execution(db, target)
        if duplicate_id is not None:
            return duplicate_id

    if _already_queued(db, message_id):
        return message_id
    return None
