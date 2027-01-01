# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Routing for command results received from agents.

``handle_command_result`` in ``message_handlers`` is the entry point; this
module holds the pieces it routes through: first on the command type the
result answers, then on the shape of the result payload.
"""

import json
import logging
from datetime import datetime, timezone
from typing import Optional

from backend.persistence import models

# The routing log lines have always come from message_handlers' logger; keep
# that name so log configuration and filters keep matching them.
logger = logging.getLogger("backend.api.message_handlers")


def command_type_of(message_data: dict) -> Optional[str]:
    """The command a result belongs to, from either place agents put it."""
    return message_data.get("command_type") or (message_data.get("data") or {}).get(
        "command_type"
    )


def command_type_from_queue(db, message_data: dict) -> Optional[str]:
    """Recover the command type by correlating on ``command_id``.

    Agents do NOT echo ``command_type`` on a result -- verified against a live
    agent 2026-08-28, where every inbound result carried ``command_type: None``
    and config-profile results were therefore dropped on the floor: marked
    completed, no run row, no drift finding.

    They DO echo ``command_id``, which is the ENVELOPE's message_id. So the
    command type is recoverable from the command we sent, without needing every
    deployed agent to be upgraded first.

    THE INVARIANT THIS DEPENDS ON: a dispatcher must pass its envelope's
    message_id to ``enqueue_message`` as ``message_id=``. That is not automatic
    -- enqueue_message mints a fresh uuid when the caller omits it, and a queue
    row carrying that second uuid is unreachable from the id the agent sends
    back. The config-management dispatchers omitted it and every result they
    produced was silently unmatchable. Each of the three now has a test pinning
    the two ids together; a new dispatcher needs the same.

    Returns None rather than raising: a result whose command we can no longer
    find is not worth failing the queue processor over.
    """
    command_id = message_data.get("command_id")
    if not command_id:
        return None
    try:
        row = (
            db.query(models.MessageQueue)
            .filter(models.MessageQueue.message_id == str(command_id))
            .first()
        )
        if row is None or not row.message_data:
            return None
        payload = json.loads(row.message_data)
        return (payload.get("data") or {}).get("command_type")
    except Exception:  # pylint: disable=broad-except
        logger.debug("Could not correlate command_id %s to a command", command_id)
        return None


_BACKUP_COMMANDS = ("backup_configure", "backup_run", "backup_restore")


def is_command(db, message_data: dict, command_types) -> bool:
    """True when the result answers one of ``command_types``.

    The payload is checked first; the queue is only consulted when the payload
    does not say, exactly as every routing check always has.
    """
    return (
        command_type_of(message_data) in command_types
        or command_type_from_queue(db, message_data) in command_types
    )


def _is_backup_command(db, message_data: dict) -> bool:
    return is_command(db, message_data, _BACKUP_COMMANDS)


def summarize_result(message_data: dict) -> dict:
    """The result for logging, with its bulky lists reduced to a count."""
    bulky = ["packages", "package_managers", "child_hosts", "capabilities"]
    return {
        k: (
            v
            if k not in bulky
            else f"<{len(v) if isinstance(v, list) else 'dict'} items>"
        )
        for k, v in message_data.items()
    }


def route_to_proplus(command_id, message_data: dict, db, host_id=None) -> bool:
    """Phase 5: hand a Pro+ scheduler-dispatched result back to its engine.

    The dispatcher in proplus_dispatch.py registers a correlation by the
    queue's message_id; the agent echoes that ID back as command_id.  True
    when an engine took the result (or it was refused because ``host_id``,
    the reporting host, is not the one the dispatch went to) and normal
    routing must not run.
    """
    try:
        from backend.services.proplus_dispatch import route_proplus_command_result

        if route_proplus_command_result(command_id, message_data, db, host_id):
            return True
    except Exception as exc:
        logger.warning("Pro+ command_result routing failed: %s", exc)
    return False


def _record(db, connection, message_data, recorder, failure_message) -> None:
    """Run one result recorder; commit when it recorded, roll back on error."""
    try:
        if recorder(db, connection, message_data):
            db.commit()
    except Exception:  # pylint: disable=broad-except
        db.rollback()
        logger.exception(failure_message, getattr(connection, "hostname", "unknown"))


# Each loader imports its service (lazily, to avoid circular imports) and
# returns a recorder taking (db, connection, message_data); a true return
# means something was recorded and the session should be committed.


def _clock_resync_recorder():
    from backend.services import clock_resync  # noqa: PLC0415

    def record(db, _connection, message_data):
        clock_resync.record_result(db, message_data)
        return False

    return record


def _host_recorder(record_result):
    """A recorder for a service whose record_result takes the host id."""

    def record(db, connection, message_data):
        return record_result(db, getattr(connection, "host_id", None), message_data)

    return record


def _message_recorder(record_result):
    """A recorder for a service whose record_result takes only the message."""

    def record(db, _connection, message_data):
        return record_result(db, message_data)

    return record


def _release_upgrade_recorder():
    from backend.services import release_upgrade_service  # noqa: PLC0415

    return _host_recorder(release_upgrade_service.record_result)


def _reboot_deferral_recorder():
    from backend.services import reboot_deferrals  # noqa: PLC0415

    return _host_recorder(reboot_deferrals.record_result)


def _package_manager_repair_recorder():
    from backend.services import package_manager_repair  # noqa: PLC0415

    return _host_recorder(package_manager_repair.record_result)


def _ubuntu_pro_attach_recorder():
    from backend.services import ubuntu_pro_auto_attach  # noqa: PLC0415

    return _host_recorder(ubuntu_pro_auto_attach.record_result)


def _backup_equip_recorder():
    from backend.services import backup_equip  # noqa: PLC0415

    return _host_recorder(backup_equip.record_result)


def _backup_reach_recorder():
    from backend.services import backup_reach  # noqa: PLC0415

    return _host_recorder(backup_reach.record_result)


def _capability_recorder():
    from backend.services import agent_capability_service  # noqa: PLC0415

    return _host_recorder(agent_capability_service.record_refresh)


def _backup_results_recorder():
    from backend.services import backup_results  # noqa: PLC0415

    return _message_recorder(backup_results.record_command_result)


def _av_swap_recorder():
    from backend.services import av_auto_deploy  # noqa: PLC0415

    return _message_recorder(av_auto_deploy.record_swap_result)


def _av_auto_deploy_recorder():
    from backend.services import av_auto_deploy  # noqa: PLC0415

    return _message_recorder(av_auto_deploy.record_result)


def _ntp_policy_recorder():
    from backend.services import ntp_policy  # noqa: PLC0415

    return _message_recorder(ntp_policy.record_result)


def _smartmontools_recorder():
    from backend.services import smartmontools_install  # noqa: PLC0415

    return _message_recorder(smartmontools_install.record_result)


# Handler loaders: each returns the async handler that owns the result.


def _config_profile_handler():
    from backend.api.handlers import handle_config_profile_result

    return handle_config_profile_result


def _query_pack_handler():
    from backend.api.handlers import handle_query_pack_result

    return handle_query_pack_result


def _malware_scan_handler():
    from backend.api.handlers import handle_malware_scan_result

    return handle_malware_scan_result


def _quarantine_handler():
    from backend.api.handlers import handle_quarantine_result

    return handle_quarantine_result


_HANDLER = "handler"
_RECORDER = "recorder"

# Results routed on the command they answer, checked in this order.  The
# first match owns the result: a handler's return value is the response, a
# recorder's result gets no response.  (command types, kind, loader, message)
# where message is the routing log line for a handler, or the failure log
# line for a recorder.
_COMMAND_ROUTES = (
    # Phase 20.1 config profiles.  Routed on command_type rather than on a
    # field in the payload: a successful run and a refused one look nothing
    # alike (the latter is just {"success": false, "reason": ...}), so shape
    # sniffing would silently drop every failure.
    (
        ("apply_config_profile",),
        _HANDLER,
        _config_profile_handler,
        "Detected config profile result, routing to handler",
    ),
    # Phase 21.1 S4 query packs. Routed on command_type for the same reason
    # config profiles are: a successful run and a refused one look nothing
    # alike, so sniffing the payload shape would silently drop every failure.
    (
        ("run_query_pack",),
        _HANDLER,
        _query_pack_handler,
        "Detected query pack result, routing to handler",
    ),
    # Phase 23.3 S5 clock resync: close the resync row it answers.
    (
        ("resync_clock",),
        _RECORDER,
        _clock_resync_recorder,
        "Clock resync result could not be recorded for %s",
    ),
    # 28.16 G24: the agent's answer to a release upgrade closes its job.
    (
        ("os_release_upgrade",),
        _RECORDER,
        _release_upgrade_recorder,
        "Release upgrade result could not be recorded for %s",
    ),
    # A reboot the agent holds for a running backup job (2026-12-20): the
    # audit log says it waits, and on what.
    (
        ("reboot_system",),
        _RECORDER,
        _reboot_deferral_recorder,
        "Reboot deferral could not be recorded for %s",
    ),
    # Repair package manager (2026-11-13): the health after the repair.
    (
        ("repair_package_manager",),
        _RECORDER,
        _package_manager_repair_recorder,
        "Package manager repair result could not be recorded for %s",
    ),
    # Ubuntu Pro attach, automatic or manual (2026-12-28): a failure is kept
    # on the host, shown in the host list and retried once a day.
    (
        ("ubuntu_pro_attach",),
        _RECORDER,
        _ubuntu_pro_attach_recorder,
        "Ubuntu Pro attach result could not be recorded for %s",
    ),
    # Equip for backup: the agent's answer to installing restate.
    (
        ("equip_backup",),
        _RECORDER,
        _backup_equip_recorder,
        "Equip for backup result could not be recorded for %s",
    ),
    # Can the host reach its backup storage?  (services/backup_reach.py)
    (
        ("check_backup_storage",),
        _RECORDER,
        _backup_reach_recorder,
        "Backup storage reach result could not be recorded for %s",
    ),
    # A fresh capability report the server asked for (after restate was
    # installed, or Check again on the Backups page).
    (
        ("get_capabilities",),
        _RECORDER,
        _capability_recorder,
        "Capability report could not be refreshed for %s",
    ),
    # Phase 24 backups: the agent's answer to a queued backup command (for
    # backup_configure, the acknowledgment itself).
    (
        _BACKUP_COMMANDS,
        _RECORDER,
        _backup_results_recorder,
        "Backup command result could not be recorded for %s",
    ),
    # Phase 21.3 malware scans, routed on command_type like query packs: a
    # refused scan and a completed one look nothing alike.
    (("run_malware_scan",), _HANDLER, _malware_scan_handler, None),
    (("quarantine_file", "restore_file"), _HANDLER, _quarantine_handler, None),
    # The antivirus memory floor: the swap SysManage asked for is made, so the
    # deploy it held back goes out now (av_swap).
    (
        ("ensure_swap",),
        _RECORDER,
        _av_swap_recorder,
        "Antivirus swap result could not be recorded for %s",
    ),
)


async def route_by_command_type(db, connection, message_data: dict):
    """Route a result on the command it answers.

    Returns ``(True, response)`` when a route owned the result, otherwise
    ``(False, None)`` so shape-based routing runs.
    """
    for command_types, kind, loader, message in _COMMAND_ROUTES:
        if not is_command(db, message_data, command_types):
            continue
        if kind == _HANDLER:
            if message:
                logger.info(message)
            handler = loader()
            return True, await handler(db, connection, message_data)
        _record(db, connection, message_data, loader(), message)
        return True, None
    return False, None


# Recorders for an apply_deployment_plan result, run in this order.
_DEPLOYMENT_PLAN_RECORDERS = (
    (
        _av_auto_deploy_recorder,
        "Antivirus auto-deploy result could not be recorded for %s",
    ),
    # Phase 23.3 S5b: the same for a fleet NTP policy plan.
    (_ntp_policy_recorder, "NTP policy result could not be recorded for %s"),
    # Phase 23.1 S6: and for a smartmontools install.
    (
        _smartmontools_recorder,
        "smartmontools install result could not be recorded for %s",
    ),
)


def record_deployment_plan_result(db, connection, message_data: dict) -> None:
    """Phase 21.3 antivirus auto-deploy: an automatic deploy is done only when
    the agent says its plan succeeded.  Recorded, then normal handling
    continues (a Deploy-button plan matches no record and is untouched)."""
    if not is_command(db, message_data, ("apply_deployment_plan",)):
        return
    for loader, failure_message in _DEPLOYMENT_PLAN_RECORDERS:
        _record(db, connection, message_data, loader(), failure_message)


_CHILD_HOST_CONTROL_COMMANDS = [
    "start_child_host",
    "stop_child_host",
    "restart_child_host",
    "delete_child_host",
]


def _child_host_control_handler(command_type):
    from backend.api.handlers.child_host_handlers import (
        handle_child_host_delete_result,
        handle_child_host_restart_result,
        handle_child_host_start_result,
        handle_child_host_stop_result,
    )

    handler_map = {
        "start_child_host": handle_child_host_start_result,
        "stop_child_host": handle_child_host_stop_result,
        "restart_child_host": handle_child_host_restart_result,
        "delete_child_host": handle_child_host_delete_result,
    }
    return handler_map[command_type]


def _lxd_initialize_handler():
    from backend.api.handlers import handle_lxd_initialize_result

    return handle_lxd_initialize_result


def _vmm_initialize_handler():
    from backend.api.handlers import handle_vmm_initialize_result

    return handle_vmm_initialize_result


def _kvm_initialize_handler():
    from backend.api.handlers import handle_kvm_initialize_result

    return handle_kvm_initialize_result


def _gpg_key_handler():
    from backend.api.handlers.gpg_key_handlers import handle_gpg_key_command_result

    return handle_gpg_key_command_result


# Results routed on a command_type the agent put in the payload, after the
# payload-shape checks for virtualization and child hosts.
_INITIALIZE_ROUTES = {
    "initialize_lxd": ("Detected LXD initialize result, routing to handler",
                       _lxd_initialize_handler),
    "initialize_vmm": ("Detected VMM initialize result, routing to handler",
                       _vmm_initialize_handler),
    "initialize_kvm": ("Detected KVM initialize result, routing to handler",
                       _kvm_initialize_handler),
}  # fmt: skip


def _virtualization_route(result_data, command_type):
    """The handler loader for a virtualization or child-host result, or None."""
    if "supported_types" in result_data or "capabilities" in result_data:
        logger.info("Detected virtualization support result, routing to handler")
        from backend.api.handlers import handle_virtualization_support_update

        return handle_virtualization_support_update

    # Check if this is a child hosts list result
    if "child_hosts" in result_data:
        logger.info("Detected child hosts list result, routing to handler")
        from backend.api.handlers import handle_child_hosts_list_update

        return handle_child_hosts_list_update

    # Check if this is a child host control result (start/stop/restart/delete)
    # This must be checked BEFORE the creation result check since control results
    # also have child_name and child_type in them
    if command_type in _CHILD_HOST_CONTROL_COMMANDS:
        logger.info(
            "Detected child host control result (%s), routing to handler", command_type
        )
        return _child_host_control_handler(command_type)

    # Check if this is a child host creation result
    # This must be checked AFTER control commands since they also have child_name/child_type
    # (control command results were already handled above)
    if "child_name" in result_data and result_data.get("child_type"):
        logger.info("Detected child host creation result, routing to handler")
        from backend.api.handlers import handle_child_host_created

        return handle_child_host_created

    return _typed_route(result_data, command_type)


def _typed_route(result_data, command_type):
    """The handler for a WSL, hypervisor-initialize or GPG key result, or None."""
    # Check if this is a WSL enable result (not a generic reboot status)
    if (
        "reboot_required" in result_data
        and result_data.get("success") is not None
        and command_type == "enable_wsl"
    ):
        logger.info("Detected WSL enable result, routing to handler")
        from backend.api.handlers import handle_wsl_enable_result

        return handle_wsl_enable_result

    if command_type in _INITIALIZE_ROUTES:
        message, loader = _INITIALIZE_ROUTES[command_type]
        logger.info(message)
        return loader()

    # GPG Key Management (Slice 3b): flip gpg_key_assignment.status from the
    # agent's install/remove command result.  OSS status update only.
    if command_type in ("install_gpg_key", "remove_gpg_key"):
        logger.info(
            "Detected GPG key command result (%s), routing to handler", command_type
        )
        return _gpg_key_handler()

    return None


def _is_collection_shape(payload) -> bool:
    """Package COLLECTION results carry ``packages`` as a dict keyed by
    package_manager (apt / dnf / fwupd / ...).  ``apply_updates``
    command_results also have a top-level ``packages`` key but it's a
    LIST of package names ("started in background" acknowledgment).
    Without this dict-shape check we mis-route the apply_updates
    result into ``handle_package_collection``, which then crashes on
    ``packages.keys()`` with ``'list' object has no attribute 'keys'``."""
    if not isinstance(payload, dict):
        return False
    pkgs = payload.get("packages")
    pkg_mgrs = payload.get("package_managers")
    if isinstance(pkgs, dict) or isinstance(pkg_mgrs, dict):
        return True
    # ``package_managers`` as a list is the legacy "platform supports
    # these managers" shape used by collection -- accept that too.
    if isinstance(pkg_mgrs, list) and pkg_mgrs:
        return True
    return False


def _route_package_collection(db, connection, message_data, result_data):
    """Hand a package collection result to the package handler.

    Returns ``(True, response)`` when it was one, otherwise ``(False, None)``.
    """
    logger.debug("PACKAGE_DEBUG: message_data keys: %s", list(message_data.keys()))
    logger.debug(
        "PACKAGE_DEBUG: result_data type: %s, keys: %s",
        type(result_data),
        list(result_data.keys()) if isinstance(result_data, dict) else "N/A",
    )

    if not (_is_collection_shape(message_data) or _is_collection_shape(result_data)):
        return False, None

    logger.info("Detected package collection result, routing to package handler")
    # Import here to avoid circular imports
    from backend.api.handlers import handle_package_collection

    # For new message format, merge result data into message_data for backwards compatibility
    if result_data and ("packages" in result_data or "package_managers" in result_data):
        combined_data = {**message_data, **result_data}
    else:
        combined_data = message_data

    return True, handle_package_collection(db, connection, combined_data)


async def route_by_result_shape(db, connection, message_data: dict):
    """Route a result no command-type route owned, on its payload's shape."""
    # Check if this is a script execution result
    if "execution_id" in message_data:
        logger.info("Detected script execution result, routing to script handler")
        # Import here to avoid circular imports
        from backend.api.handlers import handle_script_execution_result

        return await handle_script_execution_result(db, connection, message_data)

    # Check if this is a virtualization support result
    result_data = message_data.get("result", {})
    if result_data is None:
        result_data = {}

    # ``data`` may be present but null: command_type_of tolerates that.
    handler = _virtualization_route(result_data, command_type_of(message_data))
    if handler is not None:
        return await handler(db, connection, message_data)

    collected, response = _route_package_collection(
        db, connection, message_data, result_data
    )
    if collected:
        return response

    # Regular command result - just acknowledge
    return {
        "message_type": "command_result_ack",
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
