# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Which hosts can take a release upgrade, starting one, and its result.

ROADMAP 28.16 (G24): the OS Upgrades page offered an upgrade only where an
update scan reported a row (Ubuntu, Fedora, openSUSE, macOS, Windows,
OpenBSD, FreeBSD), so Debian, the RHEL family, Amazon Linux, SLES, Alpine
and NetBSD were never offered one, and nothing showed why.  Now:

* **Eligibility** comes from the agent's capability report: its
  ``release_upgrade`` section names the method (the shared vocabulary in
  ``release_upgrade_methods``), whether it can run here and, when not, the
  reason code; the command gate (``os_release_upgrade`` missing from
  ``commands``) wins over it.  An agent too old to send the section gets the
  method the OS family implies (``os_family`` resolver), and is offered the
  upgrade only for the four methods such agents implement.
* **Starting** records a ``ReleaseUpgradeJob`` and queues
  ``os_release_upgrade`` with the job id, the method and the target --
  through the store-and-forward queue, so maintenance windows apply.
* **The result**: the agent's answer to the command closes the launch
  (failed, with its error, or running while the host reboots); the job
  succeeds once the host reports the new version, or when a FreeBSD agent
  reports the userland install it ran after the reboot (``last_result``).
"""

import logging
import re
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from backend.services import os_family, windows_insider
from backend.services import release_upgrade_methods as methods
from backend.services import volume_owner_credentials as volume_owner
from backend.services.agent_capability_service import get_capability_report

logger = logging.getLogger(__name__)

COMMAND = "os_release_upgrade"
GROUP = "os_upgrade"
# What os_release_upgrade did before agents reported a method (GAP-A9).
LEGACY_AGENT_METHODS = frozenset(
    {methods.UBUNTU, methods.TUMBLEWEED, methods.FEDORA, methods.FREEBSD}
)
REASON_AGENT_OUTDATED = "agent_outdated"
REASON_IMAGE_MODE = "image_mode"
REASON_NOT_ADVERTISED = "not_advertised"
REASON_NOT_PRIVILEGED = "not_privileged"
REASON_NEEDS_TARGET = "needs_target"
REASON_NOTHING_OFFERED = "nothing_offered"
_VERSION = re.compile(r"^[A-Za-z0-9._-]{1,50}\Z")
_TERMINAL = ("succeeded", "failed", "rolled_back")


class ReleaseUpgradeError(Exception):
    """A request the server refuses; ``code`` for the UI, ``message`` English."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _gate_reason(report: Dict[str, Any]) -> Optional[str]:
    """Why the agent does not route ``os_release_upgrade``, or None."""
    commands = report.get("commands") or []
    if not commands or COMMAND in commands:
        return None
    for key in ("not_applicable", "unavailable"):
        reason = (report.get(key) or {}).get(GROUP)
        if reason:
            return reason
    if (report.get("privilege") or {}).get("mode") == "none":
        return REASON_NOT_PRIVILEGED
    return REASON_NOT_ADVERTISED


def _from_resolver(identity: os_family.OsIdentity) -> Dict[str, Any]:
    """An agent that sent no section: the method the OS implies."""
    method = methods.expected_method(identity)
    if method is None:
        reason = (
            "rolling_release"
            if identity.family == os_family.ARCH
            else ("unsupported_os")
        )
    elif method not in LEGACY_AGENT_METHODS:
        reason = REASON_AGENT_OUTDATED
    else:
        reason = None
    return {
        "method": method,
        "supported": reason is None,
        "reason": reason,
        "tool": None,
        "current": identity.version,
        "targets": [],
        "needs_target": method in methods.NEEDS_TARGET,
        "source": "server",
    }


def eligibility(host: Any, detected: Iterable[str] = ()) -> Dict[str, Any]:
    """Can ``host`` take a release upgrade?  ``detected`` adds the target
    versions an update scan reported for it."""
    identity = os_family.os_family(host)
    report = get_capability_report(host) or {}
    section = report.get("release_upgrade")
    answer: Dict[str, Any]
    if isinstance(section, dict):
        answer = dict(section, source="agent")
        answer["targets"] = list(section.get("targets") or [])
    else:
        answer = _from_resolver(identity)
    gate = _gate_reason(report)
    if gate:
        answer.update(supported=False, reason=gate)
    if getattr(host, "is_image_mode", False):
        answer.update(supported=False, reason=REASON_IMAGE_MODE)
    for version in detected:
        if version and version not in answer["targets"]:
            answer["targets"].append(version)
    if not answer.get("current"):
        answer["current"] = identity.version
    # Never a downgrade or the running release, whatever an agent or scan
    # reported (2026-12-20).  Windows names a feature version (25H2) or a
    # build against a running build: not comparable, and Windows Update
    # offers only what is newer.
    if answer.get("method") != methods.WINDOWS:
        answer["targets"] = [
            t for t in answer["targets"] if is_newer(t, answer["current"])
        ]
    eligible = bool(answer.get("supported"))
    answer.update(
        host_id=str(host.id),
        fqdn=host.fqdn,
        platform=getattr(host, "platform", None),
        os_name=identity.name,
        eligible=eligible,
        nothing_offered=eligible
        and answer.get("method") in methods.OFFER_LISTED
        and not answer["targets"]
        and not answer.get("targets_unknown"),
        install_package=_install_package(answer, report),
        windows_insider=windows_insider.view(host),
    )
    return answer


