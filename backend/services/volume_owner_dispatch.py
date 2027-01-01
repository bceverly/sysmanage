# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Put a Mac's volume owner password into the command that needs it.

Called by ``QueueOperations.enqueue_message`` for every outbound message to a
host, BEFORE the message is signed (so the signature covers what is added
here).  It acts only on the commands that can install macOS:

* ``apply_updates`` carrying a macOS update (``mac_app_store`` /
  ``macos-upgrade`` packages: the Software Changes page, automatic updates,
  advisories, upgrade profiles -- every path, since they all queue here);
* ``os_release_upgrade`` with the ``macos-startosinstall`` method (the OS
  Upgrades page);
* ``update_system`` (the fleet "update the system" action, maintenance
  windows, federation): it names no packages -- the agent picks them from its
  own scan, which on a Mac can hold a macOS point release
  (``mac_app_store``) -- so it carries the password whenever the host has
  one set, and the agent opens it only if a macOS update is in the batch;

and only for a host that has a credential set.  The password is read from
OpenBAO and encrypted to the host's own certificate key
(``security/volume_owner_crypto``): the server's queue row, the agent's queue
database on the Mac and any log hold ciphertext only.  A host with no usable
certificate key gets ``{"unavailable": <code>}`` instead -- never the
password in clear -- and its agent answers with that reason.  Every use is
audited, without the secret.
"""

import copy
import logging
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from backend.i18n import _
from backend.persistence import models
from backend.security import volume_owner_crypto as crypto
from backend.services import openbao_health
from backend.services import volume_owner_credentials as credentials
from backend.utils.verbosity_logger import sanitize_log

logger = logging.getLogger(__name__)

# The command parameter the agent reads (sysmanage-agent
# src/sysmanage_agent/operations/macos_volume_owner.py PARAMETER).
PARAMETER = "volume_owner"
MACOS_MANAGERS = frozenset({"mac_app_store", "macos-upgrade"})
MACOS_RELEASE_METHOD = "macos-startosinstall"
# Commands whose package list the agent builds itself (sysmanage-agent
# src/sysmanage_agent/operations/system_update.py), so whether a macOS update
# is in it is known only on the host.
AGENT_CHOSEN_UPDATES = frozenset({"update_system"})


def _command(message_data: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(message_data, dict):
        return None
    data = message_data.get("data")
    return data if isinstance(data, dict) else None


def needs_credential(message_data: Any) -> bool:
    """The message is a command that installs, or may install, macOS."""
    data = _command(message_data)
    if data is None:
        return False
    parameters = data.get("parameters")
    if not isinstance(parameters, dict):
        return False
    command_type = data.get("command_type")
    if command_type in AGENT_CHOSEN_UPDATES:
        return True
    if command_type == "os_release_upgrade":
        return parameters.get("method") == MACOS_RELEASE_METHOD
    if command_type == "apply_updates":
        packages = parameters.get("packages") or []
        return any(
            isinstance(pkg, dict) and pkg.get("package_manager") in MACOS_MANAGERS
            for pkg in packages
        )
    return False


def _open_session(host_id: Any):
    # pylint: disable-next=import-outside-toplevel
    from backend.websocket.queue_operations import _open_enqueue_session

    return _open_enqueue_session(host_id)


def _envelope(session, row) -> Dict[str, Any]:
    """The encrypted credential, or ``{"unavailable": code}``."""
    host = session.query(models.Host).filter(models.Host.id == row.host_id).first()
    try:
        crypto.host_public_key(host)
    except crypto.NoHostKey as refused:
        return {"unavailable": refused.code}
    try:
        username, password = credentials.read(row)
    except credentials.CredentialUnavailable as refused:
        return {"unavailable": refused.code}
    try:
        return crypto.encrypt_for_host(host, username, password)
    except crypto.NoHostKey as refused:
        return {"unavailable": refused.code}


def _audit(
    host_id: Any, fqdn: Optional[str], command_type: str, account: str, outcome: str
):
    """One audit entry per use, on the server-wide audit trail."""
    # pylint: disable=import-outside-toplevel
    from sqlalchemy.orm import sessionmaker

    from backend.persistence import db as db_module
    from backend.services.audit_service import (
        ActionType,
        AuditService,
        EntityType,
        Result,
    )

    sent = outcome == "sent"
    details = {
        "command_type": command_type,
        "outcome": outcome,
        "volume_owner_account": account,
    }
    if outcome == "vault_unavailable":
        # Why OpenBAO did not give it back (ROADMAP 28.5): sealed or
        # unreachable, else "error" (OpenBAO answered but refused).
        details["secret_store"] = openbao_health.outage(fresh=False) or "error"
    description = (
        _(
            "Sent the volume owner password of host %(host)s, encrypted to the host, in %(command)s"
        )
        if sent
        else _(
            "Did not send the volume owner password of host %(host)s in %(command)s (%(reason)s)"
        )
    ) % {"host": fqdn or host_id, "command": command_type, "reason": outcome}
    try:
        audit_local = sessionmaker(bind=db_module.get_engine())
        with audit_local() as audit_session:
            AuditService.log(
                db=audit_session,
                action_type=ActionType.EXECUTE,
                entity_type=EntityType.HOST,
                description=description,
                result=Result.SUCCESS if sent else Result.FAILURE,
                entity_id=str(host_id),
                entity_name=fqdn,
                details=details,
            )
    except Exception as error:  # pylint: disable=broad-exception-caught
        # The audit row holds the host, the account name and the outcome,
        # never the password, so its traceback cannot show one.
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure -- logs only the exception type name
        logger.exception(
            "Could not audit a volume owner password use: %s", type(error).__name__
        )


def _attach_with(session, host_id: Any, message_data: Dict[str, Any]):
    row = credentials.row_for(session, host_id)
    if row is None:
        return message_data, None
    envelope = _envelope(session, row)
    outcome = "sent" if "ciphertext" in envelope else envelope["unavailable"]
    updated = copy.deepcopy(message_data)
    updated["data"]["parameters"][PARAMETER] = envelope
    if outcome == "sent":
        row.last_sent_at = datetime.now(timezone.utc).replace(tzinfo=None)
    host = session.query(models.Host.fqdn).filter(models.Host.id == host_id).first()
    return updated, (host[0] if host else None, row.username, outcome)


def attach(db, host_id: Any, message_data: Any) -> Any:
    """``message_data`` with the credential added when it needs one (a copy;
    the caller's dict is left alone), else ``message_data`` itself."""
    if host_id is None or not needs_credential(message_data):
        return message_data
    own = db is None
    session = _open_session(host_id) if own else db
    try:
        updated, used = _attach_with(session, host_id, message_data)
        if own:
            session.commit()
    finally:
        if own:
            session.close()
    if used is not None:
        fqdn, account, outcome = used
        command_type = message_data["data"].get("command_type")
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure -- logs a host id, a command type and an outcome code, never the password
        logger.info(
            "Volume owner credential for host %s in %s: %s",
            sanitize_log(host_id),
            sanitize_log(command_type),
            sanitize_log(outcome),
        )
        _audit(host_id, fqdn, command_type, account, outcome)
    return updated
