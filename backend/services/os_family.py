# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""One answer to "what OS is this host?" -- the resolver every consumer shares.

WHY THIS EXISTS
---------------
The agent names its OS in several shapes (ROADMAP 28.16, docs/parity-audit-
server.md section 0):

* ``platform`` -- "Linux", "macOS", "Windows", "FreeBSD", "OpenBSD", "NetBSD"
  (older agents and some tests: "Darwin").
* Linux ``platform_release`` -- os-release NAME with a trailing " Linux" cut
  off, plus VERSION_ID: "Red Hat Enterprise 9.4", "Rocky 9.5", "Amazon 2023",
  "SLES 15.6", "Debian GNU/Linux 12".  Arch has no VERSION_ID, so its release
  is the kernel string ("6.12.1-arch1-1").
* ``os_details`` (the agent's ``os_info``, stored as JSON) -- the UNSTRIPPED
  NAME as ``distribution`` ("Rocky Linux", "Arch Linux"), VERSION_ID as
  ``distribution_version`` and VERSION_CODENAME.  An agent that also sends
  os-release ID / ID_LIKE (``distribution_id`` / ``distribution_id_like``)
  is resolved from those first: they are the only fields os-release defines
  for machines to read.

About ten substring tables used to turn those strings into a family, and
they disagreed ("rhel" never matches "red hat", "SUSE" never "SLES").  This
module is the single table; everything else asks it.

HOW TO CALL IT
--------------
``resolve(fields)`` is a pure function over a small mapping -- ``platform``,
``platform_release`` and ``os_details`` (a dict or its JSON text) -- so a
plan builder's ``host_info`` dict, an ORM ``Host`` (through ``os_family``)
or a Pro+ engine's own host dict all work, with no database and no imports
beyond the standard library.  ``os_family(host)`` reads those attributes off
any object.  ``view(...)`` is the JSON shape the host API returns.
"""

import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Tuple

# Families.  Derivatives resolve to their parent (Mint -> ubuntu, Rocky ->
# rhel, Manjaro -> arch); ``distro`` keeps the exact one.
DEBIAN = "debian"
UBUNTU = "ubuntu"
RHEL = "rhel"
FEDORA = "fedora"
AMAZON = "amazon"
SUSE = "suse"
ALPINE = "alpine"
ARCH = "arch"
FREEBSD = "freebsd"
OPENBSD = "openbsd"
NETBSD = "netbsd"
MACOS = "macos"
WINDOWS = "windows"
UNKNOWN = "unknown"

LINUX_FAMILIES = (DEBIAN, UBUNTU, RHEL, FEDORA, AMAZON, SUSE, ALPINE, ARCH)
BSD_FAMILIES = (FREEBSD, OPENBSD, NETBSD)

_AMAZON_LINUX = "Amazon Linux"
_ALPINE_LINUX = "Alpine Linux"
_ARCH_LINUX = "Arch Linux"

# os-release ID -> (family, display name).  Keys are lowercase IDs as
# os-release(5) defines them.
_BY_ID: Dict[str, Tuple[str, str]] = {
    "ubuntu": (UBUNTU, "Ubuntu"),
    "linuxmint": (UBUNTU, "Linux Mint"),
    "pop": (UBUNTU, "Pop!_OS"),
    "elementary": (UBUNTU, "elementary OS"),
    "zorin": (UBUNTU, "Zorin OS"),
    "neon": (UBUNTU, "KDE neon"),
    "debian": (DEBIAN, "Debian"),
    "raspbian": (DEBIAN, "Raspbian"),
    "kali": (DEBIAN, "Kali"),
    "devuan": (DEBIAN, "Devuan"),
    "rhel": (RHEL, "RHEL"),
    "rocky": (RHEL, "Rocky Linux"),
    "almalinux": (RHEL, "AlmaLinux"),
    "ol": (RHEL, "Oracle Linux"),
    "centos": (RHEL, "CentOS Stream"),
    "fedora": (FEDORA, "Fedora"),
    "amzn": (AMAZON, _AMAZON_LINUX),
    "opensuse-leap": (SUSE, "openSUSE Leap"),
    "opensuse-tumbleweed": (SUSE, "openSUSE Tumbleweed"),
    "opensuse-slowroll": (SUSE, "openSUSE Slowroll"),
    "opensuse": (SUSE, "openSUSE"),
    "sles": (SUSE, "SLES"),
    "sled": (SUSE, "SLED"),
    "sles_sap": (SUSE, "SLES"),
    "sl-micro": (SUSE, "SL Micro"),
    "alpine": (ALPINE, _ALPINE_LINUX),
    "arch": (ARCH, _ARCH_LINUX),
    "archarm": (ARCH, "Arch Linux ARM"),
    "manjaro": (ARCH, "Manjaro"),
    "endeavouros": (ARCH, "EndeavourOS"),
    "cachyos": (ARCH, "CachyOS"),
}

# ID_LIKE word -> family, for an ID this table does not know.  Order matters:
# "rhel centos fedora" must land on rhel, "ubuntu debian" on ubuntu.
_BY_ID_LIKE: Tuple[Tuple[str, str], ...] = (
    ("ubuntu", UBUNTU),
    ("debian", DEBIAN),
    ("rhel", RHEL),
    ("centos", RHEL),
    ("suse", SUSE),
    ("opensuse", SUSE),
    ("arch", ARCH),
    ("alpine", ALPINE),
    ("fedora", FEDORA),
)

# A NAME (os_details "distribution", or the name part of platform_release,
# lowercased, " linux" suffix removed) -> os-release ID.  Longest match
# first, so "opensuse leap" is tried before "opensuse".
_BY_NAME: Tuple[Tuple[str, str], ...] = (
    ("red hat enterprise", "rhel"),
    ("rhel", "rhel"),
    ("rocky", "rocky"),
    ("almalinux", "almalinux"),
    ("alma", "almalinux"),
    ("oracle", "ol"),
    ("centos", "centos"),
    ("fedora", "fedora"),
    ("amazon", "amzn"),
    ("opensuse leap", "opensuse-leap"),
    ("opensuse tumbleweed", "opensuse-tumbleweed"),
    ("opensuse slowroll", "opensuse-slowroll"),
    ("opensuse", "opensuse"),
    ("suse linux enterprise desktop", "sled"),
    ("suse linux enterprise", "sles"),
    ("sles", "sles"),
    ("sled", "sled"),
    ("sl micro", "sl-micro"),
    ("alpine", "alpine"),
    ("arch linux arm", "archarm"),
    ("arch", "arch"),
    ("manjaro", "manjaro"),
    ("endeavouros", "endeavouros"),
    ("cachyos", "cachyos"),
    ("linux mint", "linuxmint"),
    ("mint", "linuxmint"),
    ("pop!_os", "pop"),
    ("elementary", "elementary"),
    ("zorin", "zorin"),
    ("kde neon", "neon"),
    ("ubuntu", "ubuntu"),
    ("raspbian", "raspbian"),
    ("kali", "kali"),
    ("devuan", "devuan"),
    ("debian", "debian"),
)

# platform (lowercased) -> family, for everything that is not Linux.
_BY_PLATFORM = {
    "freebsd": FREEBSD,
    "openbsd": OPENBSD,
    "netbsd": NETBSD,
    "macos": MACOS,
    "darwin": MACOS,
    "mac os x": MACOS,
    "windows": WINDOWS,
}

_PACKAGE_MANAGER = {
    DEBIAN: "apt",
    UBUNTU: "apt",
    RHEL: "dnf",
    FEDORA: "dnf",
    AMAZON: "dnf",
    SUSE: "zypper",
    ALPINE: "apk",
    ARCH: "pacman",
    FREEBSD: "pkg",
    OPENBSD: "pkg_add",
    NETBSD: "pkgin",
    MACOS: "brew",
    WINDOWS: "winget",
}

_INIT_SYSTEM = {
    ALPINE: "openrc",
    FREEBSD: "rc",
    OPENBSD: "rc",
    NETBSD: "rc",
    MACOS: "launchd",
    WINDOWS: "scm",
}

# The names a per-OS settings row may carry for a host (antivirus defaults,
# default repositories, enabled package managers), most specific first.
# Every spelling the seed data, the settings pages or older releases used is
# listed, so a row an admin already saved keeps matching.
_SETTINGS_KEYS: Dict[str, Tuple[str, ...]] = {
    "rhel": ("RHEL", "Red Hat Enterprise Linux", "Red Hat", "Red"),
    "rocky": ("Rocky Linux", "Rocky"),
    "almalinux": ("AlmaLinux", "Alma"),
    "ol": ("Oracle Linux", "Oracle"),
    "centos": ("CentOS Stream", "CentOS"),
    "amzn": (_AMAZON_LINUX, "AmazonLinux", "Amazon"),
    "opensuse-leap": ("openSUSE Leap", "openSUSE"),
    "opensuse-tumbleweed": ("openSUSE Tumbleweed", "openSUSE"),
    "opensuse": ("openSUSE",),
    "sles": ("SLES", "SUSE"),
    "alpine": (_ALPINE_LINUX, "Alpine"),
    "arch": (_ARCH_LINUX, "Arch"),
    "manjaro": ("Manjaro", "Arch"),
    "linuxmint": ("Linux Mint", "Mint", "Ubuntu"),
    "pop": ("Pop!_OS", "Ubuntu"),
}

_FAMILY_NAMES = {
    DEBIAN: "Debian",
    UBUNTU: "Ubuntu",
    RHEL: "RHEL",
    FEDORA: "Fedora",
    AMAZON: _AMAZON_LINUX,
    SUSE: "SUSE",
    ALPINE: _ALPINE_LINUX,
    ARCH: _ARCH_LINUX,
    FREEBSD: "FreeBSD",
    OPENBSD: "OpenBSD",
    NETBSD: "NetBSD",
    MACOS: "macOS",
    WINDOWS: "Windows",
}

_KERNEL_RELEASE = re.compile(r"^\d+\.\d+(\.\d+)?[-+]")
_VERSION_WORD = re.compile(r"\d[\w.\-]*")


@dataclass(frozen=True)
class OsIdentity:
    """What a host runs, resolved once.

    ``family`` is one of the module constants; ``distro`` is the os-release ID
    style name of the exact distribution ("rocky", "amzn", "opensuse-leap")
    or the family for non-Linux platforms; ``version`` is VERSION_ID or the
    platform's own release number (may be ""); ``package_manager`` and
    ``init_system`` are the platform defaults; ``name`` is for display.
    """

    family: str
    distro: str
    version: str
    package_manager: Optional[str]
    init_system: Optional[str]
    name: str
    settings_keys: List[str] = field(default_factory=list)

    @property
    def is_linux(self) -> bool:
        """True for every Linux family (not for an unknown Linux)."""
        return self.family in LINUX_FAMILIES

    @property
    def is_bsd(self) -> bool:
        """True on FreeBSD, OpenBSD and NetBSD."""
        return self.family in BSD_FAMILIES

    @property
    def major(self) -> Optional[int]:
        """The leading number of ``version`` ("9.4" -> 9), or None."""
        match = re.match(r"^(\d+)", self.version or "")
        return int(match.group(1)) if match else None


def details_of(raw: Any) -> Dict[str, Any]:
    """``os_details`` as a dict, whether it arrives as JSON text or a dict."""
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, (str, bytes)) and raw:
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError, RecursionError):
            # RecursionError: an agent's JSON nested deeper than the decoder
            # goes (fuzz, ROADMAP 28.7) -- it raised out of every reader.
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _clean_name(name: str) -> str:
    """Lowercase, drop a trailing " linux" and "gnu/linux" noise."""
    text = (name or "").strip().lower().replace("gnu/linux", "")
    text = text.strip()
    # A trailing " linux" word; endswith, not a regex, keeps it linear.
    if text.endswith("linux") and text[-6:-5].isspace():
        text = text[:-5].rstrip()
    return re.sub(r"\s+", " ", text).strip()


def _id_from_name(name: str) -> Optional[str]:
    """The os-release ID a NAME (or a release string's name part) means."""
    text = _clean_name(name)
    if not text:
        return None
    for needle, distro_id in _BY_NAME:
        if text == needle or text.startswith(needle + " ") or needle in text:
            return distro_id
    return None


def _from_id(distro_id: str, id_like: str) -> Optional[Tuple[str, str, str]]:
    """``(family, distro, name)`` from os-release ID / ID_LIKE, or None."""
    key = (distro_id or "").strip().lower()
    if key in _BY_ID:
        family, name = _BY_ID[key]
        return family, key, name
    words = (id_like or "").lower().split()
    for word, family in _BY_ID_LIKE:
        if word in words:
            return family, key or family, key or family
    return None


def _split_trailing_version(release: str) -> Tuple[str, str]:
    """``("Name", "1.2")`` from "Name 1.2"; ``(release, "")`` with no version.

    The version is the last whitespace-separated word when it starts with a
    digit.  Scanned by hand: a regex anchored at the end backtracks
    quadratically on a long run of spaces in a host-reported string.
    """
    text = release or ""
    end = len(text)
    start = end
    while start > 0 and not text[start - 1].isspace():
        start -= 1
    word = text[start:end]
    if start == 0 or not word or not _VERSION_WORD.fullmatch(word):
        return text, ""
    return text[:start].rstrip(), word


def _release_version(release: str) -> str:
    """The trailing version of a "Name 1.2" release string ("" if none)."""
    return _split_trailing_version(release)[1]


def _guessed_distro_id(details: Dict[str, Any], release: str) -> Optional[str]:
    """A distro ID from the distribution name or release string, or None."""
    distro_id = _id_from_name(str(details.get("distribution") or ""))
    if distro_id is None and release and not _KERNEL_RELEASE.match(release):
        distro_id = _id_from_name(_split_trailing_version(release)[0])
    if distro_id is None and _KERNEL_RELEASE.match(release or ""):
        # Arch without os_details: "6.12.1-arch1-1" is all there is.
        distro_id = "arch" if "-arch" in release.lower() else None
    return distro_id


def _linux(details: Dict[str, Any], release: str) -> Tuple[str, str, str, str]:
    """``(family, distro, version, name)`` for a Linux host."""
    version = str(details.get("distribution_version") or "")
    found = _from_id(
        str(details.get("distribution_id") or details.get("id") or ""),
        str(details.get("distribution_id_like") or details.get("id_like") or ""),
    )
    if found is None:
        found = _from_id(_guessed_distro_id(details, release) or "", "")
    if found is None:
        return UNKNOWN, "linux", version, str(details.get("distribution") or "Linux")
    if not version and not _KERNEL_RELEASE.match(release or ""):
        version = _release_version(release)
    return found[0], found[1], version, found[2]


def _platform_version(family: str, release: str, details: Dict[str, Any]) -> str:
    """The version number of a non-Linux host."""
    if family == MACOS:
        mac = str(details.get("mac_version") or "")
        return mac or _release_version(release) or release
    if family == FREEBSD:
        # "14.2-RELEASE-p1" -> "14.2"
        return re.split(r"-", release or "", maxsplit=1)[0]
    return release or ""


def _settings_keys(family: str, distro: str, name: str, platform: str) -> List[str]:
    """Candidate per-OS settings names, most specific first, each once."""
    keys: List[str] = list(_SETTINGS_KEYS.get(distro, ()))
    keys.append(name)
    keys.append(_FAMILY_NAMES.get(family, ""))
    if family == MACOS:
        keys.append("Darwin")
    if family in LINUX_FAMILIES or (family == UNKNOWN and platform == "linux"):
        keys.append("Linux")
    if platform:
        keys.append(_canonical_platform(platform))
    out: List[str] = []
    for key in keys:
        if key and key not in out:
            out.append(key)
    return out


def _canonical_platform(platform: str) -> str:
    return {
        "linux": "Linux",
        "macos": "macOS",
        "darwin": "macOS",
        "windows": "Windows",
        "freebsd": "FreeBSD",
        "openbsd": "OpenBSD",
        "netbsd": "NetBSD",
    }.get(platform, platform)


def _legacy_platform(
    fields: Mapping[str, Any], release: str
) -> Tuple[str, str, str, str]:
    """Older rows carry the distro as the platform ("Ubuntu" / "22.04")."""
    raw = str(fields.get("platform") or "")
    found = _from_id(_id_from_name(raw) or "", "")
    if found is None:
        return UNKNOWN, raw.strip().lower(), "", raw
    version = release if release[:1].isdigit() else _release_version(release)
    return found[0], found[1], version, found[2]


def resolve(fields: Mapping[str, Any]) -> OsIdentity:
    """Resolve ``platform`` / ``platform_release`` / ``os_details`` to an OS.

    Pure: reads only the mapping.  ``os_details`` may be the stored JSON text
    or a dict.  A mapping with no ``platform`` but a Linux distribution in
    ``os_details`` or ``platform_release`` is treated as Linux (older rows).
    """
    platform = str(fields.get("platform") or "").strip().lower()
    release = str(fields.get("platform_release") or "").strip()
    details = details_of(fields.get("os_details"))

    family = _BY_PLATFORM.get(platform)
    if family is None:
        family, distro, version, name = _linux(details, release)
        if family == UNKNOWN and platform != "linux":
            family, distro, version, name = _legacy_platform(fields, release)
    else:
        distro = family
        version = _platform_version(family, release, details)
        name = _canonical_platform(platform)
    return OsIdentity(
        family=family,
        distro=distro,
        version=version,
        package_manager=_package_manager(family, version),
        init_system=_INIT_SYSTEM.get(family, "systemd" if family != UNKNOWN else None),
        name=name,
        settings_keys=_settings_keys(family, distro, name, platform),
    )


def _package_manager(family: str, version: str) -> Optional[str]:
    """The family's package manager; EL7 and Amazon Linux 2 still use yum."""
    manager = _PACKAGE_MANAGER.get(family)
    if manager == "dnf" and family in (RHEL, AMAZON):
        match = re.match(r"^(\d+)", version or "")
        major = int(match.group(1)) if match else None
        if major is not None and (major < 8 if family == RHEL else major == 2):
            return "yum"
    return manager


def from_name(name: str, version: str = "") -> OsIdentity:
    """Resolve a bare OS name ("rocky", "Debian GNU/Linux", "FreeBSD").

    For labels that are not a host -- a mirror's distribution, a catalog
    report's os_name -- so they are named by the same table as hosts.
    """
    text = (name or "").strip()
    if text.lower() in _BY_PLATFORM:
        return resolve({"platform": text, "platform_release": version})
    return resolve(
        {
            "platform": "Linux",
            "os_details": {
                "distribution": text,
                "distribution_version": version,
                "distribution_id": text.lower() if text.lower() in _BY_ID else "",
            },
        }
    )


def host_fields(host: Any) -> Dict[str, Any]:
    """The three resolver inputs read off an ORM row or any object."""
    return {
        "platform": getattr(host, "platform", None),
        "platform_release": getattr(host, "platform_release", None),
        "os_details": getattr(host, "os_details", None),
    }


def os_family(host: Any) -> OsIdentity:
    """Resolve a host row (or any object with the three attributes)."""
    if isinstance(host, Mapping):
        return resolve(host)
    return resolve(host_fields(host))


def view(host: Any) -> Dict[str, Any]:
    """The host API's ``os_family`` object (the frontend reads this)."""
    identity = os_family(host)
    data = asdict(identity)
    data["is_linux"] = identity.is_linux
    data["is_bsd"] = identity.is_bsd
    return data


def names(identity: OsIdentity) -> List[str]:
    """The settings names that mean exactly this distribution (or platform).

    Unlike ``settings_keys`` this stops before the family and platform
    fallbacks, so a row saved for "RHEL" is broadcast to RHEL hosts and not
    to every Rocky, Alma and Oracle host as well.
    """
    out = list(_SETTINGS_KEYS.get(identity.distro, ()))
    if identity.name and identity.name not in out:
        out.append(identity.name)
    return out


def matches_name(identity: OsIdentity, os_name: str) -> bool:
    """Does a per-OS settings name (case-insensitive) mean this host's OS?"""
    wanted = (os_name or "").strip().lower()
    return bool(wanted) and wanted in (n.lower() for n in names(identity))


def first_setting(identity: OsIdentity, rows: Mapping[str, Any]) -> Any:
    """The first value in ``rows`` (keyed by settings name) that applies.

    Used by every per-OS settings table so "RHEL" saved on the settings page
    matches a host reporting "Red Hat Enterprise 9.4".  Matching is exact
    first, then case-insensitive.
    """
    for key in identity.settings_keys:
        if key in rows:
            return rows[key]
    lowered = {str(k).lower(): v for k, v in rows.items()}
    for key in identity.settings_keys:
        if key.lower() in lowered:
            return lowered[key.lower()]
    return None
