# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Where the first-boot snippets get their agent-install commands (28.27).

The snippets an admin pastes into an image (cloud-init, a Windows first-logon
script, a plain shell script) must install the agent exactly the way the
server's own provisioning does.  There is no third copy of those commands
here; this module only READS the two sources the server already has, in the
order the child-host code already uses (``child_host_virtualization.
_parse_agent_install_commands``):

1. A loaded Pro+ engine's canonical dispatch table (``agent_install.pxi``,
   shared by the provisioning, virtualization and container engines), with
   the site's private mirrors (Settings -> Air-Gap & Mirroring) applied by the
   engine itself.
2. Without an engine (Community), the ``child_host_distribution`` rows the
   migrations keep aligned with that table -- the same fallback child hosts
   use on an OSS-only server.

What lives here is only what neither source has: which ``/etc/os-release``
ids map to which recipe, how each OS starts the agent once installed, and the
two installers a script running as root on first boot can use on Windows and
macOS (the tables' winget and Homebrew recipes are interactive-user tools:
Homebrew refuses to run as root, and winget is not on a fresh Windows image's
SYSTEM path).  Those two fetch the signed release artifact from the same
repository the BSD recipes use and check its published SHA-256.
"""

import json
import logging
from typing import Dict, List, Tuple

logger = logging.getLogger(__name__)

# Recipe keys, in the order the generated dispatcher tests them.  These are
# the dispatch table's own keys (``_AGENT_INSTALL``); the engine is asked for
# each by name.  ``arch`` is left out on purpose: its recipe builds from the
# AUR with ``yay``, which no stock image carries and which refuses to run as
# root -- a first-boot script would only fail.
LINUX_FAMILIES: Tuple[str, ...] = (
    "ubuntu",
    "debian",
    "fedora",
    "rhel",
    "rocky",
    "alma",
    "oracle",
    "centos",
    "amazon",
    "opensuse-leap",
    "sles",
    "alpine",
)
BSD_FAMILIES: Tuple[str, ...] = ("freebsd", "openbsd", "netbsd")

# ``/etc/os-release`` ``ID`` (and ``ID_LIKE`` word) -> recipe key.
OS_RELEASE_IDS: Dict[str, str] = {
    "ubuntu": "ubuntu",
    "debian": "debian",
    "fedora": "fedora",
    "rhel": "rhel",
    "rocky": "rocky",
    "almalinux": "alma",
    "ol": "oracle",
    "centos": "centos",
    "amzn": "amazon",
    "opensuse-leap": "opensuse-leap",
    "sles": "sles",
    "alpine": "alpine",
}

# ``uname -s`` -> recipe key, for the non-Linux systems the shell script serves.
UNAME_FAMILIES: Dict[str, str] = {
    "FreeBSD": "freebsd",
    "OpenBSD": "openbsd",
    "NetBSD": "netbsd",
    "Darwin": "macos",
}

# The zypper recipes carry ``$VERSION`` (the engine substitutes it).  On the
# host it comes from os-release: Leap's full VERSION_ID, SLES's major release.
VERSION_FROM_OS_RELEASE: Dict[str, str] = {
    "opensuse-leap": "${VERSION_ID}",
    "sles": "${VERSION_ID%%.*}",
}

# Enable and (re)start the agent once installed.  The service names are the
# ones each package installs: the systemd unit and OpenRC script are
# ``sysmanage-agent``; the BSD rc.d scripts are ``sysmanage_agent`` (rc.d
# names cannot contain a hyphen); the macOS LaunchDaemon is
# ``com.sysmanage.agent``.  ``restart`` rather than ``start`` so a recipe that
# already started it is harmless.
SERVICE_COMMANDS: Dict[str, List[str]] = {
    "systemd": [
        "systemctl enable sysmanage-agent",
        "systemctl restart sysmanage-agent",
    ],
    "openrc": [
        "rc-update add sysmanage-agent default",
        "rc-service sysmanage-agent restart",
    ],
    "freebsd": [
        "sysrc sysmanage_agent_enable=YES",
        "service sysmanage_agent restart",
    ],
    "openbsd": [
        "rcctl enable sysmanage_agent",
        "rcctl restart sysmanage_agent",
    ],
    "netbsd": [
        "grep -q '^sysmanage_agent=' /etc/rc.conf || "
        "echo sysmanage_agent=YES >> /etc/rc.conf",
        "/etc/rc.d/sysmanage_agent restart",
    ],
    "macos": [
        "launchctl kickstart -k system/com.sysmanage.agent",
    ],
}

_INIT_BY_FAMILY: Dict[str, str] = {
    "alpine": "openrc",
    "freebsd": "freebsd",
    "openbsd": "openbsd",
    "netbsd": "netbsd",
    "macos": "macos",
}

# Where the release artifacts the Windows and macOS installers fetch live.
# The same origin, layout and ``latest.txt`` pointer the BSD recipes read.
ARTIFACT_REPOSITORY = "https://repo.sysmanage.org/agent"
WINDOWS_MSI_BASE = f"{ARTIFACT_REPOSITORY}/windows"

# macOS: the .pkg plus its published SHA-256 (``<hash>  <file>``).  The
# .pkg is not signed or notarized yet (no Apple Developer ID; 28.6), so the
# same-origin SHA-256 is the only check -- installer -pkg runs as root and
# does not ask for a signature.
MACOS_INSTALL: List[str] = [
    "set -eu; cd /tmp; "
    f'V=$(curl -fsSL "{ARTIFACT_REPOSITORY}/mac/latest.txt"); '
    'F="sysmanage-agent-$V-macos.pkg"; '
    f'B="{ARTIFACT_REPOSITORY}/mac/packages/$V"; '
    'curl -fsSLo "$F" "$B/$F"; curl -fsSLo "$F.sha256" "$B/$F.sha256"; '
    'read -r E _ < "$F.sha256"; '
    '[ "$E" = "$(shasum -a 256 "$F" | cut -d " " -f 1)" ] || '
    "{ echo sysmanage-agent: checksum mismatch >&2; exit 1; }; "
    'installer -pkg "./$F" -target /; rm -f "$F" "$F.sha256"'
]

# Engines that carry the canonical table, most specific first.
_RECIPE_ENGINES = ("provisioning_engine", "virtualization_engine", "container_engine")

# Child types whose rows describe a whole machine (not a WSL distro or a
# container), most representative first.
_ROW_CHILD_TYPES = ("kvm", "vmm", "bhyve", "lxd")

# distribution_name needle -> recipe key, for the database fallback.
_ROW_NAME_NEEDLES: Tuple[Tuple[str, str], ...] = (
    ("opensuse", "opensuse-leap"),
    ("suse linux enterprise", "sles"),
    ("sles", "sles"),
    ("red hat", "rhel"),
    ("rhel", "rhel"),
    ("rocky", "rocky"),
    ("alma", "alma"),
    ("oracle", "oracle"),
    ("centos", "centos"),
    ("amazon", "amazon"),
    ("ubuntu", "ubuntu"),
    ("debian", "debian"),
    ("fedora", "fedora"),
    ("alpine", "alpine"),
    ("freebsd", "freebsd"),
    ("openbsd", "openbsd"),
    ("netbsd", "netbsd"),
)


def service_commands(family: str) -> List[str]:
    """Enable + restart commands for ``family`` (systemd unless listed)."""
    return list(SERVICE_COMMANDS[_INIT_BY_FAMILY.get(family, "systemd")])


def _recipe_engine(module_loader):
    """The first loaded engine exposing the canonical dispatch table."""
    for code in _RECIPE_ENGINES:
        engine = module_loader.get_module(code)
        if engine is not None and hasattr(engine, "get_agent_install_commands"):
            return engine
    return None


def _engine_mirrors(engine, session, models) -> dict:
    """The site's ``{channel: url}`` private mirrors, read by the engine (which
    validates each URL and logs any row it skips)."""
    loader = getattr(engine, "load_agent_channel_mirrors", None)
    if loader is None or session is None:
        return {}
    try:
        return loader(session, models, logger) or {}
    except Exception:  # pylint: disable=broad-exception-caught
        logger.warning(
            "first-boot snippets: could not read the agent private mirrors; "
            "the snippets install from the public channels",
            exc_info=True,
        )
        return {}


def _engine_recipes(engine, mirrors: dict) -> Dict[str, List[str]]:
    out = {}
    for family in LINUX_FAMILIES + BSD_FAMILIES:
        try:
            cmds = engine.get_agent_install_commands(
                family, VERSION_FROM_OS_RELEASE.get(family, ""), mirrors=mirrors
            )
        except ValueError as exc:
            # A mirror the engine refuses to render: leave the family out and
            # say why, rather than emit an upstream recipe the site cannot reach.
            logger.warning("first-boot snippets: %s: %s", family, exc)
            continue
        if cmds:
            out[family] = list(cmds)
    return out


def _row_family(name: str) -> str:
    lower = (name or "").lower()
    for needle, family in _ROW_NAME_NEEDLES:
        if needle in lower:
            return family
    return ""


def _version_key(version: str) -> Tuple[int, ...]:
    parts = []
    for piece in (version or "").replace("-", ".").split("."):
        parts.append(int(piece) if piece.isdigit() else 0)
    return tuple(parts)


def _row_commands(row) -> List[str]:
    raw = row.agent_install_commands
    if isinstance(raw, list):
        return [str(c) for c in raw]
    try:
        cmds = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return [str(c) for c in cmds] if isinstance(cmds, list) else []


def _best_rows(rows) -> Dict[str, object]:
    """One row per family: the preferred child type, then the newest release."""
    best: Dict[str, object] = {}
    for row in rows:
        family = _row_family(row.distribution_name)
        if not family or row.child_type not in _ROW_CHILD_TYPES:
            continue
        rank = (
            -_ROW_CHILD_TYPES.index(row.child_type),
            _version_key(row.distribution_version),
        )
        current = best.get(family)
        if current is None or rank > current[0]:
            best[family] = (rank, row)
    return {family: pair[1] for family, pair in best.items()}


def _database_recipes(session, models) -> Dict[str, List[str]]:
    model = getattr(models, "ChildHostDistribution", None)
    if model is None or session is None:
        return {}
    rows = session.query(model).filter(model.is_active.is_(True)).all()
    out = {}
    for family, row in _best_rows(rows).items():
        version = VERSION_FROM_OS_RELEASE.get(family)
        cmds = _row_commands(row)
        if version:
            cmds = [c.replace("$VERSION", version) for c in cmds]
        if cmds:
            out[family] = cmds
    return out


def load_recipes(
    module_loader, session=None, models=None
) -> Tuple[Dict[str, List[str]], str, dict]:
    """``({family: install commands}, source, mirrors)``.

    ``source`` is ``"engine"`` (the canonical table, mirrors applied) or
    ``"database"`` (the child-host rows, Community).  ``macos`` is always
    :data:`MACOS_INSTALL`: the table's Homebrew recipe (mirrored or not) cannot
    run as root, which is how a first-boot script runs.
    """
    engine = _recipe_engine(module_loader)
    mirrors: dict = {}
    if engine is not None:
        mirrors = _engine_mirrors(engine, session, models)
        recipes, source = _engine_recipes(engine, mirrors), "engine"
    else:
        recipes, source = _database_recipes(session, models), "database"
    recipes["macos"] = list(MACOS_INSTALL)
    return recipes, source, mirrors
