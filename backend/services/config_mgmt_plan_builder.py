# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Deployment plans for the Phase 20.1 config-management prerequisite.

WHAT THIS IS FOR
----------------
20.1 executes desired state PULL-style: the server ships a profile down the
existing WebSocket and the agent applies it locally.  That needs an executor
present on the host, and which executor depends on the platform:

  * POSIX  -> ``ansible-core``, invoked as ``ansible-playbook`` with
              ``connection: local``.
  * Windows -> DSC v3 (``dsc.exe``), because ansible-core declares
              ``Operating System :: POSIX`` and Windows is a managed node, never
              a control node.

This module builds the plan that installs the POSIX half.  **Windows needs no
plan at all** -- ``dsc.exe`` is vendored with the agent (decided 2026-08-26), so
a Windows host is ready the moment the agent is, and the UI shows it satisfied
rather than offering a button that does nothing.

PACKAGE NAMES ARE MEASURED, NOT GUESSED
---------------------------------------
Every name below came from running ``scripts/probe-ansible-support.sh`` on a
real box.  That matters because guessing was wrong twice: ``py311-ansible-core``
does not exist on FreeBSD (the prefix tracks the default Python, currently
py312), and plain ``ansible`` on OpenBSD/NetBSD pulls the full ~14.x bundle
rather than core.  Verified 2026-08-26:

    Linux (apt)     ansible-core   2.20.1
    FreeBSD 14.4    py312-ansible-core  2.21.1   (also pinned -core218..221)
    OpenBSD 7.9     ansible-core   2.20.4
    NetBSD 10.1     ansible-core   2.21.0
    macOS 15        ansible (brew bundles core)  2.21.3

PRIVILEGE
---------
No packaging change was needed for any of this: the agent's sudoers already
grant the bare package manager on Linux/FreeBSD/NetBSD, and OpenBSD's doas
grants ``/usr/sbin/pkg_add``.  macOS needs no packaging change either -- the
agent runs as root there and its existing brew path already drops to the
Homebrew prefix owner, so this plan just uses that path.
"""

from typing import Any, Dict, List, Optional

from backend.services import config_mgmt_engines as engines
from backend.services import os_family

# A GLOB, not a package name: FreeBSD names the port for the Python it was
# built against (py311-ansible-core), so pinning one spells "works until the
# default Python moves".
_FREEBSD_ANSIBLE_PKG = "py3*-ansible-core"

# The floor the 20.1 executor targets.  Every platform we ship on packages
# 2.20+ today (measured, see module docstring), and 2.20 already requires
# Python >= 3.12 -- so the old-core/old-Python compatibility problem is a
# Linux-LTS concern rather than a cross-platform one.
MIN_ANSIBLE_CORE = "2.20"

# Windows ships its executor with the agent; nothing to install.
WINDOWS_EXECUTOR = "dsc"
POSIX_EXECUTOR = "ansible-core"


def _platform_kind(host_info: Dict[str, Any]) -> str:
    """Normalize the host's platform into the buckets this module branches on."""
    platform = (host_info.get("platform") or "").strip().lower()
    if platform.startswith("win"):
        return "windows"
    if platform in ("darwin", "macos", "mac os x"):
        return "darwin"
    if platform in ("freebsd", "openbsd", "netbsd"):
        return platform
    return "linux"


_ANSIBLE_FAMILIES = ("apt", "dnf", "zypper", "apk", "pacman")


def _linux_distro_family(host_info: Dict[str, Any]) -> str:
    """Map a distro to its package manager family, through the shared resolver.

    Red Hat proper, Oracle, Amazon Linux and Arch used to come back "" here
    because the substring table missed "red hat enterprise", "oracle linux
    server", "amazon" and Arch's kernel-string release (ROADMAP 28.16 G9).
    Unknown Linux (and EL7 / Amazon Linux 2, where ansible-core is not
    packaged for yum) still returns "": the caller then reports
    "unsupported" rather than firing a package manager that is not there.
    """
    identity = os_family.resolve(
        {
            "platform": "Linux",
            "platform_release": host_info.get("platform_release")
            or host_info.get("distribution")
            or host_info.get("os_name")
            or "",
            "os_details": host_info.get("os_details"),
        }
    )
    manager = identity.package_manager or ""
    return manager if manager in _ANSIBLE_FAMILIES else ""


