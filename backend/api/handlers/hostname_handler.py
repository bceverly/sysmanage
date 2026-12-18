# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Handler for hostname change messages from agents.
"""

from typing import Any, Dict

from sqlalchemy.orm import Session

from backend.i18n import _
from backend.persistence import models
from backend.utils.verbosity_logger import get_logger
from backend.websocket import inbound_identity

logger = get_logger(__name__)


def _refused_name(db: Session, host, new_hostname) -> bool:
    """28.5: a host may take only a plain name no other host has.  Its name
    is how sessions find their host row and travels on into other hosts'
    commands; a compromised agent "renaming" itself to another host's name,
    or to a string with shell or markup in it, is refused and logged."""
    if inbound_identity.clean_hostname(new_hostname) is None:
        inbound_identity.refuse(
            "new host name is not a plain name",
            "hostname_changed",
            host.id,
            str(new_hostname)[:80],
        )
        return True
    other = (
        db.query(models.Host.id)
        .filter(models.Host.fqdn == new_hostname, models.Host.id != host.id)
        .first()
    )
    if other is None:
        return False
    inbound_identity.refuse(
        "new host name is another host's", "hostname_changed", host.id, other[0]
    )
    return True


async def handle_hostname_changed(  # NOSONAR
    db: Session, connection: Any, message_data: Dict[str, Any]
) -> None:
    """
    Handle hostname changed notification from agent.

    This is called when an agent successfully changes its hostname and
    reports the new hostname back to the server.

    Args:
        db: Database session
        connection: WebSocket connection (contains host_id)
        message_data: Message data containing new_hostname and success status
    """
    try:
        host_id = getattr(connection, "host_id", None)
        if not host_id:
            logger.warning(_("Hostname changed message received without host_id"))
            return

        # Extract data from the message
        data = message_data.get("data", message_data)
        new_hostname = data.get("new_hostname")
        success = data.get("success", False)
        error_message = data.get("error")

        if not success:
            logger.warning(
                _("Hostname change failed for host %(host_id)s: %(error)s"),
                {"host_id": host_id, "error": error_message or "Unknown error"},
            )
            return

        if not new_hostname:
            logger.warning(
                _("Hostname changed message for host %s missing new_hostname"),
                host_id,
            )
            return

        # Update the host's fqdn in the database
        host = db.query(models.Host).filter(models.Host.id == host_id).first()
        if not host:
            logger.warning(_("Host %s not found for hostname update"), host_id)
            return
        if _refused_name(db, host, new_hostname):
            return

        old_hostname = host.fqdn
        host.fqdn = new_hostname
        db.commit()

        logger.info(
            _(
                "Updated hostname for host %(host_id)s from %(old_hostname)s to %(new_hostname)s"
            ),
            {
                "host_id": host_id,
                "old_hostname": old_hostname,
                "new_hostname": new_hostname,
            },
        )

    except Exception as e:
        logger.exception(
            _("Error handling hostname changed message: %s"), str(e), exc_info=True
        )
        db.rollback()
