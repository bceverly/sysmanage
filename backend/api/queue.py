# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Queue Management API endpoints for managing message queues.

A message's body is shown only to a holder of the "View Queue Message
Bodies" role (bodies hold commands, scripts and host details; it came with
"Delete Queue Message" until 2026-12-23, and migration q178qbodies granted it
to every holder of that role), and a body that still holds a secret is shown
as the ``queue_secrets`` marker, to everyone.  The list gives every signed-in
user the metadata; deleting still needs Delete Queue Message.
"""

import asyncio
import json
import logging
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session, sessionmaker

from backend.auth.auth_bearer import get_current_user, require_authenticated_user
from backend.i18n import _
from backend.persistence import db, models
from backend.persistence.db import get_db
from backend.persistence.models import MessageQueue
from backend.security.roles import SecurityRoles
from backend.utils.verbosity_logger import sanitize_log
from backend.websocket import queue_secrets
from backend.websocket.queue_manager import server_queue_manager

logger = logging.getLogger(__name__)

router = APIRouter()


def _may_read_bodies(user) -> bool:
    """Whether ``user`` may see message bodies: View Queue Message Bodies."""
    return bool(user.has_role(SecurityRoles.VIEW_QUEUE_MESSAGE_BODIES))


def _get_failed_messages_sync(with_bodies: bool = False) -> List[Dict[str, Any]]:
    """
    Synchronous helper function to retrieve failed messages.
    This runs in a thread pool to avoid blocking the event loop.
    """
    session_local = sessionmaker(
        autocommit=False, autoflush=False, bind=db.get_engine()
    )

    with session_local() as session:
        try:
            # Query for expired messages
            failed_messages = (
                session.query(MessageQueue)
                .filter(MessageQueue.expired_at.is_not(None))
                .order_by(MessageQueue.expired_at.desc())
                .all()
            )

            result = []
            for message in failed_messages:
                # Deserialize message data to get type information
                try:
                    message_data = server_queue_manager.deserialize_message_data(
                        message
                    )
                    message_type = message_data.get("type", "unknown")
                except Exception:
                    message_type = "unknown"

                result.append(
                    {
                        "id": message.message_id,
                        "type": message_type,
                        "direction": (
                            message.direction.value
                            if hasattr(message.direction, "value")
                            else message.direction
                        ),
                        "timestamp": (
                            message.expired_at.isoformat()
                            if message.expired_at
                            else None
                        ),
                        "created_at": (
                            message.created_at.isoformat()
                            if message.created_at
                            else None
                        ),
                        "host_id": message.host_id,
                        "priority": message.priority,
                        # The body (JSON text, as before), secret-bearing ones
                        # as the marker; none for a user who may not read them.
                        "data": (
                            json.dumps(queue_secrets.body_for_display(message))
                            if with_bodies
                            else None
                        ),
                    }
                )

            return result
        except Exception as e:
            # The cause goes to the server log only: a database error names
            # tables, columns and hosts the browser has no business seeing.
            logger.exception("Failed to fetch failed messages")
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=_("Failed to fetch failed messages"),
            ) from e


@router.get("/failed")
async def get_failed_messages(
    current_user=Depends(require_authenticated_user),
) -> List[Dict[str, Any]]:
    """
    Get all expired/failed messages from the queue: their bodies only for a
    holder of View Queue Message Bodies.
    Runs the database query in a thread pool to avoid blocking the event loop.
    """
    # Run the synchronous database operation in a thread pool.  to_thread,
    # not run_in_executor: it carries the request's context (its language)
    # into the thread, so the error text below is in the user's language.
    return await asyncio.to_thread(
        _get_failed_messages_sync, _may_read_bodies(current_user)
    )


@router.delete("/failed")
def delete_failed_messages(
    message_ids: List[str],
    db_session: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    """
    Delete selected failed messages from the queue.
    """
    session_local = sessionmaker(
        autocommit=False, autoflush=False, bind=db_session.get_bind()
    )
    with session_local() as session:
        # Check if user has permission to delete queue messages
        auth_user = (
            session.query(models.User)
            .filter(models.User.userid == current_user)
            .first()
        )
        if not auth_user:
            raise HTTPException(status_code=401, detail=_("User not found"))
        if auth_user._role_cache is None:
            auth_user.load_role_cache(session)
        if not auth_user.has_role(SecurityRoles.DELETE_QUEUE_MESSAGE):
            raise HTTPException(
                status_code=403,
                detail=_("Permission denied: DELETE_QUEUE_MESSAGE role required"),
            )
    try:
        if not message_ids:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=_("No message IDs provided"),
            )

        # Delete the specified messages
        deleted_count = (
            db_session.query(MessageQueue)
            .filter(
                MessageQueue.message_id.in_(message_ids),
                MessageQueue.expired_at.is_not(
                    None
                ),  # Only allow deleting expired messages
            )
            .delete(synchronize_session=False)
        )

        db_session.commit()

        return {
            "deleted_count": deleted_count,
            "message": _("Expired messages deleted: %d") % deleted_count,
        }
    except HTTPException:
        # A deliberate 4xx (bad request, host not found) is the answer, not
        # a failure to wrap into a 500.
        raise
    except Exception as e:
        db_session.rollback()
        logger.exception(
            "Failed to delete failed messages %s", sanitize_log(str(message_ids))
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=_("Failed to delete failed messages"),
        ) from e


def _get_message_details_sync(message_id: str) -> Dict[str, Any]:
    """
    Synchronous helper function to retrieve message details.
    This runs in a thread pool to avoid blocking the event loop.
    """
    session_local = sessionmaker(
        autocommit=False, autoflush=False, bind=db.get_engine()
    )

    with session_local() as session:
        try:
            message = (
                session.query(MessageQueue)
                .filter(
                    MessageQueue.message_id == message_id,
                    MessageQueue.expired_at.is_not(None),
                )
                .first()
            )

            if not message:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=_("Message not found or not expired"),
                )

            # Deserialize and format message data for display; a body that
            # still holds a secret is shown as the marker.
            try:
                message_data = server_queue_manager.deserialize_message_data(message)
                if getattr(message, "carries_secrets", False):
                    message_data = queue_secrets.body_for_display(message)
            except Exception:
                # Log the full error for debugging but don't expose details to external users
                logger.exception(
                    "Failed to deserialize message %s",
                    sanitize_log(str(message.message_id)),
                )
                message_data = {
                    "error": _("Failed to deserialize message data"),
                    "type": "deserialization_error",
                }

            return {
                "id": message.message_id,
                "type": message_data.get("type", "unknown"),
                "direction": (
                    message.direction.value
                    if hasattr(message.direction, "value")
                    else message.direction
                ),
                "status": (
                    message.status.value
                    if hasattr(message.status, "value")
                    else message.status
                ),
                "priority": message.priority,
                "host_id": message.host_id,
                "created_at": (
                    message.created_at.isoformat() if message.created_at else None
                ),
                "expired_at": (
                    message.expired_at.isoformat() if message.expired_at else None
                ),
                "started_at": (
                    message.started_at.isoformat() if message.started_at else None
                ),
                "completed_at": (
                    message.completed_at.isoformat() if message.completed_at else None
                ),
                "scheduled_at": (
                    message.scheduled_at.isoformat() if message.scheduled_at else None
                ),
                "data": message_data,  # Parsed message data
            }
        except HTTPException:
            raise
        except Exception as e:
            # Log the full error for debugging but don't expose details to external users
            logger.exception(
                "Failed to fetch message details for message %s",
                sanitize_log(message_id),
            )
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=_("Failed to fetch message details"),
            ) from e


@router.get("/failed/{message_id}")
async def get_message_details(
    message_id: str,
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    """
    Get detailed information about a specific message, body included: only
    for a holder of View Queue Message Bodies (any signed-in user could read
    every failed command's body before 2026-12-22).
    Runs the database query in a thread pool to avoid blocking the event loop.
    """
    if not _may_read_bodies(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=_("Permission denied: %s role required")
            % SecurityRoles.VIEW_QUEUE_MESSAGE_BODIES.value,
        )
    # Run the synchronous database operation in a thread pool (to_thread
    # carries the request's language into it; see get_failed_messages).
    return await asyncio.to_thread(_get_message_details_sync, message_id)