def platform_kind(host_info: Dict[str, Any]) -> str:
    """Public form of the platform bucket.

    Exposed because the per-engine evaluator needs the same normalization and
    reaching into another module's private helper is how two copies of the
    rules start disagreeing.
    """
    return _platform_kind(host_info)


def linux_distro_family(host_info: Dict[str, Any]) -> str:
    """Public form of the package-manager family (empty when undeterminable)."""
    return _linux_distro_family(host_info)


def executor_for(host_info: Dict[str, Any]) -> str:
    """Which executor this host's config-management path uses."""
    return (
        WINDOWS_EXECUTOR if _platform_kind(host_info) == "windows" else POSIX_EXECUTOR
    )


def requires_install(host_info: Dict[str, Any]) -> bool:
    """True when this platform needs a prerequisite installed at all.

    Windows does not: ``dsc.exe`` is vendored with the agent, so offering an
    install button there would be offering a no-op.
    """
    return _platform_kind(host_info) != "windows"


# Salt is genuinely absent from Debian/Ubuntu's repositories, so unlike puppet
# and chef it cannot be a one-line package-matrix cell. The vendor's own method
# is a signed third-party repository, and these are the values measured on a
# real box 2026-08-28 (installed keyring fingerprint
# 1085 7FFD D3F9 1EAE 577A 21D6 64CB BC81 73D7 6B3F).
#
# The key is FETCHED at install time rather than embedded in this file. A
# pinned copy works until the vendor rotates and then fails on every host at
# once, with a signature error that reads like a compromised mirror; the repo
# it guards has to be reachable anyway, so a stale key buys nothing.
_SALT_APT_KEY_URL = (
    "https://packages.broadcom.com/artifactory/api/security/keypair"
    "/SaltProjectKey/public"
)
# ``.asc``, not ``.gpg``: the endpoint serves an ASCII-armored key and apt reads
# armored keyrings directly, so we avoid needing ``gpg --dearmor`` -- which is
# neither granted in the agent's sudoers nor guaranteed to be installed.
_SALT_APT_KEYRING = "/etc/apt/keyrings/salt-archive-keyring.asc"
_SALT_APT_SOURCES = "/etc/apt/sources.list.d/salt.list"
_SALT_APT_REPO = "https://packages.broadcom.com/artifactory/saltproject-deb"
# ``salt-call`` -- the masterless entry point the agent actually invokes --
# ships in salt-common. salt-minion would pull in a minion DAEMON we never run.
_SALT_APT_PACKAGE = "salt-common"


