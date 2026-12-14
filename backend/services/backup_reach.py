# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Can a host reach its backup storage? (ROADMAP Phase 24, 25.5, 28.10)

What a host must reach is its target's restate-proxy: its address and port
as the target names them.  The server asks each host's agent to check
(``check_backup_storage``: the address, the port and how the proxy's
certificate is trusted -- a site CA, a pinned key) and keeps the last answer
per host in ``backup_reach``.  The agent completes a TLS handshake as
restate's client will, so a host that reaches the port but would refuse the
certificate is told so too.  A host that cannot reach it is not offered
backups -- Equip, a policy, Back up now, the bulk actions and the scheduler
all pass it by -- with a message saying so, rather than failing every night
(production, 2026-10-30: the server's own cloud droplet and the home NAS).
NAT does not matter: the proxy knows hosts by their token, never their
address.  An agent too old to check a proxy answers for another port, and
that answer is not kept (unknown).

Never-checked, still-checking, or checked against another address or port
(the storage host moved, the proxy's address changed) is unknown, and
unknown never blocks.  A target with no restate-proxy address yet, or one
still on NFS (28.10), has nothing to check.  Checks are asked for when a
host has none for the current address, once a day after that, and on
"Check again".
"""

import logging
from datetime import timedelta
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from backend.i18n import _
from backend.persistence import models
from backend.services import agent_capability_service as capabilities
from backend.services import backup_jobs as jobs
from backend.services import backup_proxy as proxy

logger = logging.getLogger(__name__)

GROUP = "backup_reach"
COMMAND = "check_backup_storage"
UNREACHABLE = "storage_unreachable"
RECHECK_AFTER = timedelta(days=1)
# A failed check of a restate-proxy is asked again sooner: the proxy may just
# have been set up (its first host's Prepare starts it).
PROXY_RECHECK_FAILED = timedelta(minutes=15)
# A check unanswered this long (agent away) may be asked again.
ANSWER_WITHIN = timedelta(minutes=10)


def storage_address(db: Session, host: models.Host) -> Optional[Dict[str, Any]]:
    """``{"address", "port", "host_id", "fqdn", "proxy"}`` of what ``host``
    must reach: the restate-proxy of ITS target (27.3: each host has one),
    on that target's storage host (``proxy``: what the agent's TLS check
    needs).  None when there is no storage host, or the target's
    restate-proxy is not set up yet, or the target is still on NFS."""
    target = jobs.host_target(db, host)
    if not proxy.uses_proxy(target):
        return None
    storage = jobs.storage_host(db, target)
    if storage is None:
        return None
    port = target.proxy_port or proxy.DEFAULT_PORT
    check: Dict[str, Any] = {"port": port}
    if target.proxy_pin_sha256:
        check["pin_sha256"] = target.proxy_pin_sha256
    ca = proxy.trust_ca(target)
    if ca:
        check["ca"] = ca
    return {"host_id": storage.id, "fqdn": storage.fqdn,
            "address": target.proxy_host, "port": port, "proxy": check}  # fmt: skip


def _row(db: Session, host_id: Any) -> Optional[models.BackupReach]:
    return (
        db.query(models.BackupReach)
        .filter(models.BackupReach.host_id == host_id)
        .first()
    )


def can_check(host: models.Host) -> bool:
    """The host's agent has the check (its capability report says so)."""
    report = capabilities.get_capability_report(host) or {}
    return GROUP in (report.get("capabilities") or [])


def state(db: Session, host: models.Host) -> Optional[Dict[str, Any]]:
    """The last answer for the current storage address, or None (unknown)."""
    storage = storage_address(db, host)
    row = _row(db, host.id)
    if storage is None or row is None or not _same(row, storage):
        return None
    if row.reachable is None:
        return None
    if not row.reachable and not _proxy_set_up(db, host):
        # Its first host's Prepare is what starts a proxy: until the storage
        # host has taken a configure for the target, failing to reach it says
        # nothing -- and blocking on it kept the first policy from ever being
        # saved (isolated-network lab, 2026-11-23).
        return None
    return {
        "reachable": bool(row.reachable),
        "address": row.address,
        "port": row.port,
        "storage_fqdn": storage["fqdn"],
        "error": row.error,
        "checked_at": row.checked_at.isoformat() if row.checked_at else None,
    }


def _proxy_set_up(db: Session, host: models.Host) -> bool:
    """The storage host has taken a configure for the host's target (so its
    restate-proxy runs)."""
    target = jobs.host_target(db, host)
    if target is None:
        return False
    return (
        db.query(models.BackupPolicy.id)
        .filter(
            models.BackupPolicy.target_id == target.id,
            models.BackupPolicy.storage_acked_version > 0,
        )
        .first()
        is not None
    )


def _same(row: models.BackupReach, storage: Dict[str, Any]) -> bool:
    """The row is an answer for what hosts must reach now."""
    return row.address == storage["address"] and row.port == storage["port"]


def blocked(db: Session, host: models.Host) -> bool:
    """Known not to reach the storage (unknown never blocks)."""
    found = state(db, host)
    return found is not None and not found["reachable"]


def message(db: Session, host: models.Host) -> str:
    """Why backups are not offered to this host."""
    found = state(db, host) or {}
    return _(
        "This host cannot reach the backup storage's restate-proxy "
        "(%(address)s, port %(port)s): %(error)s. Backups need a network "
        "path to it, and a certificate this host trusts."
    ) % {
        "address": found.get("address") or "",
        "port": found.get("port") or "",
        "error": found.get("error") or "",
    }


def due(db: Session, host: models.Host, now=None) -> bool:
    """A check is wanted: none for the current address, the last one is a
    day old, or one asked for went unanswered."""
    storage = storage_address(db, host)
    if storage is None or str(storage["host_id"]) == str(host.id):
        return False  # the storage host does not check its own storage
    now = now or jobs.now()
    row = _row(db, host.id)
    if row is None or not _same(row, storage):
        return True
    if row.checked_at is None or row.requested_at > row.checked_at:
        return row.requested_at + ANSWER_WITHIN <= now
    if not row.reachable:
        return row.checked_at + PROXY_RECHECK_FAILED <= now
    return row.checked_at + RECHECK_AFTER <= now


def start(db: Session, host: models.Host, force: bool = False) -> Optional[str]:
    """Ask the host's agent to check; its command id, or None when it was
    not asked (no storage, no capability, or not due).  The caller commits."""
    # pylint: disable=import-outside-toplevel
    from backend.services.config_mgmt_dispatch import queue_command  # noqa: PLC0415
    from backend.websocket.messages import CommandType  # noqa: PLC0415

    storage = storage_address(db, host)
    if storage is None or not can_check(host) or not (force or due(db, host)):
        return None
    if str(storage["host_id"]) == str(host.id):
        return None
    parameters: Dict[str, Any] = {
        "address": storage["address"], "proxy": storage["proxy"],
    }  # fmt: skip
    command_id = queue_command(
        db, host.id, CommandType.CHECK_BACKUP_STORAGE, parameters
    )
    row = _row(db, host.id) or models.BackupReach(host_id=host.id)
    if not _same(row, storage):
        row.reachable, row.error, row.checked_at = None, None, None
    row.address, row.port = storage["address"], storage["port"]
    row.command_id, row.requested_at = command_id, jobs.now()
    db.add(row)
    db.flush()  # its answer finds it by command id
    return command_id


def _pending_row(
    db: Session, host_id: Any, command_id: Any
) -> Optional[models.BackupReach]:
    """The check this answer is for, when it is one of ours for this host."""
    row = (
        db.query(models.BackupReach)
        .filter(models.BackupReach.command_id == str(command_id))
        .first()
        if command_id
        else None
    )
    if row is None or str(row.host_id) != str(host_id):
        logger.warning(
            "check_backup_storage result from host %s for unknown command %s ignored",
            host_id,
            command_id,
        )
        return None
    return row


def _answer(
    host_id: Any, row: models.BackupReach, message_data: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    """The agent's answer to ``row``'s check, or None when it is none."""
    outcome = message_data.get("result") or {}
    if isinstance(outcome.get("result"), dict):
        outcome = outcome["result"]  # the agent wraps its handler's answer
    if not isinstance(outcome.get("reachable"), bool):
        logger.warning(
            "check_backup_storage from host %s gave no answer: %s",
            host_id,
            outcome.get("error") or message_data.get("error"),
        )
        return None
    if outcome.get("port") not in (None, row.port):
        # An agent too old to check a proxy answered for another port.
        logger.info(
            "check_backup_storage from host %s was for port %s, not %s: ignored",
            host_id,
            outcome.get("port"),
            row.port,
        )
        return None
    return outcome


def _apply_answer(row: models.BackupReach, outcome: Dict[str, Any]) -> None:
    row.reachable = outcome["reachable"]
    row.error = str(outcome.get("error") or "")[:255] or None
    tls = outcome.get("tls")
    if row.reachable and isinstance(tls, dict) and tls.get("ok") is not True:
        # The port answers, but this host would refuse the certificate.
        row.reachable = False
        row.error = f"TLS: {tls.get('error') or 'failed'}"[:255]
    row.checked_at = jobs.now()


def record_result(db: Session, host_id: Any, message_data: Dict[str, Any]) -> bool:
    """The agent's answer.  False when it answers none of ours, or is not an
    answer (an invalid address the agent refused).  The caller commits."""
    row = _pending_row(db, host_id, message_data.get("command_id"))
    if row is None:
        return False
    outcome = _answer(host_id, row, message_data)
    if outcome is None:
        return False
    _apply_answer(row, outcome)
    if not row.reachable:
        logger.info(
            "Host %s cannot reach its backup storage at %s:%s (%s)",
            host_id,
            row.address,
            row.port,
            row.error,
        )
    return True


def refuse_if_blocked(db: Session, host: models.Host) -> None:
    """HTTP 409 with the reason, for an action that needs the storage."""
    # pylint: disable=import-outside-toplevel
    from fastapi import HTTPException  # noqa: PLC0415

    if blocked(db, host):
        raise HTTPException(status_code=409, detail=message(db, host))
