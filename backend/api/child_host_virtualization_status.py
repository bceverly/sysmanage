# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Virtualization status API endpoints.
Handles checking virtualization support and status for hosts.
"""

import json
import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException

from backend.api.child_host_utils import (
    authorize_on_main,
    get_host_or_404,
    raise_engine_declined,
    verify_host_active,
)
from backend.auth.auth_bearer import JWTBearer, get_current_user
from backend.i18n import _
from backend.licensing.module_loader import module_loader
from backend.persistence import models
from backend.persistence.partitions import request_sessionmaker
from backend.security.roles import SecurityRoles
from backend.services import os_family as os_family_service
from backend.utils.verbosity_logger import sanitize_log

router = APIRouter()


def _check_container_module():
    """Refuse the request when the Pro+ container_engine module isn't loaded."""
    if module_loader.get_module("container_engine") is None:
        raise HTTPException(
            status_code=402,
            detail=_(
                "Container/VM management requires a SysManage Professional+ license. "
                "Please upgrade to access this feature."
            ),
        )


def _try_check_virtualization_support_plan(host_id: str) -> bool:
    """Dispatch the capabilities probe via the container_engine plan path."""
    container_engine = module_loader.get_module("container_engine")
    if container_engine is None:
        return False
    builder = getattr(container_engine, "build_check_virtualization_support_plan", None)
    if builder is None:
        return False
    try:
        plan = builder()
        # pylint: disable=import-outside-toplevel
        from backend.services.proplus_dispatch import (
            enqueue_apply_plan,
            register_host_op_correlation,
        )

        message_id = enqueue_apply_plan(host_id=str(host_id), plan=plan, timeout=60)
        register_host_op_correlation(
            message_id, "check_virtualization_support", str(host_id)
        )
        return True
    except Exception as exc:  # pylint: disable=broad-exception-caught
        logging.getLogger(__name__).warning(
            "Capability probe plan path failed for host %s: %s",
            sanitize_log(host_id),
            exc,
        )
        return False


@router.get(
    "/host/{host_id}/virtualization",
    dependencies=[Depends(JWTBearer())],
)
def get_virtualization_support(
    host_id: str,
    current_user: str = Depends(get_current_user),
):
    """
    Get virtualization capabilities for a host.
    Requires VIEW_CHILD_HOST permission and a Pro+ license.
    """
    _check_container_module()
    # Authz is server-global (User lives in the bootstrap DB); host data is
    # tenant-scoped -- route it to the active tenant's database.
    authorize_on_main(current_user, SecurityRoles.VIEW_CHILD_HOST)
    session_local = request_sessionmaker()

    with session_local() as session:
        host = get_host_or_404(session, host_id)
        verify_host_active(host)

        if not _try_check_virtualization_support_plan(host_id):
            raise_engine_declined()

        session.commit()

        return {
            "result": True,
            "message": _(
                "Virtualization support check requested. "
                "Results will be available shortly."
            ),
        }


@router.get(
    "/host/{host_id}/virtualization/status",
    dependencies=[Depends(JWTBearer())],
)
def get_virtualization_status(
    host_id: str,
    current_user: str = Depends(get_current_user),
):
    """
    Get the current virtualization status for a host.
    Returns cached virtualization info from the last agent report.
    Requires VIEW_CHILD_HOST permission and a Pro+ license.
    """
    _check_container_module()
    # Authz is server-global; host data is tenant-scoped.
    authorize_on_main(current_user, SecurityRoles.VIEW_CHILD_HOST)
    session_local = request_sessionmaker()

    with session_local() as session:
        host = get_host_or_404(session, host_id)

        # Check if reboot is required for WSL enablement
        reboot_required = (
            host.reboot_required
            and host.reboot_required_reason == "WSL feature enablement pending"
        )

        # If we have stored virtualization data from agent, use it
        if host.virtualization_capabilities:
            try:
                capabilities = json.loads(host.virtualization_capabilities)
                supported_types = (
                    json.loads(host.virtualization_types)
                    if host.virtualization_types
                    else []
                )

                # Override reboot status from stored data if WSL needs enable
                wsl_caps = capabilities.get("wsl", {})
                if wsl_caps.get("needs_enable") and not reboot_required:
                    # WSL needs to be enabled but no reboot pending yet
                    pass  # Keep needs_enable from capabilities

                return _with_reason(
                    host,
                    {
                        "supported_types": supported_types,
                        "capabilities": capabilities,
                        "reboot_required": reboot_required,
                    },
                )
            except json.JSONDecodeError:
                pass  # Fall through to inference logic

        # Fallback: infer from platform and child hosts if no stored data
        return _with_reason(
            host, _infer_virtualization_status(session, host, host_id, reboot_required)
        )