def _salt_apt_install_plan() -> Dict[str, Any]:
    """Bootstrap the Salt Project apt repository, then install salt-common.

    Deliberately NO shell. The agent's sudoers grants bare binaries and
    explicitly withholds ``sh`` ("sudo sh -c is arbitrary root execution"), so
    the vendor's documented ``curl … | gpg --dearmor`` pipeline cannot be used
    as-is. Every step here is one program run as a step of its own:
    ``mkdir`` and ``apt-get`` (granted), ``curl`` (run by the agent's root
    helper exactly as signed, 28.24), and the sources file written by the
    agent's file deployment.

    Phase ORDER matters and is fixed by the executor: files are deployed before
    commands run. That is why the sources file is a ``files`` entry while the
    package install is an ``apt-get`` COMMAND -- the ``packages`` phase runs
    FIRST, before the repository exists, so a package entry here would look for
    salt-common in the distro repos and fail.
    """
    return {
        "platform": "linux",
        "executor": engines.SALT,
        "files": [
            {
                "path": _SALT_APT_SOURCES,
                "content": (
                    f"deb [signed-by={_SALT_APT_KEYRING}] {_SALT_APT_REPO} stable main\n"
                ),
                "permissions": "0644",
            }
        ],
        "commands": [
            {
                "argv": ["mkdir", "-p", "/etc/apt/keyrings"],
                "sudo": True,
                "timeout": 60,
                "description": "create the apt keyring directory",
            },
            {
                # A failed fetch must NOT fall through to apt-get update: a
                # truncated keyring reports as a signature failure, which reads
                # like a hostile mirror rather than a network blip. Plan
                # commands stop on the first nonzero exit, and curl -f exits
                # nonzero on an HTTP error, so this is already the behavior --
                # do not add ignore_errors here.  HTTPS only, redirects too
                # (28.6): the key decides which packages apt trusts.
                "argv": [
                    "curl", "-fsSL", "--proto", "=https", "--proto-redir", "=https",
                    "-o", _SALT_APT_KEYRING, _SALT_APT_KEY_URL,
                ],  # fmt: skip
                "sudo": True,
                "timeout": 120,
                "description": "fetch the Salt Project signing key",
            },
            {
                "argv": ["apt-get", "update"],
                "sudo": True,
                "timeout": 600,
                "description": "refresh apt metadata for the Salt repository",
            },
            {
                "argv": ["apt-get", "install", "-y", _SALT_APT_PACKAGE],
                "sudo": True,
                "timeout": 900,
                "description": "install salt-common (provides salt-call)",
            },
        ],
    }