def _install_package(answer: Dict[str, Any], report: Dict[str, Any]) -> Optional[str]:
    """The package that would give this host its missing release-upgrade
    tool, when the agent can install packages; else None."""
    if answer.get("supported") or answer.get("reason") != "missing_tool":
        return None
    commands = report.get("commands") or []
    if commands and "install_packages" not in commands:
        return None
    return methods.TOOL_PACKAGES.get(answer.get("method"))


REASON_NOT_NEWER = "not_newer"
_NUMBERS = re.compile(r"\d+")


def _version_key(version: Optional[str]) -> Optional[tuple]:
    """``(26, 4)`` from ``26.04 LTS`` or ``Fedora 43``; None without numbers."""
    found = _NUMBERS.findall(str(version or ""))
    return tuple(int(part) for part in found[:4]) if found else None


def is_newer(target: Optional[str], current: Optional[str]) -> bool:
    """Only an upgrade is ever offered or started (2026-12-20).  True when
    ``current`` cannot be read: nothing to compare against."""
    want, have = _version_key(target), _version_key(current)
    if have is None:
        return True
    return want is not None and want > have


def _windows_target(answer: Dict[str, Any], target: Optional[str]) -> Optional[str]:
    """Only a feature update the scan listed (2026-12-20)."""
    offered = answer.get("targets") or []
    if target is not None and target not in offered:
        raise ReleaseUpgradeError(
            REASON_NOTHING_OFFERED, "No newer release is offered to this host"
        )
    return target or (offered[0] if offered else None)


def check_target(answer: Dict[str, Any], to_version: Optional[str]) -> Optional[str]:
    """The target to send (None when the method finds its own), or raise."""
    target = (to_version or "").strip() or None
    if target and not _VERSION.match(target):
        raise ReleaseUpgradeError("invalid_target", "Invalid target version")
    if answer.get("nothing_offered"):
        raise ReleaseUpgradeError(
            REASON_NOTHING_OFFERED, "No newer release is offered to this host"
        )
    if answer.get("method") == methods.WINDOWS:
        return _windows_target(answer, target)
    if target is None and answer.get("needs_target"):
        targets = answer.get("targets") or []
        if not targets:
            raise ReleaseUpgradeError(
                REASON_NEEDS_TARGET, "Choose the release to upgrade to"
            )
        target = targets[0]
    if target is not None and not is_newer(target, answer.get("current")):
        raise ReleaseUpgradeError(
            REASON_NOT_NEWER, "Only a newer release can be upgraded to"
        )
    return target


def start(session, host, to_version: Optional[str], user_id=None, queue=None):
    """Record the job and queue the command; the job as a dict.  Raises
    ``ReleaseUpgradeError`` when the host cannot take the upgrade."""
    # pylint: disable=import-outside-toplevel
    from backend.persistence import models
    from backend.websocket.messages import create_command_message
    from backend.websocket.queue_enums import QueueDirection

    answer = eligibility(host, detected_targets(session, host.id))
    volume_owner.apply_to_eligibility(session, host, answer)
    if not answer["eligible"]:
        raise ReleaseUpgradeError(
            answer.get("reason") or REASON_NOT_ADVERTISED,
            "This host cannot take a release upgrade",
        )
    target = check_target(answer, to_version)
    job = models.ReleaseUpgradeJob(
        host_id=host.id,
        from_os_name=answer["os_name"][:100] if answer.get("os_name") else None,
        from_version=(answer.get("current") or "")[:50] or None,
        to_version=target,
        method=answer["method"],
        status="pending",
        created_by=user_id,
    )
    session.add(job)
    session.flush()
    message = create_command_message(
        command_type=COMMAND,
        parameters={
            "job_id": str(job.id),
            "method": job.method,
            "to_version": target,
            "from_version": job.from_version,
        },
    )
    if queue is None:
        from backend.websocket.queue_operations import QueueOperations

        queue = QueueOperations()
    queue.enqueue_message(
        message_type="command",
        message_data=message,
        # The envelope's id, so the agent's result finds this command
        # (message_handlers.command_type_from_queue).
        message_id=message.get("message_id"),
        direction=QueueDirection.OUTBOUND,
        host_id=str(host.id),
        db=session,
    )
    return job.to_dict()


def detected_targets(session, host_id) -> List[str]:
    """Target versions an update scan reported for this host."""
    # pylint: disable-next=import-outside-toplevel
    from backend.persistence import models

    rows = (
        session.query(models.PackageUpdate)
        .filter(
            models.PackageUpdate.host_id == host_id,
            models.PackageUpdate.package_manager.in_(list(methods.ROW_METHODS)),
        )
        .all()
    )
    found = (
        methods.target_from_row(row.package_manager, row.available_version)
        for row in rows
    )
    return list(dict.fromkeys(version for version in found if version))


