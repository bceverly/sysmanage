# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Equip for backup: have a host's agent install restate (ROADMAP Phase 24).

The agent decides everything about the install (backup/equip.py: Ubuntu's PPA,
Fedora's COPR, Homebrew on macOS, and restate's checked release packages for
EL, openSUSE, Alpine and the BSDs, each with the NFS client where it is a
package); the server only asks, keeps the latest
attempt per host in ``backup_equip``, and -- when it succeeds -- asks the
agent for a fresh capability report, so the host reads "equipped" within
seconds instead of after its agent's next restart.
"""

import json
import logging
from datetime import timedelta
from typing import Any, Dict, Optional, Tuple

from sqlalchemy.orm import Session

from backend.persistence import models
from backend.services import agent_capability_service as capabilities
from backend.services import backup_jobs as jobs
from backend.services import backup_reach as reach
from backend.services import queue_clock

logger = logging.getLogger(__name__)

GROUP = "backup_equip"
COMMAND = "equip_backup"
RUNNING, OK, FAILED = "running", "ok", "failed"
# An install that has not answered in this long AFTER IT WAS SENT is shown as
# failed (the agent went away, or its answer was lost); a new attempt may
# start.  Time spent queued -- held for a maintenance window, or waiting for
# an offline agent -- does not count (services/queue_clock.py).
STALE_AFTER = timedelta(hours=1)
# Why "Equip for backup" is not offered, as codes the UI translates.
NOT_NEEDED = "equipped"
AGENT_OUTDATED = "agent_outdated"
NOT_APPLICABLE = "not_applicable"
IN_PROGRESS = "in_progress"
STORAGE_UNREACHABLE = reach.UNREACHABLE
# The equipped reasons Equip can fix (it installs restate and the NFS client).
FIXABLE = ("missing_tool", "tool_outdated", "missing_nfs_client")
# Windows: what Equip did about Microsoft Defender's real-time scanning of
# restate (a process exclusion), and how every other antivirus product the
# host reported stands -- manual (its vendor's console) or not_supported.
DEFENDER_EXCLUSION = ("added", "present", "blocked", "failed", "no_defender")
OTHER_EXCLUSION = ("manual", "not_supported")
MAX_PRODUCTS = 10
# The endpoint products whose exclusions an operator sets in the vendor's
# console (2026-12-02): the agent names the product's vendor and the restate
# executable to exclude, and the Backups page says where to add it.
CONSOLE_VENDORS = ("crowdstrike", "sentinelone", "sophos", "trellix", "symantec")
_MAX_EXCLUDE_PATH = 400


def _row(db: Session, host_id: Any) -> Optional[models.BackupEquip]:
    return (
        db.query(models.BackupEquip)
        .filter(models.BackupEquip.host_id == host_id)
        .first()
    )


def _running(db: Session, row: Optional[models.BackupEquip], now) -> bool:
    if row is None or row.status != RUNNING:
        return False
    started = queue_clock.clock_start(
        queue_clock.delivery(db, row.command_id), row.requested_at
    )
    return started is None or now - started < STALE_AFTER


def _held(db: Session, row: models.BackupEquip) -> bool:
    """Queued and deferred by the host's maintenance window."""
    found = queue_clock.delivery(db, row.command_id)
    return found is not None and found.held


def blocker(
    db: Session, host: models.Host, now=None, upgrade: bool = False
) -> Optional[str]:
    """Why Equip for backup cannot start on this host now, or None.
    ``upgrade`` ("Repair or upgrade restate", 2026-12-03): a host that can
    already run backups is not refused as equipped -- the agent installs the
    newest published restate over the one it has."""
    now = now or jobs.now()
    ready, reason = jobs.equipped(host)
    # A proxy target's storage host can already run restate and still lack
    # restate-proxy, or run an older one: Equip installs or upgrades it there
    # (production's nas, 2026-11-12, was refused as "already equipped").
    if ready and (upgrade or _serves_proxy(db, host)):
        ready, reason = False, "missing_tool"
    if ready or reason not in FIXABLE:
        return NOT_NEEDED if ready else reason
    report = capabilities.get_capability_report(host) or {}
    if GROUP in (report.get("not_applicable") or {}):
        return NOT_APPLICABLE
    if GROUP not in (report.get("capabilities") or []):
        return AGENT_OUTDATED
    if reach.blocked(db, host):
        return STORAGE_UNREACHABLE
    if _running(db, _row(db, host.id), now):
        return IN_PROGRESS
    return None


def state(db: Session, host_id: Any, now=None) -> Optional[Dict[str, Any]]:
    """The latest attempt for the Backups page; a stale "running" reads as
    failed with reason ``no_answer``."""
    row = _row(db, host_id)
    if row is None:
        return None
    now = now or jobs.now()
    status, reason = row.status, row.reason
    if status == RUNNING and not _running(db, row, now):
        status, reason = FAILED, "no_answer"
    return {
        "status": status,
        "reason": reason,
        "held": status == RUNNING and _held(db, row),
        "detail": row.detail,
        "installed": row.installed,
        "defender_exclusion": row.defender_exclusion,
        "antivirus_exclusions": _products(row.antivirus_exclusions),
        "requested_at": row.requested_at.isoformat() if row.requested_at else None,
        "finished_at": row.finished_at.isoformat() if row.finished_at else None,
    }


def _products(stored: Optional[str]) -> list:
    try:
        found = json.loads(stored) if stored else []
    except ValueError:
        return []
    return found if isinstance(found, list) else []