def build_engine_install_plan(
    engine: str, host_info: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    """Build the plan that installs a NAMED engine.

    ``build_install_plan`` below answers for ansible-core, which carries
    per-platform quirks measured on real boxes (FreeBSD's py3* glob, Homebrew's
    bundle name, macOS needing the agent's own brew path). The other engines
    have no such quirks yet -- only apt names, measured 2026-08-27 -- so they
    go through the package matrix.

    ``None`` means "we do not know how to install this here" and the caller
    must report that honestly rather than firing a package manager at a name
    that may not exist. Salt on Ubuntu is the live example: it is genuinely
    absent from the distro's repositories, so there is no plan to build.
    """
    name = (engine or "").strip().lower()
    if name in ("", engines.ANSIBLE):
        return build_install_plan(host_info)

    kind = _platform_kind(host_info)
    if kind == "windows":
        # Windows installs for these engines are MSI/choco affairs nobody has
        # measured yet; refusing beats guessing.
        return None

    family = _linux_distro_family(host_info) if kind == "linux" else kind
    if not family:
        return None

    # Salt on apt has no distro package at all; it needs its vendor repository
    # bootstrapped first, so it cannot go through the package matrix.
    if name == engines.SALT and family == "apt":
        return _salt_apt_install_plan()

    package = engines.package_for(name, family)
    if not package:
        return None

    return {
        "platform": kind,
        "executor": name,
        "packages": [{"manager": family, "name": package}],
    }


def build_install_plan(host_info: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Build the plan that installs the config-management executor.

    Returns ``None`` when the platform needs no install (Windows) or when we
    cannot determine how to install it (unknown Linux distro).  ``None`` is a
    deliberate signal to the caller to report an honest "not available here"
    rather than to dispatch a plan that will fail on the far end.
    """
    kind = _platform_kind(host_info)

    if kind == "windows":
        return None

    if kind == "freebsd":
        # The pkg name carries the DEFAULT PYTHON prefix (py312- today), which
        # moves when FreeBSD moves.  Pinning it is how the first draft of the
        # probe broke, so match with pkg's glob instead of hardcoding a
        # version that will rot.  ``-y`` because there is no operator at the
        # far end to answer a prompt.
        #
        # This is the ONE platform that needs a raw command step rather than
        # ``packages``: the agent's ``_install_with_pkg`` runs
        # ``pkg install -y <name>`` with no ``-g``, so a glob handed to it
        # would be taken literally and match nothing.  Verified by dry run on
        # FreeBSD 14.4 (2026-08-26): ``pkg install -n -g 'py3*-ansible-core'``
        # resolves unambiguously and does NOT also match the version-pinned
        # ``py312-ansible-core218..221`` ports.
        return {
            "platform": "freebsd",
            "executor": POSIX_EXECUTOR,
            "commands": [
                {
                    "argv": ["pkg", "install", "-y", "-g", _FREEBSD_ANSIBLE_PKG],
                    "sudo": True,
                    "timeout": 900,
                    "description": "install ansible-core (glob matches the current py3XX prefix)",
                }
            ],
        }

    if kind == "openbsd":
        return {
            "platform": "openbsd",
            "executor": POSIX_EXECUTOR,
            "packages": ["ansible-core"],
        }

    if kind == "netbsd":
        return {
            "platform": "netbsd",
            "executor": POSIX_EXECUTOR,
            "packages": ["ansible-core"],
        }

    if kind == "darwin":
        # Homebrew has NO ansible-core formula -- only ``ansible``, which
        # bundles core (verified against formulae.brew.sh).
        #
        # This goes through ``packages`` rather than a raw ``brew install``
        # command step, and that is not cosmetic.  The macOS agent is a
        # LaunchDaemon with no ``UserName`` key, so it runs as ROOT, and
        # Homebrew refuses to run as root -- a raw command step would fail on
        # every Mac.  The agent's package path already solves this: its
        # ``_get_brew_command`` reads the owner of the Homebrew prefix and
        # emits ``sudo -u <owner> brew`` when privileged.  Reusing that means
        # this plan inherits a mechanism that is already in service for
        # inventory and updates instead of reinventing a worse one.
        return {
            "platform": "darwin",
            "executor": POSIX_EXECUTOR,
            "packages": [{"manager": "brew", "name": "ansible"}],
        }

    family = _linux_distro_family(host_info)
    if not family:
        return None
    # openSUSE packages it as ``ansible``; the rest use ``ansible-core``.
    package = "ansible" if family == "zypper" else "ansible-core"
    return {
        "platform": "linux",
        "executor": POSIX_EXECUTOR,
        "packages": [{"manager": family, "name": package}],
    }


def expected_package_pattern(host_info: Dict[str, Any]) -> Optional[str]:
    """The installed-package name to look for, as an fnmatch pattern.

    Returned as a PATTERN rather than a literal because FreeBSD's package name
    carries the default-Python prefix (``py312-ansible-core`` today) and that
    moves.  Literal names match themselves under fnmatch, so callers need only
    one code path.

    ``None`` means "nothing to look for": Windows vendors its executor, so
    there is no package to find.
    """
    kind = _platform_kind(host_info)
    if kind == "windows":
        return None
    if kind == "freebsd":
        return _FREEBSD_ANSIBLE_PKG
    if kind == "darwin":
        # Homebrew installs the bundle, which reports as ``ansible``.
        return "ansible"
    if kind in ("openbsd", "netbsd"):
        return "ansible-core"
    family = _linux_distro_family(host_info)
    if not family:
        return None
    return "ansible" if family == "zypper" else "ansible-core"


def install_targets() -> List[Dict[str, str]]:
    """The measured per-platform install matrix, for docs and the UI's help text."""
    return [
        {"platform": "linux/apt", "package": "ansible-core"},
        {"platform": "linux/dnf", "package": "ansible-core"},
        {"platform": "linux/zypper", "package": "ansible"},
        {"platform": "linux/apk", "package": "ansible-core"},
        {"platform": "linux/pacman", "package": "ansible-core"},
        {"platform": "freebsd", "package": _FREEBSD_ANSIBLE_PKG},
        {"platform": "openbsd", "package": "ansible-core"},
        {"platform": "netbsd", "package": "ansible-core"},
        {"platform": "darwin", "package": "ansible (brew)"},
        {"platform": "windows", "package": "(vendored dsc.exe -- no install)"},
    ]