# 28.16 G22: why a host offers no hypervisor, as a reason code the UI
# translates, instead of an empty tab with no word.  NetBSD has NVMM and macOS
# Virtualization.framework, but SysManage has no child-host support for either
# yet; an unrecognized OS is said to be unknown rather than unsupported.
NO_HYPERVISOR_SUPPORT = "no_hypervisor_support"
UNKNOWN_PLATFORM = "unknown_platform"
_NO_HYPERVISOR_FAMILIES = (os_family_service.NETBSD, os_family_service.MACOS)


def _host_family(host) -> str:
    """The host's OS family from the shared resolver.  A Linux host whose
    distribution is not known yet (no release reported) is still Linux, and
    "Windows 11" is still Windows: the agent's platform word decides those."""
    family = os_family_service.os_family(host).family
    if family != os_family_service.UNKNOWN:
        return family
    platform = getattr(host, "platform", None) or ""
    if "Windows" in platform:
        return os_family_service.WINDOWS
    if "Linux" in platform:
        return os_family_service.DEBIAN  # any Linux family: lxd + kvm
    return family


def _no_hypervisor_reason(host) -> Optional[str]:
    """The reason code for a host whose OS SysManage has no hypervisor for."""
    family = _host_family(host)
    if family in _NO_HYPERVISOR_FAMILIES:
        return NO_HYPERVISOR_SUPPORT
    if family == os_family_service.UNKNOWN:
        return UNKNOWN_PLATFORM
    return None


def _with_reason(host, status: dict) -> dict:
    """``status`` plus ``unsupported_reason``: None when the host has a
    hypervisor type to offer, else the code saying why it has none."""
    reason = None
    if not status.get("supported_types"):
        reason = _no_hypervisor_reason(host) or NO_HYPERVISOR_SUPPORT
    return {**status, "unsupported_reason": reason}


def _infer_virtualization_status(session, host, host_id: str, reboot_required) -> dict:
    """The status of a host whose agent has not reported one, from its OS
    family (the shared resolver) and its child hosts."""
    family = _host_family(host)
    if family == os_family_service.WINDOWS:
        return _get_windows_virtualization_status(session, host_id, reboot_required)
    if family in os_family_service.LINUX_FAMILIES:
        return _get_linux_virtualization_status(session, host_id)
    if family == os_family_service.OPENBSD:
        return _get_bsd_hypervisor_status(session, host_id, "vmm")
    if family == os_family_service.FREEBSD:
        return _get_bsd_hypervisor_status(session, host_id, "bhyve")
    return {
        "supported_types": [],
        "capabilities": {},
        "reboot_required": False,
    }