def _exclusions(outcome: Dict[str, Any]) -> Tuple[Optional[str], Optional[str]]:
    """``(defender_exclusion, antivirus_exclusions JSON)`` from the agent's
    answer, only the values it may send; ``(None, None)`` from an older agent
    or another system."""
    defender = outcome.get("defender_exclusion")
    defender = defender if defender in DEFENDER_EXCLUSION else None
    products = []
    for item in outcome.get("antivirus_exclusions") or []:
        if not isinstance(item, dict) or item.get("status") not in OTHER_EXCLUSION:
            continue
        name = str(item.get("product") or "").strip()[:100]
        if name:
            products.append(_product(name, item))
    products = products[:MAX_PRODUCTS]
    return defender, (json.dumps(products) if products else None)


def _product(name: str, item: Dict[str, Any]) -> Dict[str, Any]:
    """One other product, with its vendor and the executable to exclude in
    its console when the agent named them (a newer agent)."""
    product: Dict[str, Any] = {"product": name, "status": item["status"]}
    if item.get("vendor") in CONSOLE_VENDORS:
        product["vendor"] = item["vendor"]
    path = item.get("exclude")
    if (
        isinstance(path, str)
        and 0 < len(path) <= _MAX_EXCLUDE_PATH
        and (path.startswith("/") or path[1:3] == ":\\")
        and path.isprintable()
    ):
        product["exclude"] = path
    return product


def _serves_proxy(db: Session, host: models.Host) -> bool:
    """This host is the storage host of a target on restate-proxy (25.5) --
    any of them, with several targets (27.3), its proxy address set or not:
    the proxy it is to run is installed either way."""
    # pylint: disable=import-outside-toplevel
    from backend.services import backup_proxy  # noqa: PLC0415

    return any(backup_proxy.on_proxy(t) for t in jobs.stored_on(db, host))


def parameters(db: Session, host: models.Host, upgrade: bool = False) -> Dict[str, Any]:
    """What Equip is told: ``proxy`` for the storage host of a target on
    restate-proxy (25.5), which then installs restate-proxy beside restate;
    ``local`` on an air-gapped site (25.9), where the host installs from the
    site's own repositories and reaches no PPA, COPR or GitHub; ``upgrade``
    when restate is already there and the newest is wanted (where a package
    manager would leave an installed package alone, the agent asks it to
    upgrade).  Never a package name, URL or command -- the agent decides
    those."""
    # pylint: disable=import-outside-toplevel
    from backend.services.cloud_backup_jobs import airgapped  # noqa: PLC0415

    found: Dict[str, Any] = {"upgrade": True} if upgrade else {}
    if _serves_proxy(db, host):
        found["proxy"] = True
    if airgapped():
        found["local"] = True
    return found


def start(
    db: Session, host: models.Host, userid: str, upgrade: bool = False
) -> Tuple[Optional[str], Optional[str]]:
    """Ask the host's agent to install restate (``upgrade``: or the newest
    over the one it has): ``(command_id, None)``, or ``(None, blocker code)``
    when it cannot start.  The caller commits."""
    # pylint: disable=import-outside-toplevel
    from backend.services.config_mgmt_dispatch import queue_command  # noqa: PLC0415
    from backend.websocket.messages import CommandType  # noqa: PLC0415

    reach.start(db, host)  # when due; an unknown answer never blocks
    why = blocker(db, host, upgrade=upgrade)
    if why:
        return None, why
    command_id = queue_command(
        db, host.id, CommandType.EQUIP_BACKUP, parameters(db, host, upgrade)
    )
    row = _row(db, host.id) or models.BackupEquip(host_id=host.id)
    row.status, row.reason, row.detail, row.installed = RUNNING, None, None, None
    row.defender_exclusion, row.antivirus_exclusions = None, None
    row.command_id = command_id
    row.requested_by = userid
    row.requested_at = jobs.now()
    row.finished_at = None
    db.add(row)
    return command_id, None


def record_result(db: Session, host_id: Any, message_data: Dict[str, Any]) -> bool:
    """The agent's answer to an equip_backup command.  On success, ask it for
    a fresh capability report straight away.  False when it answers none of
    ours.  The caller commits."""
    command_id = message_data.get("command_id")
    row = (
        db.query(models.BackupEquip)
        .filter(models.BackupEquip.command_id == str(command_id))
        .first()
        if command_id
        else None
    )
    if row is None or str(row.host_id) != str(host_id):
        logger.warning(
            "equip_backup result from host %s for unknown command %s ignored",
            host_id,
            command_id,
        )
        return False
    outcome = message_data.get("result") or {}
    succeeded = bool(message_data.get("success")) and not message_data.get("error")
    row.finished_at = jobs.now()
    if succeeded:
        row.status, row.reason = OK, None
        row.installed = str(outcome.get("installed") or "")[:32] or None
        row.defender_exclusion, row.antivirus_exclusions = _exclusions(outcome)
        if row.defender_exclusion in ("blocked", "failed"):
            detail = outcome.get("defender_exclusion_detail") or ""
            row.detail = str(detail)[-800:] or None
        capabilities.request_refresh(db, row.host_id)
    else:
        row.status = FAILED
        row.reason = str(outcome.get("reason") or "install_failed")[:32]
        detail = outcome.get("detail") or message_data.get("error") or ""
        row.detail = str(detail)[-800:]
    return True