def _inner(message_data: Dict[str, Any]) -> Dict[str, Any]:
    """The handler's own fields: the agent puts everything but success /
    error / exit_code under ``result``."""
    inner = message_data.get("result")
    return inner if isinstance(inner, dict) else {}


def _output_tail(message_data: Dict[str, Any]) -> Optional[str]:
    inner = _inner(message_data)
    for source in (inner.get("result"), inner):
        if isinstance(source, dict):
            text = source.get("stderr") or source.get("stdout") or ""
            if text:
                return str(text)[-2000:]
    return None


def _job_for(db, host_id, job_id):
    # pylint: disable-next=import-outside-toplevel
    from backend.persistence import models

    # 28.5: only this host's own jobs, whatever job id the result names.
    query = db.query(models.ReleaseUpgradeJob).filter(
        models.ReleaseUpgradeJob.host_id == host_id
    )
    if job_id:
        try:
            return query.filter(models.ReleaseUpgradeJob.id == job_id).first()
        except Exception:  # pylint: disable=broad-except  # not a uuid
            db.rollback()
            return None
    return (
        query.filter(models.ReleaseUpgradeJob.status == "pending")
        .order_by(models.ReleaseUpgradeJob.created_at.desc())
        .first()
    )


def record_result(db, host_id, message_data: Dict[str, Any]) -> bool:
    """The agent's answer to ``os_release_upgrade``: failed (with its error)
    or running (the host reboots into the new release).  The caller
    commits."""
    inner = _inner(message_data)
    job_id = message_data.get("job_id") or inner.get("job_id")
    job = _job_for(db, host_id, job_id)
    if job is None or job.status in _TERMINAL:
        return False
    now = _utcnow()
    if message_data.get("success"):
        job.status = "running"
        job.started_at = job.started_at or now
        job.error_message = None
    else:
        job.status = "failed"
        job.completed_at = now
        job.error_message = (
            str(message_data.get("error") or "")[:2000]
            or _output_tail(message_data)
            or "The agent reported a failure"
        )
    method = message_data.get("method") or inner.get("method")
    if method in methods.METHODS:
        job.method = method
    return True


def _reached(job, current: str) -> bool:
    """The host now runs the release the job upgraded it to."""
    if not current or current == (job.from_version or ""):
        return False
    target = job.to_version or ""
    # A Windows target is a feature version (25H2), the host reports a build.
    if not target or target == "latest" or job.method == methods.WINDOWS:
        return True
    return current.startswith(target) or target.startswith(current)


def reconcile(job, host, section: Optional[Dict[str, Any]] = None) -> bool:
    """Close a launched job from what the host reports now.  True when it
    changed (the caller commits)."""
    if job.status in _TERMINAL or job.status == "scheduled":
        return False
    last = (section or {}).get("last_result") or {}
    if last.get("job_id") == str(job.id):
        job.status = last.get("status")
        job.completed_at = _utcnow()
        job.error_message = last.get("detail") if job.status == "failed" else None
        return True
    if job.status == "running" and _reached(job, os_family.os_family(host).version):
        job.status = "succeeded"
        job.completed_at = _utcnow()
        return True
    return False


def latest_jobs(session, host_ids: Iterable[Any]) -> Dict[str, Any]:
    """The newest job per host."""
    # pylint: disable-next=import-outside-toplevel
    from backend.persistence import models

    ids = list(host_ids)
    if not ids:
        return {}
    newest: Dict[str, Any] = {}
    for job in (
        session.query(models.ReleaseUpgradeJob)
        .filter(models.ReleaseUpgradeJob.host_id.in_(ids))
        .order_by(models.ReleaseUpgradeJob.created_at.desc())
        .all()
    ):
        newest.setdefault(str(job.host_id), job)
    return newest


def host_rows(session, hosts: Iterable[Any]) -> List[Dict[str, Any]]:
    """Eligibility and the newest job for each host (reconciled first)."""
    hosts = list(hosts)
    jobs = latest_jobs(session, [host.id for host in hosts])
    changed = False
    rows = []
    for host in hosts:
        answer = eligibility(host, detected_targets(session, host.id))
        volume_owner.apply_to_eligibility(session, host, answer)
        job = jobs.get(str(host.id))
        if job is not None:
            changed = reconcile(job, host, answer) or changed
        answer["job"] = job.to_dict() if job is not None else None
        answer.pop("last_result", None)
        rows.append(answer)
    if changed:
        session.commit()
    return rows


def reports_method(host: Any) -> bool:
    """The host's agent sends a ``release_upgrade`` section (and so runs
    ``os_release_upgrade`` with the method it names)."""
    report = get_capability_report(host) or {}
    return isinstance(report.get("release_upgrade"), dict)
