# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Free-tier (open-source) firewall plan builder.

Generates declarative firewall deployment plans for the 6 basic operations
the open-source server supports: enable, disable, restart, deploy, apply
role ports, remove role ports.

Plans use the same shape that the Pro+ firewall_orchestration_engine emits:
    {
        "flavor": "ufw" | "firewalld" | "pf" | "ipfw" | "npf" | "windows" | "macos",
        "files":            [...],
        "commands":         [...],
        "service_actions":  [...],
        "preserved_ports":  [...],
    }

The agent receives one of these via the generic `apply_deployment_plan`
handler and runs it in order: files → commands → service_actions.

Pro+ licensees get the richer engine in
sysmanage-professional-plus/module-source/firewall_orchestration_engine
which adds source-restricted rules, role assignments, conflict detection
and policy deployment.
"""

from typing import Any, Dict, List, Optional

from backend.services import firewall_plan_bsd as bsd
from backend.services import os_family
from backend.services.platform_refusal import PlatformRefusal

# Ports that must always remain reachable on a managed host. SSH (22) for
# operator access, DNS (53) and DHCP (67) so containerised hosts keep
# basic networking even after a firewall sync.
DEFAULT_PRESERVED_PORTS = (22, 53, 67)

# Repeated argv tokens / descriptions, deduped to satisfy Sonar's
# duplicate-string-literal rule.
ZONE_PUBLIC_FLAG = "--zone=public"
DESC_RELOAD_UFW = "reload ufw"
DESC_RELOAD_FIREWALLD = "reload firewalld"


# Linux family -> the firewall it ships or documents (ROADMAP 28.16 G5).
# RHEL and its clones, Fedora, Amazon Linux and SUSE (Leap 15+, SLES 15+)
# use firewalld; Debian / Ubuntu ufw.  Alpine and Arch ship no firewall
# front end at all: they get ufw, which both package, installed by the
# enable plan itself (``_INSTALLS_UFW``) instead of assumed present.
_LINUX_FLAVOR = {
    os_family.UBUNTU: "ufw",
    os_family.DEBIAN: "ufw",
    os_family.RHEL: "firewalld",
    os_family.FEDORA: "firewalld",
    os_family.AMAZON: "firewalld",
    os_family.SUSE: "firewalld",
    os_family.ALPINE: "ufw",
    os_family.ARCH: "ufw",
}
_INSTALLS_UFW = (os_family.ALPINE, os_family.ARCH)
_PLATFORM_FLAVOR = {
    os_family.OPENBSD: "pf",
    os_family.FREEBSD: "pf",
    os_family.NETBSD: "npf",
    os_family.WINDOWS: "windows",
    os_family.MACOS: "macos",
}


def detect_firewall_flavor(
    host_platform: Optional[str],
    host_release: Optional[str],
    os_details: Any = None,
) -> str:
    """
    Pick the canonical firewall name for a host.

    Returns: ufw | firewalld | pf | ipfw | npf | windows | macos.
    The OS comes from the shared resolver (os_family), so "Red Hat
    Enterprise 9.4" and "SLES 15.6" get firewalld.  Unknown Linux distros and
    unknown platforms still default to ufw so the agent gets a runnable plan.
    """
    identity = os_family.resolve(
        {
            "platform": host_platform,
            "platform_release": host_release,
            "os_details": os_details,
        }
    )
    if identity.family in _PLATFORM_FLAVOR:
        return _PLATFORM_FLAVOR[identity.family]
    return _LINUX_FLAVOR.get(identity.family, "ufw")


def _flavor_of(host_info: Dict[str, Any]) -> str:
    return detect_firewall_flavor(
        host_info.get("platform"),
        host_info.get("platform_release"),
        host_info.get("os_details"),
    )


def _with_ufw_install(
    host_info: Dict[str, Any], plan: Dict[str, Any]
) -> Dict[str, Any]:
    """Alpine and Arch install no firewall by default: put ufw on first."""
    if plan.get("flavor") == "ufw" and os_family.resolve(host_info).family in (
        _INSTALLS_UFW
    ):
        plan = dict(plan, packages=["ufw"])
    return plan


def _preserved_ports(extra: Optional[List[int]] = None) -> List[int]:
    s = set(DEFAULT_PRESERVED_PORTS)
    if extra:
        for p in extra:
            if isinstance(p, int):
                s.add(p)
    return sorted(s)


# ---------------------------------------------------------------------------
# UFW (Ubuntu / Debian)
# ---------------------------------------------------------------------------


def _ufw_enable_plan(agent_ports: Optional[List[int]] = None) -> Dict[str, Any]:
    preserved = _preserved_ports(agent_ports)
    commands = []
    for port in preserved:
        commands.append(
            {
                "argv": ["ufw", "allow", f"{port}/tcp"],
                "sudo": True,
                "timeout": 10,
                "ignore_errors": True,
                "description": f"preserve management port {port}/tcp",
            }
        )
    commands.append(
        {
            "argv": ["ufw", "--force", "enable"],
            "sudo": True,
            "timeout": 10,
            "ignore_errors": False,
            "description": "enable ufw",
        }
    )
    return {
        "flavor": "ufw",
        "files": [],
        "commands": commands,
        "service_actions": [{"service": "ufw", "action": "enable"}],
        "preserved_ports": preserved,
    }


def _ufw_disable_plan() -> Dict[str, Any]:
    return {
        "flavor": "ufw",
        "files": [],
        "commands": [
            {
                "argv": ["ufw", "disable"],
                "sudo": True,
                "timeout": 10,
                "ignore_errors": False,
                "description": "disable ufw",
            },
        ],
        "service_actions": [{"service": "ufw", "action": "stop"}],
        "preserved_ports": [],
    }


def _ufw_restart_plan() -> Dict[str, Any]:
    return {
        "flavor": "ufw",
        "files": [],
        "commands": [
            {
                "argv": ["ufw", "reload"],
                "sudo": True,
                "timeout": 10,
                "ignore_errors": False,
                "description": DESC_RELOAD_UFW,
            },
        ],
        "service_actions": [],
        "preserved_ports": [],
    }


def _ufw_apply_role_ports(
    ipv4_ports: List[Dict], ipv6_ports: List[Dict]
) -> Dict[str, Any]:
    commands = []
    for spec in (ipv4_ports or []) + (ipv6_ports or []):
        port = spec.get("port")
        if spec.get("tcp"):
            commands.append(
                {
                    "argv": ["ufw", "allow", f"{port}/tcp"],
                    "sudo": True,
                    "timeout": 10,
                    "ignore_errors": True,
                    "description": f"allow {port}/tcp",
                }
            )
        if spec.get("udp"):
            commands.append(
                {
                    "argv": ["ufw", "allow", f"{port}/udp"],
                    "sudo": True,
                    "timeout": 10,
                    "ignore_errors": True,
                    "description": f"allow {port}/udp",
                }
            )
    commands.append(
        {
            "argv": ["ufw", "reload"],
            "sudo": True,
            "timeout": 10,
            "ignore_errors": True,
            "description": DESC_RELOAD_UFW,
        }
    )
    return {
        "flavor": "ufw",
        "files": [],
        "commands": commands,
        "service_actions": [],
        "preserved_ports": [],
    }


def _ufw_remove_role_ports(
    ipv4_ports: List[Dict],
    ipv6_ports: List[Dict],
    agent_ports: Optional[List[int]] = None,
) -> Dict[str, Any]:
    preserved = set(_preserved_ports(agent_ports))
    commands = []
    skipped = []
    for spec in (ipv4_ports or []) + (ipv6_ports or []):
        port = spec.get("port")
        if port in preserved:
            skipped.append(port)
            continue
        if spec.get("tcp"):
            commands.append(
                {
                    "argv": ["ufw", "delete", "allow", f"{port}/tcp"],
                    "sudo": True,
                    "timeout": 10,
                    "ignore_errors": True,
                    "description": f"remove {port}/tcp",
                }
            )
        if spec.get("udp"):
            commands.append(
                {
                    "argv": ["ufw", "delete", "allow", f"{port}/udp"],
                    "sudo": True,
                    "timeout": 10,
                    "ignore_errors": True,
                    "description": f"remove {port}/udp",
                }
            )
    commands.append(
        {
            "argv": ["ufw", "reload"],
            "sudo": True,
            "timeout": 10,
            "ignore_errors": True,
            "description": DESC_RELOAD_UFW,
        }
    )
    return {
        "flavor": "ufw",
        "files": [],
        "commands": commands,
        "service_actions": [],
        "skipped_preserved_ports": sorted(set(skipped)),
    }


# ---------------------------------------------------------------------------
# firewalld (RHEL / CentOS / Fedora / Rocky)
# ---------------------------------------------------------------------------


def _firewalld_enable_plan(agent_ports: Optional[List[int]] = None) -> Dict[str, Any]:
    preserved = _preserved_ports(agent_ports)
    commands = []
    for port in preserved:
        commands.append(
            {
                "argv": [
                    "firewall-cmd",
                    "--permanent",
                    ZONE_PUBLIC_FLAG,
                    f"--add-port={port}/tcp",
                ],
                "sudo": True,
                "timeout": 10,
                "ignore_errors": True,
                "description": f"preserve management port {port}/tcp",
            }
        )
    commands.append(
        {
            "argv": ["firewall-cmd", "--reload"],
            "sudo": True,
            "timeout": 10,
            "ignore_errors": False,
            "description": DESC_RELOAD_FIREWALLD,
        }
    )
    return {
        "flavor": "firewalld",
        "files": [],
        "commands": commands,
        "service_actions": [
            {"service": "firewalld", "action": "enable"},
            {"service": "firewalld", "action": "start"},
        ],
        "preserved_ports": preserved,
    }


def _firewalld_disable_plan() -> Dict[str, Any]:
    return {
        "flavor": "firewalld",
        "files": [],
        "commands": [],
        "service_actions": [
            {"service": "firewalld", "action": "stop"},
            {"service": "firewalld", "action": "disable"},
        ],
    }


def _firewalld_restart_plan() -> Dict[str, Any]:
    return {
        "flavor": "firewalld",
        "files": [],
        "commands": [
            {
                "argv": ["firewall-cmd", "--reload"],
                "sudo": True,
                "timeout": 10,
                "ignore_errors": False,
                "description": DESC_RELOAD_FIREWALLD,
            },
        ],
        "service_actions": [{"service": "firewalld", "action": "restart"}],
    }


def _firewalld_apply_role_ports(
    ipv4_ports: List[Dict], ipv6_ports: List[Dict]
) -> Dict[str, Any]:
    commands = []
    for spec in (ipv4_ports or []) + (ipv6_ports or []):
        port = spec.get("port")
        if spec.get("tcp"):
            commands.append(
                {
                    "argv": [
                        "firewall-cmd",
                        "--permanent",
                        ZONE_PUBLIC_FLAG,
                        f"--add-port={port}/tcp",
                    ],
                    "sudo": True,
                    "timeout": 10,
                    "ignore_errors": True,
                    "description": f"allow {port}/tcp",
                }
            )
        if spec.get("udp"):
            commands.append(
                {
                    "argv": [
                        "firewall-cmd",
                        "--permanent",
                        ZONE_PUBLIC_FLAG,
                        f"--add-port={port}/udp",
                    ],
                    "sudo": True,
                    "timeout": 10,
                    "ignore_errors": True,
                    "description": f"allow {port}/udp",
                }
            )
    commands.append(
        {
            "argv": ["firewall-cmd", "--reload"],
            "sudo": True,
            "timeout": 10,
            "ignore_errors": False,
            "description": DESC_RELOAD_FIREWALLD,
        }
    )
    return {
        "flavor": "firewalld",
        "files": [],
        "commands": commands,
        "service_actions": [],
    }


def _firewalld_remove_role_ports(
    ipv4_ports: List[Dict],
    ipv6_ports: List[Dict],
    agent_ports: Optional[List[int]] = None,
) -> Dict[str, Any]:
    preserved = set(_preserved_ports(agent_ports))
    commands = []
    skipped = []
    for spec in (ipv4_ports or []) + (ipv6_ports or []):
        port = spec.get("port")
        if port in preserved:
            skipped.append(port)
            continue
        if spec.get("tcp"):
            commands.append(
                {
                    "argv": [
                        "firewall-cmd",
                        "--permanent",
                        ZONE_PUBLIC_FLAG,
                        f"--remove-port={port}/tcp",
                    ],
                    "sudo": True,
                    "timeout": 10,
                    "ignore_errors": True,
                    "description": f"remove {port}/tcp",
                }
            )
        if spec.get("udp"):
            commands.append(
                {
                    "argv": [
                        "firewall-cmd",
                        "--permanent",
                        ZONE_PUBLIC_FLAG,
                        f"--remove-port={port}/udp",
                    ],
                    "sudo": True,
                    "timeout": 10,
                    "ignore_errors": True,
                    "description": f"remove {port}/udp",
                }
            )
    commands.append(
        {
            "argv": ["firewall-cmd", "--reload"],
            "sudo": True,
            "timeout": 10,
            "ignore_errors": False,
            "description": DESC_RELOAD_FIREWALLD,
        }
    )
    return {
        "flavor": "firewalld",
        "files": [],
        "commands": commands,
        "service_actions": [],
        "skipped_preserved_ports": sorted(set(skipped)),
    }


# ---------------------------------------------------------------------------
# Windows Firewall (netsh advfirewall)
# ---------------------------------------------------------------------------


def _windows_enable_plan(agent_ports: Optional[List[int]] = None) -> Dict[str, Any]:
    preserved_set = {3389}  # RDP
    preserved_set.update(DEFAULT_PRESERVED_PORTS)
    if agent_ports:
        for p in agent_ports:
            if isinstance(p, int):
                preserved_set.add(p)
    preserved = sorted(preserved_set)
    commands = []
    for port in preserved:
        commands.append(
            {
                "argv": [
                    "netsh",
                    "advfirewall",
                    "firewall",
                    "add",
                    "rule",
                    f"name=SysManage Preserve {port}/TCP",
                    "dir=in",
                    "action=allow",
                    "protocol=TCP",
                    f"localport={port}",
                ],
                "sudo": False,
                "elevated": True,
                "timeout": 10,
                "ignore_errors": True,
                "description": f"preserve management port {port}/tcp",
            }
        )
    commands.append(
        {
            "argv": ["netsh", "advfirewall", "set", "allprofiles", "state", "on"],
            "sudo": False,
            "elevated": True,
            "timeout": 10,
            "ignore_errors": False,
            "description": "enable Windows Firewall (all profiles)",
        }
    )
    return {
        "flavor": "windows",
        "files": [],
        "commands": commands,
        "service_actions": [{"service": "MpsSvc", "action": "start"}],
        "preserved_ports": preserved,
    }


def _windows_disable_plan() -> Dict[str, Any]:
    return {
        "flavor": "windows",
        "files": [],
        "commands": [
            {
                "argv": ["netsh", "advfirewall", "set", "allprofiles", "state", "off"],
                "sudo": False,
                "elevated": True,
                "timeout": 10,
                "ignore_errors": False,
                "description": "disable Windows Firewall",
            },
        ],
        "service_actions": [],
    }


def _windows_restart_plan() -> Dict[str, Any]:
    return {
        "flavor": "windows",
        "files": [],
        "commands": [],
        "service_actions": [{"service": "MpsSvc", "action": "restart"}],
    }


def _windows_apply_role_ports(
    ipv4_ports: List[Dict], ipv6_ports: List[Dict]
) -> Dict[str, Any]:
    commands = []
    for spec in (ipv4_ports or []) + (ipv6_ports or []):
        port = spec.get("port")
        for proto_name, key in (("TCP", "tcp"), ("UDP", "udp")):
            if spec.get(key):
                commands.append(
                    {
                        "argv": [
                            "netsh",
                            "advfirewall",
                            "firewall",
                            "add",
                            "rule",
                            f"name=SysManage Port {port}/{proto_name}",
                            "dir=in",
                            "action=allow",
                            f"protocol={proto_name}",
                            f"localport={port}",
                        ],
                        "sudo": False,
                        "elevated": True,
                        "timeout": 10,
                        "ignore_errors": True,
                        "description": f"allow {port}/{key}",
                    }
                )
    return {
        "flavor": "windows",
        "files": [],
        "commands": commands,
        "service_actions": [],
    }


def _windows_remove_role_ports(
    ipv4_ports: List[Dict], ipv6_ports: List[Dict]
) -> Dict[str, Any]:
    commands = []
    for spec in (ipv4_ports or []) + (ipv6_ports or []):
        port = spec.get("port")
        for proto_name, key in (("TCP", "tcp"), ("UDP", "udp")):
            if spec.get(key):
                commands.append(
                    {
                        "argv": [
                            "netsh",
                            "advfirewall",
                            "firewall",
                            "delete",
                            "rule",
                            f"name=SysManage Port {port}/{proto_name}",
                        ],
                        "sudo": False,
                        "elevated": True,
                        "timeout": 10,
                        "ignore_errors": True,
                        "description": f"remove {port}/{key}",
                    }
                )
    return {
        "flavor": "windows",
        "files": [],
        "commands": commands,
        "service_actions": [],
    }


# ---------------------------------------------------------------------------
# macOS Application Firewall (socketfilterfw -- port-based ops are no-ops here)
# ---------------------------------------------------------------------------


_SOCKETFILTERFW = "/usr/libexec/ApplicationFirewall/socketfilterfw"


def _macos_enable_plan() -> Dict[str, Any]:
    return {
        "flavor": "macos",
        "files": [],
        "commands": [
            {
                "argv": [_SOCKETFILTERFW, "--setglobalstate", "on"],
                "sudo": True,
                "timeout": 10,
                "ignore_errors": False,
                "description": "enable macOS Application Firewall",
            },
        ],
        "service_actions": [],
    }


def _macos_disable_plan() -> Dict[str, Any]:
    return {
        "flavor": "macos",
        "files": [],
        "commands": [
            {
                "argv": [_SOCKETFILTERFW, "--setglobalstate", "off"],
                "sudo": True,
                "timeout": 10,
                "ignore_errors": False,
                "description": "disable macOS Application Firewall",
            },
        ],
        "service_actions": [],
    }


def _macos_restart_plan() -> Dict[str, Any]:
    # No discrete restart for socketfilterfw; toggle off+on.
    return {
        "flavor": "macos",
        "files": [],
        "commands": [
            {
                "argv": [_SOCKETFILTERFW, "--setglobalstate", "off"],
                "sudo": True,
                "timeout": 10,
                "ignore_errors": True,
                "description": "toggle macOS firewall off",
            },
            {
                "argv": [_SOCKETFILTERFW, "--setglobalstate", "on"],
                "sudo": True,
                "timeout": 10,
                "ignore_errors": False,
                "description": "toggle macOS firewall on",
            },
        ],
        "service_actions": [],
    }


# ---------------------------------------------------------------------------
# Per-flavor dispatch tables
# ---------------------------------------------------------------------------


_ENABLE_BY_FLAVOR = {
    "ufw": lambda host_info: _ufw_enable_plan(host_info.get("agent_ports")),
    "firewalld": lambda host_info: _firewalld_enable_plan(host_info.get("agent_ports")),
    "windows": lambda host_info: _windows_enable_plan(host_info.get("agent_ports")),
    "macos": lambda host_info: _macos_enable_plan(),
    "pf": lambda host_info: bsd.pf_enable_plan(),
    "npf": lambda host_info: bsd.npf_enable_plan(),
}

_DISABLE_BY_FLAVOR = {
    "ufw": lambda host_info: _ufw_disable_plan(),
    "firewalld": lambda host_info: _firewalld_disable_plan(),
    "windows": lambda host_info: _windows_disable_plan(),
    "macos": lambda host_info: _macos_disable_plan(),
    "pf": lambda host_info: bsd.pf_disable_plan(),
    "npf": lambda host_info: bsd.npf_disable_plan(),
}

_RESTART_BY_FLAVOR = {
    "ufw": lambda host_info: _ufw_restart_plan(),
    "firewalld": lambda host_info: _firewalld_restart_plan(),
    "windows": lambda host_info: _windows_restart_plan(),
    "macos": lambda host_info: _macos_restart_plan(),
    "pf": lambda host_info: bsd.pf_restart_plan(),
    "npf": lambda host_info: bsd.npf_restart_plan(),
}

_APPLY_BY_FLAVOR = {
    "ufw": lambda host_info, v4, v6: _ufw_apply_role_ports(v4, v6),
    "firewalld": lambda host_info, v4, v6: _firewalld_apply_role_ports(v4, v6),
    "windows": lambda host_info, v4, v6: _windows_apply_role_ports(v4, v6),
    "macos": lambda host_info, v4, v6: bsd.macos_role_ports(host_info),
    "pf": lambda host_info, v4, v6: bsd.pf_apply_role_ports(v4, v6),
    "npf": lambda host_info, v4, v6: bsd.npf_apply_role_ports(v4, v6),
}

_REMOVE_BY_FLAVOR = {
    "ufw": lambda host_info, v4, v6: _ufw_remove_role_ports(
        v4, v6, host_info.get("agent_ports")
    ),
    "firewalld": lambda host_info, v4, v6: _firewalld_remove_role_ports(
        v4, v6, host_info.get("agent_ports")
    ),
    "windows": lambda host_info, v4, v6: _windows_remove_role_ports(v4, v6),
    "macos": lambda host_info, v4, v6: bsd.macos_role_ports(host_info),
    "pf": lambda host_info, v4, v6: bsd.pf_remove_role_ports(
        v4, v6, _preserved_ports(host_info.get("agent_ports"))
    ),
    "npf": lambda host_info, v4, v6: bsd.npf_remove_role_ports(
        v4, v6, _preserved_ports(host_info.get("agent_ports"))
    ),
}


# ---------------------------------------------------------------------------
# Public API: 6 builder entry points used by the API endpoints
# ---------------------------------------------------------------------------


def build_enable_plan(host_info: Dict[str, Any]) -> Dict[str, Any]:
    """Build a plan that turns the host's firewall on with management ports preserved."""
    flavor = _flavor_of(host_info)
    return _with_ufw_install(host_info, _ENABLE_BY_FLAVOR[flavor](host_info))


