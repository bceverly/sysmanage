# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Child host control handlers.

Public handlers dispatch to the Pro+ ``child_host_handlers_engine`` when
loaded.  Without the engine, child-host management is not available --
the handlers return a ``feature_not_licensed`` error.  Child hosts are
a Pro+ feature.
"""

import logging
from typing import Any, Dict

from sqlalchemy.orm import Session

from backend.i18n import _
from backend.licensing.module_loader import module_loader
from backend.websocket import command_records, inbound_identity, message_bounds

logger = logging.getLogger(__name__)


_ENGINE_CODE = "child_host_handlers_engine"
_ENGINE_RAISED_MSG = "Pro+ engine handler raised: %s"


def _engine_handler(name: str):
    """Return the engine's handler with this name, or None if engine not loaded."""
    engine = module_loader.get_module(_ENGINE_CODE)
    if engine is None:
        return None
    return getattr(engine, name, None)


def bounded(connection: Any, message_data: Any) -> Any:
    """A child-host message cut to its size bounds (28.5), whatever path it
    came by: its own message type, a command_result shape, plan output."""
    return message_bounds.bound(
        message_bounds.CHILD_HOST,
        message_data,
        getattr(connection, "host_id", None),
    )


def unrequested_delete(db: Session, connection: Any, message_data: Any) -> bool:
    """Whether a delete_child_host result answers no delete sent to this host
    (28.5).  The server sends child-host deletes as engine plans; a bare
    delete result must answer a command on record for its own host, or a
    parent could have the server delete child rows (and their hosts) at
    will.  Refused and logged; an unreadable record refuses too."""
    host_id = getattr(connection, "host_id", None)
    command_id = (
        message_data.get("command_id") if isinstance(message_data, dict) else None
    )
    try:
        owner = inbound_identity.command_owner(db, command_id)
    except command_records.LookupFailed:
        owner = None
    if (
        owner is not None
        and host_id is not None
        and inbound_identity.same_host(owner, host_id)
    ):
        return False
    inbound_identity.refuse(
        "child host delete result answers no delete sent to this host",
        "delete_child_host",
        host_id,
        command_id,
    )
    return True


def _proplus_required_response() -> Dict[str, Any]:
    """Standard error returned when child-host messages arrive without Pro+ loaded."""
    return {
        "message_type": "error",
        "error_type": "feature_not_licensed",
        "message": _("Child host management requires a Professional+ license."),
        "data": {},
    }


async def handle_child_host_start_result(
    db: Session, connection: Any, message_data: Dict[str, Any]
) -> Dict[str, Any]:
    """Dispatch to Pro+ engine when loaded; otherwise return Pro+ required."""
    engine_fn = _engine_handler("handle_child_host_start_result")
    if engine_fn is not None:
        try:
            return await engine_fn(db, connection, bounded(connection, message_data))
        except Exception as exc:  # pylint: disable=broad-exception-caught
            logger.exception(_ENGINE_RAISED_MSG, exc)
    return _proplus_required_response()


async def handle_child_host_stop_result(
    db: Session, connection: Any, message_data: Dict[str, Any]
) -> Dict[str, Any]:
    """Dispatch to Pro+ engine when loaded; otherwise return Pro+ required."""
    engine_fn = _engine_handler("handle_child_host_stop_result")
    if engine_fn is not None:
        try:
            return await engine_fn(db, connection, bounded(connection, message_data))
        except Exception as exc:  # pylint: disable=broad-exception-caught
            logger.exception(_ENGINE_RAISED_MSG, exc)
    return _proplus_required_response()


async def handle_child_host_restart_result(
    db: Session, connection: Any, message_data: Dict[str, Any]
) -> Dict[str, Any]:
    """Dispatch to Pro+ engine when loaded; otherwise return Pro+ required."""
    engine_fn = _engine_handler("handle_child_host_restart_result")
    if engine_fn is not None:
        try:
            return await engine_fn(db, connection, bounded(connection, message_data))
        except Exception as exc:  # pylint: disable=broad-exception-caught
            logger.exception(_ENGINE_RAISED_MSG, exc)
    return _proplus_required_response()


async def handle_child_host_delete_result(
    db: Session, connection: Any, message_data: Dict[str, Any]
) -> Dict[str, Any]:
    """Dispatch to Pro+ engine when loaded; otherwise return Pro+ required.

    Only a result for a delete sent to this very host reaches the engine."""
    engine_fn = _engine_handler("handle_child_host_delete_result")
    if engine_fn is not None:
        if unrequested_delete(db, connection, message_data):
            return {
                "message_type": "error",
                "error_type": "command_not_found",
                "data": {},
            }
        try:
            return await engine_fn(db, connection, bounded(connection, message_data))
        except Exception as exc:  # pylint: disable=broad-exception-caught
            logger.exception(_ENGINE_RAISED_MSG, exc)
    return _proplus_required_response()
