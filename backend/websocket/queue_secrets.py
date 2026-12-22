# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Secret-bearing queue messages: flag them, scrub them once they settle.

A lab proof (2026-12-22) found delivered ``apply_deployment_plan`` rows in
``message_queue`` keeping the rendered automation script -- a secret
parameter's value in clear -- until the cleanup deleted them seven days
later (failed rows were never deleted).  Ubuntu Pro tokens, a new host
user's password, backup and cloud backup credentials and the other commands
built from OpenBAO secrets had the same shape.

The mechanism is generic:

* ``QueueOperations.enqueue_message`` sets ``MessageQueue.carries_secrets``
  when the caller says so (``carries_secrets=True``) or when
  ``carries_secrets()`` below recognizes the body: a command type that is
  built from secrets (``SECRET_COMMANDS``), or a key the log redaction
  treats as a secret (``password``, ``token``, ...) with a value, anywhere
  in the command.  The Pro+
  engines queue through ``proplus_dispatch.enqueue_apply_plan`` without a
  flag, which is why ``apply_deployment_plan`` is in the list.
* A message that reaches a final status (completed, failed, expired) has its
  body replaced with ``marker()`` -- the envelope id, the message type and
  the command type, which the result routing and the late-acknowledgment
  matching still read -- and the flag cleared.  The queue operations do it
  as they set the status; ``scrub_settled()`` (run with the expiry pass,
  per database) catches every other way a row settles.
* A message still waiting (pending, in progress, sent and not yet
  acknowledged) keeps its body: it may still have to be delivered or resent.
* The queue API shows a flagged body as the marker, to everyone.
"""

import json
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from backend.persistence.models import MessageQueue
from backend.utils import log_redaction
from backend.utils.verbosity_logger import get_logger
from backend.websocket.queue_enums import QueueStatus

logger = get_logger(__name__)

# Commands whose body is built from a secret even when no key says so: a
# deployment plan may carry a script rendered with secret parameters (the
# automation engine), the others carry tokens, passwords or keys.
SECRET_COMMANDS = frozenset(
    {
        "apply_deployment_plan",
        "ubuntu_pro_attach",
        "create_host_user",
        "create_child_host",
        "backup_configure",
        "backup_run",
        "backup_restore",
        "equip_backup",
        "cloud_backup_enable",
        "cloud_backup_run",
        "cloud_drive_run",
        "cloud_dav_run",
        "cloud_notes_export",
        "cloud_notes_run",
        "offsite_cloud_run",
        "deploy_files",
    }
)

_MAX_DEPTH = 8

FINAL_STATUSES = (QueueStatus.COMPLETED, QueueStatus.FAILED, QueueStatus.EXPIRED)
SCRUB_BATCH = 500
REDACTED_REASON = "carries_secrets"


def _secret_key(name: Any) -> bool:
    return isinstance(name, str) and log_redaction.is_secret_key(name)


def _has_secret_value(value: Any, depth: int = 0) -> bool:
    """A secret-named key with a non-empty string value, at any depth."""
    if depth > _MAX_DEPTH:
        return False
    if isinstance(value, dict):
        return any(
            (_secret_key(key) and isinstance(item, str) and item.strip())
            or _has_secret_value(item, depth + 1)
            for key, item in value.items()
        )
    if isinstance(value, list):
        return any(_has_secret_value(item, depth + 1) for item in value)
    return False


def _command(message_data: Any) -> Dict[str, Any]:
    data = message_data.get("data") if isinstance(message_data, dict) else None
    return data if isinstance(data, dict) else {}


def carries_secrets(message_data: Any) -> bool:
    """Whether a message body (a dict, before it is serialized) holds a
    secret: a command built from secrets, or a secret-named key."""
    if not isinstance(message_data, dict):
        return False
    if _command(message_data).get("command_type") in SECRET_COMMANDS:
        return True
    return _has_secret_value(message_data)


def _parsed(body: Any) -> Dict[str, Any]:
    if isinstance(body, dict):
        return body
    try:
        parsed = json.loads(body) if body else {}
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def marker(body: Any) -> Dict[str, Any]:
    """What is kept of a secret-bearing body: the envelope's id (the agent
    echoes it as ``command_id``), its message type and the command type (the
    result routing reads it), never the parameters."""
    parsed = _parsed(body)
    kept: Dict[str, Any] = {
        "message_id": parsed.get("message_id"),
        "message_type": parsed.get("message_type"),
        "redacted": True,
        "redacted_reason": REDACTED_REASON,
    }
    command_type = _command(parsed).get("command_type")
    if command_type is not None:
        kept["data"] = {"command_type": command_type}
    return kept


def scrub(row: Optional[MessageQueue]) -> bool:
    """Replace a flagged row's body with the marker and clear the flag (the
    caller commits).  True when it scrubbed."""
    if row is None or not getattr(row, "carries_secrets", False):
        return False
    row.message_data = json.dumps(marker(row.message_data))
    row.carries_secrets = False
    return True


def scrub_settled(db: Session, limit: int = SCRUB_BATCH) -> int:
    """Scrub up to ``limit`` flagged rows that reached a final status by any
    path (the expiry pass, a canceled held command, a row from before this
    existed).  The caller commits."""
    rows = (
        db.query(MessageQueue)
        .filter(
            MessageQueue.carries_secrets.is_(True),
            MessageQueue.status.in_(FINAL_STATUSES),
        )
        .limit(limit)
        .all()
    )
    scrubbed = sum(1 for row in rows if scrub(row))
    if scrubbed:
        logger.info(
            "Removed the secret-bearing bodies of %d settled messages", scrubbed
        )
    return scrubbed


def body_for_display(row: MessageQueue) -> Dict[str, Any]:
    """A row's body as the queue API shows it: the marker while it still
    holds a secret, else the parsed body."""
    if getattr(row, "carries_secrets", False):
        return marker(row.message_data)
    return _parsed(row.message_data)