def build_disable_plan(host_info: Dict[str, Any]) -> Dict[str, Any]:
    """Build a plan that turns the host's firewall off."""
    flavor = _flavor_of(host_info)
    return _DISABLE_BY_FLAVOR[flavor](host_info)


def build_restart_plan(host_info: Dict[str, Any]) -> Dict[str, Any]:
    """Build a plan that reloads/restarts the host's firewall."""
    flavor = _flavor_of(host_info)
    return _RESTART_BY_FLAVOR[flavor](host_info)


def build_deploy_plan(host_info: Dict[str, Any]) -> Dict[str, Any]:
    """Build a plan that brings the firewall up. (Same as enable for the basic tier.)"""
    return build_enable_plan(host_info)


def build_apply_role_ports_plan(
    host_info: Dict[str, Any],
    ipv4_ports: List[Dict],
    ipv6_ports: List[Dict],
) -> Dict[str, Any]:
    """Build a plan that adds the given role's port-permits.

    Raises ``PlatformRefusal`` where no port rule can exist (macOS).
    """
    flavor = _flavor_of(host_info)
    return _APPLY_BY_FLAVOR[flavor](host_info, ipv4_ports, ipv6_ports)


def build_remove_role_ports_plan(
    host_info: Dict[str, Any],
    ipv4_ports: List[Dict],
    ipv6_ports: List[Dict],
) -> Dict[str, Any]:
    """Build a plan that removes the given role's port-permits (preserved ports skipped)."""
    flavor = _flavor_of(host_info)
    return _REMOVE_BY_FLAVOR[flavor](host_info, ipv4_ports, ipv6_ports)


def role_ports_refusal(host_info: Dict[str, Any]) -> Optional[PlatformRefusal]:
    """The refusal firewall roles meet on this host, or None when they apply.

    Asked BEFORE a role assignment is stored, so a refused host never keeps
    an assignment that nothing enforces (ROADMAP 28.16 G6).
    """
    if _flavor_of(host_info) == "macos":
        return bsd.macos_role_ports_refusal(host_info)
    return None
