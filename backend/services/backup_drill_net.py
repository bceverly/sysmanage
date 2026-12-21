# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A restore drill's allow-list (ROADMAP 27.2, Bryan 2026-12-02).

The drill's sandbox VM runs on a libvirt network of its own on the
hypervisor (NAT for IPv4 and IPv6), fenced by an nftables allow-list that
the agent package's root-owned ``sysmanage-drill-firewall`` writes: the VM
may open TCP connections only to

* the storage host's restate-proxy (host and port from the drill's target):
  the installer reads the snapshot through it;
* every enabled package source of the SOURCE host itself -- apt, dnf/yum
  and zypper sources, the main archive and mirrors included, as its agent
  reports them -- plus the tenant's own mirror host when there is one: the
  restore reinstalls the snapshot's packages.  A source whose agent has not
  reported them (too old) fails the drill: the list is never guessed;
* the SysManage server the copy enrolls with (the URL its seed's first boot
  writes, reported by the storage host's agent),

each over IPv4 and IPv6.  Names are resolved here when the drill starts and
the result goes into the clone run's history.  Addresses that change while
the drill runs (CDNs): when the hypervisor's dnsmasq has ``nftset``, the
network's DNS adds what it answers for these names to the drill's sets
(``dns_mode`` ``nftset``); otherwise the backup tick re-resolves the names
and adds what changed (``re-resolve``).  Which one ran is recorded.
"""

import json
import socket
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from sqlalchemy import func
from sqlalchemy.orm import Session

from backend.persistence import models
from backend.services import backup_jobs as jobs
from backend.services import backup_proxy as proxy
from backend.services import package_sources

MIRROR_PORTS = (80, 443)
MAX_PORTS = 16
MAX_ADDRESSES = 64
NFTSET = "nftset"
RERESOLVE = "re-resolve"

Resolver = Callable[[str, int], List[str]]
Wants = Dict[str, List[Tuple[str, int]]]


class DrillNetRefused(Exception):
    """The allow-list cannot be made; the message says why, plainly."""


def resolve(host: str, port: int) -> List[str]:
    """Every IPv4 and IPv6 address ``host`` has now."""
    infos = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    return sorted({info[4][0].split("%")[0] for info in infos})


def _url_dest(url: Optional[str]) -> Optional[Tuple[str, int]]:
    try:
        parts = urlsplit(url or "")
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    return parts.hostname, port or (443 if parts.scheme == "https" else 80)


def _tenant_mirror(db: Session, source: models.Host) -> List[Tuple[str, int]]:
    distro = (source.platform_release or "").split()[:1]
    if (
        not distro
        or db.query(models.HostDefaultMirror)
        .filter(
            # The agent reports the release: compared literally, any case,
            # never as a LIKE pattern (28.5).
            func.lower(models.HostDefaultMirror.os_family)
            == distro[0].lower()
        )
        .first()
        is None
    ):
        return []
    config = (
        db.query(models.MirrorPlatformConfig)
        .filter(models.MirrorPlatformConfig.platform == "linux")
        .first()
    )
    host = db.get(models.Host, config.host_id) if config is not None else None
    return [(host.fqdn, port) for port in MIRROR_PORTS] if host is not None else []


def _package_hosts(db: Session, source: models.Host) -> List[Tuple[str, int]]:
    """The source's own package sources, and the tenant's mirror."""
    found, refused = package_sources.destinations(source)
    if found is None:
        raise DrillNetRefused(
            "The source host's agent has not reported its package sources; "
            "upgrade its agent, then run the drill again"
        )
    if refused:
        raise DrillNetRefused(
            "The source host installs packages from a source a drill cannot "
            f"reach by name ({', '.join(refused[:3])})"
        )
    return found + _tenant_mirror(db, source)


def wanted(
    db: Session, source: models.Host, policy, server_url: Optional[str]
) -> Wants:
    """The destinations, by what they are for, before resolving."""
    target = jobs.target_of(db, policy) if policy is not None else None
    if target is None or not proxy.uses_proxy(target):
        raise DrillNetRefused(
            "The drill's backup target is not served through restate-proxy"
        )
    server = _url_dest(server_url)
    if server is None:
        raise DrillNetRefused("The storage host did not say which SysManage server the "
                              "copy enrolls with; update its agent")  # fmt: skip
    return {
        "storage": [(target.proxy_host, int(target.proxy_port or proxy.DEFAULT_PORT))],
        "packages": _package_hosts(db, source),
        "server": [server],
    }


def _groups(by_port: Dict[int, set]) -> List[str]:
    return [
        f"{port}={','.join(sorted(values))}" for port, values in sorted(by_port.items())
    ]


def _resolve_dests(
    dests, resolver: Resolver, addrs: Dict[int, set], names: Dict[int, set]
) -> List[Dict[str, Any]]:
    """Resolve one purpose's destinations into ``addrs`` and ``names``;
    the report entries, one per destination."""
    entries = []
    for host, port in dests:
        try:
            found = resolver(host, port)
        except OSError:
            found = []
        entries.append({"name": host, "port": port, "addresses": found})
        addrs.setdefault(port, set()).update(found)
        if found and found != [host]:
            names.setdefault(port, set()).add(host)  # a name, not a literal
    return entries


def _require_resolved(purpose: str, entries: List[Dict[str, Any]]) -> None:
    """Refused when none of a purpose's destinations has an address."""
    if not any(entry["addresses"] for entry in entries):
        listed = ", ".join(f"{e['name']}:{e['port']}" for e in entries) or "none"
        raise DrillNetRefused(
            f"The drill's {purpose} destination could not be resolved ({listed}); "
            "the drill does not run on an open network"
        )


def allow_list(
    wants: Wants, resolver: Optional[Resolver] = None
) -> Tuple[List[str], List[str], Dict[str, Any]]:
    """``(allow, dns, report)``: ``PORT=ADDR,...`` and ``PORT=NAME,...``
    groups; refused when a destination the drill cannot do without has no
    address."""
    resolver = resolver or resolve
    addrs: Dict[int, set] = {}
    names: Dict[int, set] = {}
    report: Dict[str, Any] = {}
    for purpose, dests in wants.items():
        entries = _resolve_dests(dests, resolver, addrs, names)
        report[purpose] = entries
        _require_resolved(purpose, entries)
    if len(addrs) > MAX_PORTS or any(len(v) > MAX_ADDRESSES for v in addrs.values()):
        raise DrillNetRefused("The drill would need more destinations than its "
                              "allow-list can hold")  # fmt: skip
    return _groups(addrs), _groups(names), report


def dns_mode(hypervisor: Optional[models.Host], kind: str = "kvm") -> str:
    """``nftset`` when the hypervisor's dnsmasq can fill the sets itself --
    KVM's nftables only: pf (bhyve, vmm) is always re-resolved."""
    if kind != "kvm":
        return RERESOLVE
    try:
        caps = json.loads(hypervisor.virtualization_capabilities or "{}")
    except (AttributeError, TypeError, ValueError):
        caps = {}
    kvm = caps.get("kvm") if isinstance(caps, dict) else None
    return NFTSET if isinstance(kvm, dict) and kvm.get("dnsmasq_nftset") else RERESOLVE


def new_addresses(dns: List[str], applied: List[str], resolver: Optional[Resolver] = None
                  ) -> List[str]:  # fmt: skip
    """``PORT=ADDR,...`` groups of what the drill's names resolve to now and
    were not allowed yet (re-resolve mode)."""
    resolver = resolver or resolve
    have = {(int(g.split("=", 1)[0]), a) for g in applied for a in g.split("=", 1)[1].split(",")
            if a}  # fmt: skip
    fresh: Dict[int, set] = {}
    for group in dns:
        port_text, names = group.split("=", 1)
        port = int(port_text)
        for name in filter(None, names.split(",")):
            try:
                found = resolver(name, port)
            except OSError:
                continue
            fresh.setdefault(port, set()).update(
                a for a in found if (port, a) not in have
            )
    return _groups({port: values for port, values in fresh.items() if values})


def merge(applied: List[str], more: List[str]) -> List[str]:
    by_port: Dict[int, set] = {}
    for group in applied + more:
        port_text, values = group.split("=", 1)
        by_port.setdefault(int(port_text), set()).update(
            filter(None, values.split(","))
        )
    return _groups(by_port)


def record(run: models.BackupRun, allow: List[str], dns: List[str], mode: str,
           report: Dict[str, Any]) -> None:  # fmt: skip
    """What the drill's network let through, in the clone run's history."""
    try:
        result = json.loads(run.result) if run.result else {}
    except ValueError:
        result = {}
    if not isinstance(result, dict):
        result = {}
    result["drill_network"] = {"allowed": allow, "names": dns, "dns_mode": mode,
                               "resolved": report}  # fmt: skip
    run.result = json.dumps(result)