def _get_windows_virtualization_status(
    session, host_id: str, reboot_required: bool
) -> dict:
    """Get virtualization status for Windows hosts (WSL)."""
    wsl_enabled = False
    wsl_available = True
    needs_enable = False

    # Check if there are any WSL child hosts - if so, WSL is enabled
    child_hosts = (
        session.query(models.HostChild)
        .filter(
            models.HostChild.parent_host_id == host_id,
            models.HostChild.child_type == "wsl",
        )
        .count()
    )
    if child_hosts > 0:
        wsl_enabled = True
    else:
        # WSL is available but may need enabling
        needs_enable = True

    if reboot_required:
        # WSL enablement in progress, waiting for reboot
        needs_enable = False

    return {
        "supported_types": ["wsl"],
        "capabilities": {
            "wsl": {
                "available": wsl_available,
                "enabled": wsl_enabled,
                "needs_enable": needs_enable and not wsl_enabled,
            }
        },
        "reboot_required": reboot_required,
    }


def _get_linux_virtualization_status(session, host_id: str) -> dict:
    """Get virtualization status for Linux hosts (LXD and KVM)."""
    # For Linux hosts, check both LXD and KVM capabilities
    # Linux can have multiple hypervisors simultaneously
    supported_types = []
    capabilities = {}

    # Check LXD (Ubuntu 22.04+)
    lxd_child_hosts = (
        session.query(models.HostChild)
        .filter(
            models.HostChild.parent_host_id == host_id,
            models.HostChild.child_type == "lxd",
        )
        .count()
    )

    # If there are LXD containers, LXD must be installed and initialized
    if lxd_child_hosts > 0:
        supported_types.append("lxd")
        capabilities["lxd"] = {
            "available": True,
            "installed": True,
            "initialized": True,
            "needs_install": False,
            "needs_init": False,
        }
    else:
        # No stored data and no containers - assume LXD available but needs setup
        supported_types.append("lxd")
        capabilities["lxd"] = {
            "available": True,
            "installed": False,
            "initialized": False,
            "needs_install": True,
            "needs_init": True,
        }

    # Check KVM
    kvm_child_hosts = (
        session.query(models.HostChild)
        .filter(
            models.HostChild.parent_host_id == host_id,
            models.HostChild.child_type == "kvm",
        )
        .count()
    )

    # If there are KVM VMs, KVM must be installed and initialized
    if kvm_child_hosts > 0:
        supported_types.append("kvm")
        capabilities["kvm"] = {
            "available": True,
            "installed": True,
            "enabled": True,
            "running": True,
            "initialized": True,
            "needs_install": False,
            "needs_enable": False,
            "needs_init": False,
        }
    else:
        # No stored data and no VMs - assume KVM may be available
        # The actual availability will come from agent-reported data
        supported_types.append("kvm")
        capabilities["kvm"] = {
            "available": True,  # Assume available, agent will confirm
            "installed": False,
            "enabled": False,
            "running": False,
            "initialized": False,
            "needs_install": True,
            "needs_enable": True,
            "needs_init": True,
        }

    return {
        "supported_types": supported_types,
        "capabilities": capabilities,
        "reboot_required": False,
    }


def _get_bsd_hypervisor_status(session, host_id: str, child_type: str) -> dict:
    """Status for a BSD hypervisor with no agent report yet: ``vmm`` on
    OpenBSD, ``bhyve`` on FreeBSD (28.16 G21: FreeBSD used to read "Unknown
    platform").  Running when the host already has such children; otherwise
    available and waiting to be enabled."""
    children = (
        session.query(models.HostChild)
        .filter(
            models.HostChild.parent_host_id == host_id,
            models.HostChild.child_type == child_type,
        )
        .count()
    )
    active = children > 0
    return {
        "supported_types": [child_type],
        "capabilities": {
            child_type: {
                "available": True,
                "enabled": active,
                "running": active,
                "initialized": active,
                "kernel_supported": True,
                "needs_enable": not active,
            }
        },
        "reboot_required": False,
    }


def _get_openbsd_virtualization_status(session, host_id: str) -> dict:
    """OpenBSD (vmm) -- kept for callers; see _get_bsd_hypervisor_status."""
    return _get_bsd_hypervisor_status(session, host_id, "vmm")
