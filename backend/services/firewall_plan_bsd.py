# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""pf (FreeBSD / OpenBSD) and npf (NetBSD) firewall plans -- ROADMAP 28.16 G6.

Split out of ``firewall_plan_builder`` (which keeps the dispatch tables) so
both stay under the file-length gate.

ROLE PORTS WITHOUT REWRITING THE OPERATOR'S RULESET
---------------------------------------------------
Until 28.16 the open-source builder returned an EMPTY plan for pf and npf
role ports ("needs a full pf.conf rewrite"), the endpoint queued it and the
operator saw success for a change that never happened.  These plans never
regenerate the main ruleset; they add one SysManage-owned piece beside it:

* pf: the role ports live in their own anchor file,
  ``/etc/pf.anchors/sysmanage``, rewritten whole on every change (the
  server always sends the host's full set of role ports).  ``/etc/pf.conf``
  gains two lines at its end -- ``anchor "sysmanage"`` and the matching
  ``load anchor`` -- so the rules are evaluated and survive a reboot.  The
  rules are ``pass in quick``, so they win over a ``block`` earlier in
  pf.conf (pf is last-match; ``quick`` stops evaluation).  The ruleset is
  checked with ``pfctl -nf`` before it is loaded.
* npf: a dynamic ruleset named ``sysmanage`` declared at the top of the
  ``group default`` block of ``/etc/npf.conf``; the role ports are put in
  it with ``npfctl rule sysmanage add`` (flushed first, since the full set
  is sent).  npf.conf without a ``group default`` block gets no declaration
  and the flush fails, so the plan fails -- loudly, never as success.

Every program here is on the BSD sudoers allowlists the agent ships
(``sed``, ``pfctl``, ``npfctl``); the anchor file goes through the agent's
own file deployment.
"""

from typing import Any, Dict, List, Optional

from backend.i18n import _
from backend.services.platform_refusal import (
    REASON_PER_APPLICATION_FIREWALL,
    PlatformRefusal,
)

PF_ANCHOR = "sysmanage"
PF_ANCHOR_FILE = "/etc/pf.anchors/sysmanage"
PF_CONF = "/etc/pf.conf"
NPF_RULESET = "sysmanage"
NPF_CONF = "/etc/npf.conf"

_PF_ANCHOR_LINE = f'anchor "{PF_ANCHOR}"'
_PF_LOAD_LINE = f'load anchor "{PF_ANCHOR}" from "{PF_ANCHOR_FILE}"'
_NPF_RULESET_LINE = f'ruleset "{NPF_RULESET}"'
# sed in-place with an attached backup suffix (all BSD seds and GNU sed).
_SED_IN_PLACE = "-i.sysmanage-bak"

# (spec key, pf/npf protocol name)
_PROTOCOLS = (("tcp", "tcp"), ("udp", "udp"))


def _cmd(argv: List[str], description: str, ignore_errors: bool = False) -> Dict:
    return {
        "argv": argv,
        "sudo": True,
        "timeout": 30,
        "ignore_errors": ignore_errors,
        "description": description,
    }


def _spec_rules(family: str, spec: Dict):
    """Yield (family, protocol, port) for each protocol one port spec permits."""
    port = spec.get("port")
    if not isinstance(port, int) or isinstance(port, bool):
        return
    for key, proto in _PROTOCOLS:
        if spec.get(key):
            yield family, proto, port


def _port_rules(ipv4_ports: List[Dict], ipv6_ports: List[Dict]):
    """Yield (family, protocol, port) for every permit, de-duplicated, in order."""
    seen = set()
    for family, specs in (("inet", ipv4_ports or []), ("inet6", ipv6_ports or [])):
        for spec in specs:
            for rule in _spec_rules(family, spec):
                if rule not in seen:
                    seen.add(rule)
                    yield rule


# ---------------------------------------------------------------------------
# pf (OpenBSD / FreeBSD) -- on/off via pfctl
# ---------------------------------------------------------------------------


def pf_enable_plan() -> Dict[str, Any]:
    """Turn pf on and enable it at boot."""
    return {
        "flavor": "pf",
        "files": [],
        "commands": [_cmd(["pfctl", "-e"], "enable pf", ignore_errors=True)],
        "service_actions": [
            {"service": "pf", "action": "enable"},
            {"service": "pf", "action": "start"},
        ],
    }


def pf_disable_plan() -> Dict[str, Any]:
    """Turn pf off and disable it at boot."""
    return {
        "flavor": "pf",
        "files": [],
        "commands": [_cmd(["pfctl", "-d"], "disable pf", ignore_errors=True)],
        "service_actions": [
            {"service": "pf", "action": "stop"},
            {"service": "pf", "action": "disable"},
        ],
    }


def pf_restart_plan() -> Dict[str, Any]:
    """Toggle pf off and on again."""
    return {
        "flavor": "pf",
        "files": [],
        "commands": [
            _cmd(["pfctl", "-d"], "stop pf", ignore_errors=True),
            _cmd(["pfctl", "-e"], "start pf"),
        ],
        "service_actions": [],
    }


def pf_rule(family: str, proto: str, port: int) -> str:
    """One anchor rule permitting ``port``/``proto`` in on ``family``."""
    return (
        f"pass in quick {family} proto {proto} from any to any port {port} keep state"
    )


def _pf_anchor_content(ipv4_ports: List[Dict], ipv6_ports: List[Dict]) -> str:
    lines = [
        "# Managed by SysManage: firewall role ports.",
        "# Rewritten whole on every change; edits here are overwritten.",
    ]
    lines.extend(pf_rule(*rule) for rule in _port_rules(ipv4_ports, ipv6_ports))
    return "\n".join(lines) + "\n"


def _pf_reference_anchor_argv() -> List[str]:
    """sed that makes pf.conf end with the anchor + load lines, exactly once.

    The append comes FIRST in the script: ``d`` ends the cycle, and on the
    last line (where the lines sit after a previous run) a later ``$a``
    would never run.  Queued append text is still written when ``d`` ends
    the cycle.  ``-i.sysmanage-bak`` (attached suffix) is understood by
    FreeBSD, OpenBSD, NetBSD and GNU sed alike.
    """
    return [
        "sed",
        _SED_IN_PLACE,
        "-e",
        f"$a\\\n{_PF_ANCHOR_LINE}\\\n{_PF_LOAD_LINE}",
        "-e",
        f"/^{_PF_ANCHOR_LINE}$/d",
        "-e",
        f'/^load anchor "{PF_ANCHOR}" from /d',
        PF_CONF,
    ]


def pf_apply_role_ports(ipv4_ports: List[Dict], ipv6_ports: List[Dict]) -> Dict:
    """Write the host's full set of role ports into the SysManage anchor."""
    return {
        "flavor": "pf",
        "files": [
            {
                "path": PF_ANCHOR_FILE,
                "content": _pf_anchor_content(ipv4_ports, ipv6_ports),
                "mode": 0o600,
            }
        ],
        "commands": [
            _cmd(
                _pf_reference_anchor_argv(), "reference the sysmanage anchor in pf.conf"
            ),
            _cmd(["pfctl", "-nf", PF_CONF], "check the pf ruleset"),
            _cmd(["pfctl", "-f", PF_CONF], "load the pf ruleset"),
            _cmd(
                ["pfctl", "-a", PF_ANCHOR, "-f", PF_ANCHOR_FILE],
                "load the sysmanage anchor",
            ),
        ],
        "service_actions": [],
    }


def pf_remove_role_ports(
    ipv4_ports: List[Dict], ipv6_ports: List[Dict], preserved: List[int]
) -> Dict:
    """Delete the given permits from the anchor file and reload the anchor."""
    argv = ["sed", _SED_IN_PLACE]
    skipped = set()
    for family, proto, port in _port_rules(ipv4_ports, ipv6_ports):
        if port in preserved:
            skipped.add(port)
            continue
        argv.extend(["-e", f"/^{pf_rule(family, proto, port)}$/d"])
    commands = []
    if len(argv) > 2:
        argv.append(PF_ANCHOR_FILE)
        commands.append(_cmd(argv, "remove role ports from the sysmanage anchor"))
    commands.append(
        _cmd(
            ["pfctl", "-a", PF_ANCHOR, "-f", PF_ANCHOR_FILE],
            "reload the sysmanage anchor",
        )
    )
    return {
        "flavor": "pf",
        "files": [],
        "commands": commands,
        "service_actions": [],
        "skipped_preserved_ports": sorted(skipped),
    }


# ---------------------------------------------------------------------------
# npf (NetBSD)
# ---------------------------------------------------------------------------


def npf_enable_plan() -> Dict[str, Any]:
    """Start npf and enable it at boot."""
    return {
        "flavor": "npf",
        "files": [],
        "commands": [_cmd(["npfctl", "start"], "start npf", ignore_errors=True)],
        "service_actions": [
            {"service": "npf", "action": "enable"},
            {"service": "npf", "action": "start"},
        ],
    }


def npf_disable_plan() -> Dict[str, Any]:
    """Stop npf and disable it at boot."""
    return {
        "flavor": "npf",
        "files": [],
        "commands": [_cmd(["npfctl", "stop"], "stop npf", ignore_errors=True)],
        "service_actions": [
            {"service": "npf", "action": "stop"},
            {"service": "npf", "action": "disable"},
        ],
    }


def npf_restart_plan() -> Dict[str, Any]:
    """Reload the npf configuration."""
    return {
        "flavor": "npf",
        "files": [],
        "commands": [_cmd(["npfctl", "reload"], "reload npf")],
        "service_actions": [],
    }


def npf_rule(family: str, proto: str, port: int) -> List[str]:
    """npf rule syntax (as argv tokens) permitting ``port``/``proto``."""
    npf_family = "inet4" if family == "inet" else "inet6"
    return [
        "pass", "stateful", "in", "final", "family", npf_family,
        "proto", proto, "to", "any", "port", str(port),
    ]  # fmt: skip


def _npf_declare_ruleset_argv() -> List[str]:
    """sed that puts ``ruleset "sysmanage"`` first in ``group default``, once."""
    return [
        "sed",
        _SED_IN_PLACE,
        "-e",
        f"/^[[:space:]]*{_NPF_RULESET_LINE}[[:space:]]*$/d",
        "-e",
        f"/^group default/a\\\n\\    {_NPF_RULESET_LINE}",
        NPF_CONF,
    ]


def npf_apply_role_ports(ipv4_ports: List[Dict], ipv6_ports: List[Dict]) -> Dict:
    """Replace the sysmanage dynamic ruleset with the host's full set of ports."""
    commands = [
        _cmd(_npf_declare_ruleset_argv(), "declare the sysmanage ruleset in npf.conf"),
        _cmd(["npfctl", "validate", NPF_CONF], "check the npf configuration"),
        _cmd(["npfctl", "reload", NPF_CONF], "reload npf"),
        _cmd(["npfctl", "rule", NPF_RULESET, "flush"], "flush the sysmanage ruleset"),
    ]
    for family, proto, port in _port_rules(ipv4_ports, ipv6_ports):
        commands.append(
            _cmd(
                ["npfctl", "rule", NPF_RULESET, "add"] + npf_rule(family, proto, port),
                f"allow {port}/{proto} ({family})",
            )
        )
    return {
        "flavor": "npf",
        "files": [],
        "commands": commands,
        "service_actions": [],
    }


def npf_remove_role_ports(
    ipv4_ports: List[Dict], ipv6_ports: List[Dict], preserved: List[int]
) -> Dict:
    """Remove the given permits from the sysmanage ruleset."""
    commands = []
    skipped = set()
    for family, proto, port in _port_rules(ipv4_ports, ipv6_ports):
        if port in preserved:
            skipped.add(port)
            continue
        commands.append(
            _cmd(
                ["npfctl", "rule", NPF_RULESET, "rem"] + npf_rule(family, proto, port),
                f"remove {port}/{proto} ({family})",
                ignore_errors=True,
            )
        )
    return {
        "flavor": "npf",
        "files": [],
        "commands": commands,
        "service_actions": [],
        "skipped_preserved_ports": sorted(skipped),
    }


# ---------------------------------------------------------------------------
# macOS: the Application Firewall has no ports
# ---------------------------------------------------------------------------


def macos_role_ports_refusal(host_info: Optional[Dict[str, Any]] = None):
    """The refusal for firewall roles on macOS.

    The Application Firewall (socketfilterfw, what enable/disable drive)
    allows or blocks APPLICATIONS; it has no port rules.  macOS also ships
    pf, but Apple owns /etc/pf.conf (OS updates rewrite it) and pf is off
    by default, so port rules there would silently disappear.  Refuse
    plainly instead of queueing an empty plan.
    """
    name = (host_info or {}).get("fqdn") or _("this host")
    return PlatformRefusal(
        REASON_PER_APPLICATION_FIREWALL,
        _(
            "Firewall roles open ports, but the macOS Application Firewall on "
            "%s allows or blocks applications, not ports, so the role cannot "
            "be applied there."
        )
        % name,
        "macOS",
    )


def macos_role_ports(host_info: Dict[str, Any]) -> Dict[str, Any]:
    """Firewall roles on macOS: always refused (see macos_role_ports_refusal)."""
    raise macos_role_ports_refusal(host_info)
