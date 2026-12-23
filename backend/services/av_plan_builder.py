# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Free-tier (open-source) antivirus plan builder.

Generates declarative AV deployment plans for the 3 basic operations the
open-source server supports: deploy, enable, remove. Plans use the same
shape that the Pro+ av_management_engine emits.

For deploy, the plan installs the OS-default antivirus package, drops a
basic clamd.conf + freshclam.conf, refreshes the signature database,
and enables the relevant services. Pro+ licensees get the richer engine
in sysmanage-professional-plus/module-source/av_management_engine which
adds tenant policies, scheduled scans, scan-result aggregation, and
commercial-AV detection.
"""

from typing import Any, Dict, List, Optional, Tuple

from backend.services import os_family
from backend.services.av_plan_windows_tls import windows_prime_roots_command
from backend.services.av_scan_schedule import (
    pre_download_delay_command,
    update_task_start,
    _validate_scan_schedule,
)

# Bump whenever what a deploy plan writes changes: with malware detection
# licensed, av_auto_deploy re-pushes the plan to every equipped host whose
# recorded version is older.  2 = 2026-09-30 (no Linux paths on the BSDs,
# macOS launchd freshclam, Windows update cadence).  3 = 2026-09-30 (agent's
# package-manager names "pkg"/"choco"; Windows = official ClamAV, not ClamWin).
# 4 = 2026-09-30 (Windows via winget Cisco.ClamAV: Chocolatey's "clamav" is
# the portable zip, unpacked under a versioned lib folder, never Program Files).
# 5 = 2026-09-30 (FreeBSD clamd.conf PidFile: the rc script decides "running"
# from it, so clamd ran unseen -- status "not running", and stop impossible).
# 6 = 2026-10-01 (wait for that clamd to EXIT before starting it: the start
# raced its shutdown, rc said "already running", and none was left; syslog
# facility LOG_DAEMON so ClamAV's messages land somewhere).  7 = 2026-10-06
# (Phase 22.6: each host waits its share of 5 minutes before the first
# signature download, and the Windows update task starts at the host's own
# minute -- a fleet deployed together no longer updates in the same minute).
# 8 = 2026-11-25 (scans are scheduled in SysManage and run through the agent:
# the host's own cron / Task Scheduler scan, whose results reached nobody, is
# replaced by an inert file / deleted).  9 = 2026-12-13 (clamd reloads new
# signatures in place, ConcurrentDatabaseReload no: the default briefly held
# two copies of the database and pushed small VMs into swap).  10 = 2026-12-22
# (Linux deploy restarts freshclam and clamd: "start" left a running clamd
# on its old configuration).
PLAN_VERSION = 10

# Reload new signatures in place: the default loads a second full copy
# beside the first (~900 MB more, a few times a day), which pushed small
# VMs hard into swap.  Scans wait out the reload instead; sysmanage runs
# no on-access scanning, so nothing is lost (2026-12-13).
CLAMD_RELOAD_IN_PLACE = "ConcurrentDatabaseReload no"

# ---------------------------------------------------------------------------
# Conf-file paths used by multiple distro layouts (deduped to satisfy
# Sonar's duplicate-string-literal rule).
# ---------------------------------------------------------------------------

CLAMD_CONF_DEBIAN = "/etc/clamav/clamd.conf"
FRESHCLAM_CONF_DEBIAN = "/etc/clamav/freshclam.conf"
FRESHCLAM_CONF_RPM = "/etc/freshclam.conf"
REFRESH_SIGNATURES = "refresh ClamAV signature database"

# ---------------------------------------------------------------------------
# Distro / platform → packages, paths, services
# ---------------------------------------------------------------------------


_DEBIAN_LAYOUT = (
    ["clamav", "clamav-daemon", "clamav-freshclam"],
    CLAMD_CONF_DEBIAN,
    FRESHCLAM_CONF_DEBIAN,
    "clamav-daemon",
    "clamav-freshclam",
)
_RPM_PACKAGES = ["clamav", "clamd", "clamav-update"]


def _epel_package(identity: os_family.OsIdentity) -> Optional[str]:
    """The package that turns EPEL on, where ClamAV needs EPEL at all.

    Rocky / Alma / CentOS Stream carry ``epel-release`` in their own extras;
    Oracle names it ``oracle-epel-release-elN``.  Fedora and Amazon Linux 2023
    ship ClamAV themselves and have no EPEL; RHEL proper has no
    ``epel-release`` in its repositories (EPEL must be enabled first, which
    the plan's note says).  ROADMAP 28.16 G3.
    """
    if identity.distro in ("rocky", "almalinux", "centos"):
        return "epel-release"
    if identity.distro == "ol" and identity.major:
        return f"oracle-epel-release-el{identity.major}"
    return None


def _linux_clamav_layout(
    identity: os_family.OsIdentity,
) -> Tuple[List[str], str, str, str, str]:
    """Returns (packages, clamd_conf, freshclam_conf, clamd_service, freshclam_service)."""
    family = identity.family
    if family in (os_family.RHEL, os_family.FEDORA, os_family.AMAZON):
        epel = _epel_package(identity)
        return (
            ([epel] if epel else []) + _RPM_PACKAGES,
            "/etc/clamd.d/scan.conf",
            FRESHCLAM_CONF_RPM,
            "clamd@scan",
            "clamav-freshclam",
        )
    if family == os_family.SUSE:
        return (
            ["clamav", "clamav-freshclam", "clamav-daemon"],
            "/etc/clamd.conf",
            FRESHCLAM_CONF_RPM,
            "clamd",
            "freshclam",
        )
    if family == os_family.ALPINE:
        # OpenRC services clamd / freshclam; freshclam is its own package.
        return (
            ["clamav", "clamav-daemon", "freshclam"],
            CLAMD_CONF_DEBIAN,
            FRESHCLAM_CONF_DEBIAN,
            "clamd",
            "freshclam",
        )
    if family == os_family.ARCH:
        return (
            ["clamav"],
            CLAMD_CONF_DEBIAN,
            FRESHCLAM_CONF_DEBIAN,
            "clamav-daemon",
            "clamav-freshclam",
        )
    # Debian / Ubuntu, and the reasonable default for an unknown distro.
    return _DEBIAN_LAYOUT


def _rhel_epel_note(identity: os_family.OsIdentity) -> Optional[str]:
    """RHEL proper gets ClamAV only from EPEL, which it cannot enable by name."""
    if identity.distro != "rhel":
        return None
    return (
        "ClamAV comes from EPEL on RHEL: enable CodeReady Builder and install "
        "the epel-release RPM from dl.fedoraproject.org before deploying."
    )


# Package-specific runtime facts, read from each platform's own ClamAV
# package (FreeBSD port security/clamav, OpenBSD ports, pkgsrc, Homebrew),
# 2026-09-30: (clamd user, directory for clamd's socket).  The socket lives
# where the package guarantees a directory exists: FreeBSD's rc script
# creates /var/run/clamav; OpenBSD clears /var/run at boot, so there -- and
# on NetBSD -- it goes in the package's own database directory.
_BSD_RUNTIME = {
    "freebsd": ("clamav", "/var/run/clamav"),
    "openbsd": ("_clamav", "/var/db/clamav"),
    "netbsd": ("clamav", "/var/clamav"),
}


def _brew_prefix(host_info: Optional[Dict[str, Any]]) -> str:
    """Homebrew lives in /opt/homebrew on Apple silicon, /usr/local on Intel."""
    arch = ((host_info or {}).get("machine_architecture") or "").lower()
    return "/opt/homebrew" if arch in ("arm64", "aarch64") else "/usr/local"


def _bsd_clamav_layout(
    plat: str, host_info: Optional[Dict[str, Any]] = None
) -> Tuple[str, str, str, str, str]:
    """Returns (pkg_manager, clamd_conf, freshclam_conf, clamd_service, freshclam_service)."""
    p = (plat or "").lower()
    if p == "freebsd":
        return (
            "pkg",
            "/usr/local/etc/clamd.conf",
            "/usr/local/etc/freshclam.conf",
            "clamav_clamd",
            "clamav_freshclam",
        )
    if p == "openbsd":
        # The agent's installer is named for pkg(8) and runs pkg_add on OpenBSD.
        return (
            "pkg",
            "/etc/clamd.conf",
            "/etc/freshclam.conf",
            "clamd",
            "freshclam",
        )
    if p == "netbsd":
        # pkgsrc installs the updater's rc.d script as "freshclamd".
        return (
            "pkgin",
            "/usr/pkg/etc/clamd.conf",
            "/usr/pkg/etc/freshclam.conf",
            "clamd",
            "freshclamd",
        )
    # darwin / macos: Homebrew ships no freshclam service; the plan installs
    # a launchd job for it (see _macos_freshclam_job).
    prefix = _brew_prefix(host_info)
    return (
        "brew",
        f"{prefix}/etc/clamav/clamd.conf",
        f"{prefix}/etc/clamav/freshclam.conf",
        "clamav",
        MACOS_FRESHCLAM_LABEL,
    )


MACOS_FRESHCLAM_LABEL = "org.sysmanage.freshclam"
MACOS_FRESHCLAM_PLIST = f"/Library/LaunchDaemons/{MACOS_FRESHCLAM_LABEL}.plist"


def _macos_freshclam_job(prefix: str) -> str:
    """launchd job running freshclam as a daemon: it wakes ``Checks`` times a
    day on its own, and launchd restarts it if it dies."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
        '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        '<plist version="1.0"><dict>\n'
        f"  <key>Label</key><string>{MACOS_FRESHCLAM_LABEL}</string>\n"
        "  <key>ProgramArguments</key><array>\n"
        f"    <string>{prefix}/bin/freshclam</string>\n"
        "    <string>--daemon</string><string>--foreground</string>\n"
        "  </array>\n"
        "  <key>RunAtLoad</key><true/>\n"
        "  <key>KeepAlive</key><true/>\n"
        "</dict></plist>\n"
    )


FREEBSD_CLAMD_PIDFILE = "/var/run/clamav/clamd.pid"


def _freebsd_stop_unseen_clamd() -> List[Dict[str, Any]]:
    """A clamd started without PidFile is invisible to rc ("not running"), so
    rc can neither stop it nor start another (its socket is live).  Ending
    it here lets the service actions start it under the new config -- which
    a redeploy needs anyway, since "start" leaves a running clamd on the old
    one.

    Two steps, so only the signal needs root: the agent's sudoers allows
    exactly ``pkill -x clamd``.  This used to be ONE ``sudo /bin/sh -c``
    step -- which no allowlist may grant (a root shell is everything), so
    an unprivileged agent's sudo refused it (2026-10-17)."""
    return [
        {
            "argv": ["pkill", "-x", "clamd"],
            "sudo": True,
            "timeout": 30,
            # 1 = no clamd was running: nothing to stop, which is fine.
            "ok_exit_codes": [0, 1],
            "ignore_errors": True,
            "description": "stop clamd before restarting it under the deployed configuration",
        },
        {
            # pkill only signals: wait (at most 30 s) for the old clamd to
            # EXIT, or the start that follows sees its pid file, says
            # "already running", and nothing is left once it finishes dying
            # (FreeBSD, 2026-09-30).  Unprivileged: pgrep needs no root.
            "argv": [
                "/bin/sh",
                "-c",
                (
                    "i=0; "
                    "while pgrep -x clamd >/dev/null && [ $i -lt 30 ]; "
                    "do sleep 1; i=$((i+1)); done; true"
                ),
            ],
            "sudo": False,
            "timeout": 60,
            "ignore_errors": True,
            "description": "wait for the old clamd to exit",
        },
    ]


def _bsd_clamd_conf(plat: str, host_info: Optional[Dict[str, Any]]) -> str:
    """clamd.conf for the BSDs and macOS: the package's own user, a socket in
    a directory the package guarantees, syslog instead of a log file whose
    directory may not exist.  No DatabaseDirectory: clamd's compiled default
    is where freshclam puts the database."""
    user, sock_dir = _BSD_RUNTIME.get(plat, (None, None))
    if sock_dir is None:  # macOS / Homebrew: runs as root under launchd
        sock_dir = f"{_brew_prefix(host_info)}/var/lib/clamav"
    lines = [
        "# clamd.conf - managed by sysmanage open-source AV planner",
        "# DO NOT EDIT MANUALLY - overwrites on every deploy",
        "",
        "LogSyslog yes",
        # ClamAV's default facility is LOCAL6, which stock syslog configs
        # (FreeBSD's included) route nowhere: its messages were simply lost.
        "LogFacility LOG_DAEMON",
        f"LocalSocket {sock_dir}/clamd.sock",
        "FixStaleSocket yes",
        "ScanArchive yes",
        "MaxFileSize 100M",
        "MaxScanSize 400M",
        CLAMD_RELOAD_IN_PLACE,
    ]
    if user:
        lines.insert(3, f"User {user}")
    if plat == "freebsd":
        # The port's rc script reads this path to decide whether clamd runs;
        # clamd writes no pid file unless told to.
        lines.append(f"PidFile {FREEBSD_CLAMD_PIDFILE}")
    return "\n".join(lines) + "\n"


def _basic_clamd_conf() -> str:
    return (
        "# clamd.conf - managed by sysmanage open-source AV planner\n"
        "# DO NOT EDIT MANUALLY - overwrites on every deploy\n"
        "\n"
        "LogFile /var/log/clamav/clamav.log\n"
        "LogTime yes\n"
        "PidFile /var/run/clamav/clamd.pid\n"
        "LocalSocket /var/run/clamav/clamd.ctl\n"
        "FixStaleSocket yes\n"
        "User clamav\n"
        "ScanMail yes\n"
        "ScanArchive yes\n"
        "MaxThreads 12\n"
        "MaxFileSize 100M\n"
        "MaxScanSize 400M\n"
        f"{CLAMD_RELOAD_IN_PLACE}\n"
    )


DEFAULT_CHECKS_PER_DAY = 12
MAX_CHECKS_PER_DAY = 24


def clamp_checks(value: Any) -> int:
    """freshclam's daily update checks: default 12 (every two hours), at most
    24 (hourly).  ClamAV's mirrors throttle clients that download too often
    (HTTP 429), so anything above hourly is clamped, never passed through."""
    cadence = value if isinstance(value, int) else DEFAULT_CHECKS_PER_DAY
    return min(max(cadence, 1), MAX_CHECKS_PER_DAY)


def _basic_freshclam_conf(
    checks_per_day: Optional[int] = None, database_owner: Optional[str] = None
) -> str:
    """
    Render freshclam.conf with a configurable definition-update cadence.

    DatabaseDirectory and DatabaseOwner are deliberately NOT set: every
    package compiles in its own (Debian /var/lib/clamav + clamav, RHEL
    clamupdate, FreeBSD/OpenBSD /var/db/clamav, OpenBSD _clamav, NetBSD
    /var/clamav), and clamscan reads the SAME compiled default -- so the
    database always lands where the scanner looks.  Hard-coding
    /var/lib/clamav + clamav (as this did before 2026-09-30) put the BSDs'
    signatures where clamscan never looked and failed outright on OpenBSD.
    ``database_owner`` is only for macOS, whose Homebrew build defaults to a
    ``clamav`` user that does not exist there.
    """
    lines = [
        "# freshclam.conf - managed by sysmanage open-source AV planner",
        "# DO NOT EDIT MANUALLY - overwrites on every deploy",
        "",
        "LogSyslog yes",
        # ClamAV's default facility is LOCAL6, which stock syslog configs
        # (FreeBSD's included) route nowhere: its messages were simply lost.
        "LogFacility LOG_DAEMON",
        "DatabaseMirror database.clamav.net",
        f"Checks {clamp_checks(checks_per_day)}",
    ]
    if database_owner:
        lines.append(f"DatabaseOwner {database_owner}")
    return "\n".join(lines) + "\n"


# Scan schedule helpers: see av_scan_schedule (imported at the top).

# 2026-11-25 (Bryan): scans are scheduled in SysManage (Malware > Schedules)
# and started through the agent, so their results reach the server.  A deploy
# no longer puts a scan on the host's own cron or Task Scheduler -- those
# runs reported to nobody -- and replaces one put there before with this.
RETIRED_CRON = (
    "# Managed by sysmanage av_plan_builder -- DO NOT EDIT\n"
    "# Malware scans are scheduled in SysManage (Malware > Schedules) and run\n"
    "# through the agent, so their findings reach the server.  Nothing here.\n"
)
SCHEDULE_NOTE = "scan_schedule_moved_to_malware_schedules"


def _retired_cron(group: str) -> Dict[str, Any]:
    return {
        "path": "/etc/cron.d/sysmanage-clamscan",
        "content": RETIRED_CRON,
        "mode": 0o644,
        "owner": "root",
        "group": group,
        "backup": False,
    }


def _schedule_note(options: Dict[str, Any]) -> Optional[str]:
    return SCHEDULE_NOTE if options.get("scan_schedule") else None


# ---------------------------------------------------------------------------
# Per-platform deploy / enable / remove
# ---------------------------------------------------------------------------


def _linux_deploy(
    host_info: Dict[str, Any],
    antivirus_package: str,
    options: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Build a Linux AV deploy plan.

    `options` may carry:
        checks_per_day: int (1-24) -- freshclam definition-update cadence
        scan_schedule:  dict -- see _validate_scan_schedule. When set, an
                       /etc/cron.d/sysmanage-clamscan file is added to
                       the plan with a cron entry that invokes clamdscan
                       on the configured paths and frequency.
    """
    options = options or {}
    identity = os_family.resolve(host_info)
    distro = (host_info.get("platform_release") or "").lower()
    pkgs, clamd_conf, fresh_conf, clamd_svc, fresh_svc = _linux_clamav_layout(identity)
    if antivirus_package and antivirus_package not in pkgs:
        # Caller's choice of package wins -- the OS defaults table may
        # specify something distro-specific.
        pkgs = list(pkgs) + [antivirus_package]

    files: List[Dict[str, Any]] = [
        {
            "path": clamd_conf,
            "content": _basic_clamd_conf(),
            "mode": 0o644,
            "owner": "root",
            "group": "root",
            "backup": True,
        },
        {
            "path": fresh_conf,
            "content": _basic_freshclam_conf(options.get("checks_per_day")),
            "mode": 0o644,
            "owner": "root",
            "group": "root",
            "backup": True,
        },
    ]

    _validate_scan_schedule(options.get("scan_schedule"))  # still refuses a bad one
    files.append(_retired_cron("root"))

    return {
        "platform": "linux",
        "av_product": "clamav",
        "distro": distro,
        "packages": pkgs,
        "files": files,
        "commands": _delayed(host_info, _linux_refresh_commands(identity)),
        # restart, not start: the files above rewrote clamd.conf and
        # freshclam.conf, and "start" leaves an already-running daemon on its
        # old configuration (lab, 2026-12-22).  restart starts a stopped one.
        "service_actions": [
            {"service": fresh_svc, "action": "enable"},
            {"service": fresh_svc, "action": "restart"},
            {"service": clamd_svc, "action": "enable"},
            {"service": clamd_svc, "action": "restart"},
        ],
        "scan_schedule": None,
        "note": _schedule_note(options) or _rhel_epel_note(identity),
    }


def _debian_family(identity: os_family.OsIdentity) -> bool:
    """The layouts ``_linux_clamav_layout`` maps to the Debian packages."""
    return _linux_clamav_layout(identity) == _DEBIAN_LAYOUT


def _linux_refresh_commands(identity: os_family.OsIdentity) -> List[Dict[str, Any]]:
    """Fetch signatures once, before clamd first starts -- where needed.

    Debian / Ubuntu: none.  Installing ``clamav-freshclam`` starts the updater,
    which downloads the database at once (milsurpmonitor, Ubuntu 26.04,
    2026-10-17: installed 11:50, database in place 11:51:51, clamd up
    11:52:20); a one-shot ``freshclam`` beside it can only fail on the
    updater's lock -- and an unprivileged agent's sudo refused it anyway.
    RPM / SUSE / Arch packages start nothing, so the one-shot is what puts a
    database in place for clamd; the agent's sudoers allows exactly
    ``freshclam`` with no arguments on those platforms.
    """
    if _debian_family(identity):
        return []
    return [
        {
            "argv": ["freshclam"],
            "sudo": True,
            "timeout": 300,
            "ignore_errors": True,
            "description": REFRESH_SIGNATURES,
        },
    ]


def _linux_enable(host_info: Dict[str, Any]) -> Dict[str, Any]:
    _, _, _, clamd_svc, fresh_svc = _linux_clamav_layout(os_family.resolve(host_info))
    return {
        "platform": "linux",
        "av_product": "clamav",
        "files": [],
        "commands": [],
        "service_actions": [
            {"service": fresh_svc, "action": "enable"},
            {"service": fresh_svc, "action": "start"},
            {"service": clamd_svc, "action": "enable"},
            {"service": clamd_svc, "action": "start"},
        ],
    }


def _linux_remove(host_info: Dict[str, Any]) -> Dict[str, Any]:
    pkgs, _, _, clamd_svc, fresh_svc = _linux_clamav_layout(
        os_family.resolve(host_info)
    )
    # Don't remove EPEL on the RHEL family; other system packages may
    # depend on it.
    pkgs_to_remove = [p for p in pkgs if "epel-release" not in p]
    return {
        "platform": "linux",
        "av_product": "clamav",
        "files": [],
        "commands": [],
        "packages_to_remove": pkgs_to_remove,
        "service_actions": [
            {"service": clamd_svc, "action": "stop"},
            {"service": clamd_svc, "action": "disable"},
            {"service": fresh_svc, "action": "stop"},
            {"service": fresh_svc, "action": "disable"},
        ],
    }


def _bsd_deploy(
    host_info: Dict[str, Any],
    antivirus_package: str,
    options: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """BSD/macOS deploy plan with optional cadence + scan_schedule."""
    options = options or {}
    plat = (host_info.get("platform") or "").lower()
    pkg_mgr, clamd_conf, fresh_conf, clamd_svc, fresh_svc = _bsd_clamav_layout(
        plat, host_info
    )
    pkg_name = antivirus_package or "clamav"
    macos = plat in ("darwin", "macos")

    files: List[Dict[str, Any]] = [
        {
            "path": clamd_conf,
            "content": _bsd_clamd_conf(plat, host_info),
            "mode": 0o644,
            "owner": "root",
            "group": "wheel",
            "backup": True,
        },
        {
            "path": fresh_conf,
            "content": _basic_freshclam_conf(
                options.get("checks_per_day"), "root" if macos else None
            ),
            "mode": 0o644,
            "owner": "root",
            "group": "wheel",
            "backup": True,
        },
    ]
    if macos:
        files.append(
            {
                "path": MACOS_FRESHCLAM_PLIST,
                "content": _macos_freshclam_job(_brew_prefix(host_info)),
                "mode": 0o644,
                "owner": "root",
                "group": "wheel",
                "backup": True,
            }
        )

    _validate_scan_schedule(options.get("scan_schedule"))  # still refuses a bad one
    if plat == "freebsd":  # the only BSD a scan was ever put on cron for
        files.append(_retired_cron("wheel"))

    return {
        "platform": plat,
        "av_product": "clamav",
        "packages": [{"manager": pkg_mgr, "name": pkg_name}],
        "files": files,
        "commands": _delayed(host_info, _bsd_update_commands(plat, host_info)),
        "service_actions": _bsd_service_actions(plat, clamd_svc, fresh_svc),
        "scan_schedule": None,
        "note": _schedule_note(options),
    }


def _bsd_update_commands(plat: str, host_info: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Refresh the database now, and on macOS load the freshclam launchd job
    (Homebrew has no freshclam service to enable)."""
    if plat not in ("darwin", "macos"):
        commands = [
            {
                "argv": ["freshclam"],
                "sudo": True,
                "timeout": 300,
                "ignore_errors": True,
                "description": REFRESH_SIGNATURES,
            },
        ]
        if plat == "freebsd":
            commands.extend(_freebsd_stop_unseen_clamd())
        return commands
    prefix = _brew_prefix(host_info)
    return [
        {
            "argv": [f"{prefix}/bin/freshclam"],
            "sudo": True,
            "timeout": 300,
            "ignore_errors": True,
            "description": REFRESH_SIGNATURES,
        },
        {
            "argv": ["launchctl", "bootstrap", "system", MACOS_FRESHCLAM_PLIST],
            "sudo": True,
            "timeout": 30,
            # Already loaded on a re-deploy: launchctl says so and exits 5.
            "ignore_errors": True,
            "description": "schedule ClamAV signature updates (launchd)",
        },
    ]


def _bsd_service_actions(plat: str, clamd_svc: str, fresh_svc: str) -> list:
    if plat in ("darwin", "macos"):
        # freshclam runs from its own launchd job; clamd is optional (a
        # malware scan falls back to a one-shot clamscan when there is memory).
        return []
    return [
        {"service": fresh_svc, "action": "enable"},
        {"service": fresh_svc, "action": "start"},
        {"service": clamd_svc, "action": "enable"},
        {"service": clamd_svc, "action": "start"},
    ]


def _bsd_enable(host_info: Dict[str, Any]) -> Dict[str, Any]:
    plat = (host_info.get("platform") or "").lower()
    _, _, _, clamd_svc, fresh_svc = _bsd_clamav_layout(plat, host_info)
    macos = plat in ("darwin", "macos")
    return {
        "platform": plat,
        "av_product": "clamav",
        "files": [],
        "commands": _bsd_update_commands(plat, host_info) if macos else [],
        "service_actions": _bsd_service_actions(plat, clamd_svc, fresh_svc),
    }


def _macos_unload_job() -> List[Dict[str, Any]]:
    return [
        {
            "argv": ["launchctl", "bootout", f"system/{MACOS_FRESHCLAM_LABEL}"],
            "sudo": True,
            "timeout": 30,
            "ignore_errors": True,
            "description": "stop scheduled ClamAV signature updates (launchd)",
        },
    ]


def _bsd_remove(host_info: Dict[str, Any]) -> Dict[str, Any]:
    plat = (host_info.get("platform") or "").lower()
    pkg_mgr, _, _, clamd_svc, fresh_svc = _bsd_clamav_layout(plat, host_info)
    return {
        "platform": plat,
        "av_product": "clamav",
        "files": [],
        "commands": _macos_unload_job() if plat in ("darwin", "macos") else [],
        "packages_to_remove": [{"manager": pkg_mgr, "name": "clamav"}],
        "service_actions": [
            {"service": clamd_svc, "action": "stop"},
            {"service": clamd_svc, "action": "disable"},
            {"service": fresh_svc, "action": "stop"},
            {"service": fresh_svc, "action": "disable"},
        ],
    }


# Windows runs the official ClamAV MSI (winget ``Cisco.ClamAV``, native arm64
# too), not ClamWin and not Chocolatey's ``clamav`` -- that one is the portable
# zip, unpacked to chocolatey\lib\clamav\tools\clamav-<version>.win.x64, so
# nothing ever reached the directory below (found on x13s, 2026-09-30):
# ClamWin's newest release is ClamAV 0.103 (end of life), and both the agent's
# antivirus detection and its malware scanner look in C:\Program Files\ClamAV
# -- a ClamWin install was never detected, so it could never be scanned with.
WINDOWS_INSTALL_DIR = r"C:\Program Files\ClamAV"
WINDOWS_PACKAGE = "Cisco.ClamAV"
WINDOWS_UPDATE_TASK = "SysManage ClamAV Update"
WINDOWS_SCAN_TASK = "SysManage ClamAV Scan"


def _windows_package(antivirus_package: str) -> str:
    """The winget package id: the product names ``clamav``/``clamwin`` (the
    seeded defaults) mean official ClamAV (see above); anything else is an
    operator's own winget id."""
    pkg = (antivirus_package or "").strip()
    return WINDOWS_PACKAGE if pkg.lower() in ("", "clamwin", "clamav") else pkg


def _windows_freshclam_conf(checks: Optional[int]) -> str:
    # No DatabaseDirectory: freshclam and clamscan share the build's default
    # (<install dir>\database), as on every other platform.
    return (
        "# freshclam.conf - managed by sysmanage open-source AV planner\r\n"
        "# DO NOT EDIT MANUALLY - overwrites on every deploy\r\n"
        "DatabaseMirror database.clamav.net\r\n"
        f"Checks {clamp_checks(checks)}\r\n"
    )


def _windows_database_dir_command() -> Dict[str, Any]:
    """freshclam refuses to run when its database directory is missing, and
    the package does not promise to create it."""
    path = WINDOWS_INSTALL_DIR + r"\database"
    return {
        "argv": [
            "powershell", "-NoProfile", "-NonInteractive", "-Command",
            f"New-Item -ItemType Directory -Force -Path '{path}' | Out-Null",
        ],
        "sudo": False,
        "elevated": True,
        "timeout": 60,
        "ignore_errors": True,
        "description": "create the ClamAV database directory",
    }  # fmt: skip


def _delayed(
    host_info: Dict[str, Any], commands: List[Dict[str, Any]], windows: bool = False
) -> List[Dict[str, Any]]:
    """``commands`` behind this host's pre-download wait (22.6), if any.
    Commands run before service actions, so the wait also holds back the
    updater service's first download."""
    delay = pre_download_delay_command(host_info, windows=windows)
    return ([delay] if delay else []) + commands


def _windows_refresh_command() -> Dict[str, Any]:
    return {
        "argv": [WINDOWS_INSTALL_DIR + r"\freshclam.exe"],
        "sudo": False,
        "elevated": True,
        "timeout": 600,
        "ignore_errors": True,
        "description": REFRESH_SIGNATURES,
    }


def _windows_deploy(
    host_info: Dict[str, Any],
    antivirus_package: str,
    options: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Windows ClamAV deploy plan with optional scan_schedule via schtasks."""
    options = options or {}
    checks = options.get("checks_per_day")
    commands: List[Dict[str, Any]] = _delayed(
        host_info,
        [
            _windows_database_dir_command(),
            windows_prime_roots_command(),
            _windows_refresh_command(),
            _windows_update_task(WINDOWS_INSTALL_DIR, checks, host_info),
        ],
        windows=True,
    )
    _validate_scan_schedule(options.get("scan_schedule"))  # still refuses a bad one
    commands += [
        c for c in _windows_delete_tasks() if WINDOWS_SCAN_TASK in c["argv"]
    ]  # a scan task from before scans were scheduled in SysManage
    return {
        "platform": "windows",
        "av_product": "clamav",
        "packages": [
            {"manager": "winget", "name": _windows_package(antivirus_package)}
        ],
        "files": [
            {
                "path": WINDOWS_INSTALL_DIR + r"\freshclam.conf",
                "content": _windows_freshclam_conf(checks),
                "mode": 0o644,
                "encoding": "utf-8",
                "backup": True,
            },
        ],
        "commands": commands,
        "service_actions": [],
        "scan_schedule": None,
        "note": _schedule_note(options),
    }


def _windows_update_task(
    install_dir: str, checks: Optional[int], host_info: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """A scheduled task running freshclam every 24 / checks hours as SYSTEM,
    starting at this host's own minute of the period (22.6).  Windows has no
    freshclam service, and a one-off update at install time leaves the
    signatures to go stale.  The name matches what the disable plan deletes."""
    every = max(1, 24 // clamp_checks(checks))
    return {
        "argv": [
            "schtasks", "/Create", "/TN", WINDOWS_UPDATE_TASK,
            "/SC", "HOURLY", "/MO", str(every),
            "/ST", update_task_start(host_info or {}, every),
            "/TR", f'"{install_dir}\\freshclam.exe"',
            "/RU", "SYSTEM", "/F",
        ],
        "sudo": False,
        "elevated": True,
        "timeout": 30,
        "ignore_errors": False,
        "description": "schedule ClamAV signature updates",
    }  # fmt: skip


def _windows_delete_tasks() -> List[Dict[str, Any]]:
    return [
        {
            "argv": ["schtasks", "/Delete", "/TN", task, "/F"],
            "sudo": False,
            "elevated": True,
            "timeout": 30,
            "ignore_errors": True,
            "description": "remove scheduled ClamAV task",
        }
        for task in (WINDOWS_UPDATE_TASK, WINDOWS_SCAN_TASK)
    ]


def _windows_enable(host_info: Dict[str, Any]) -> Dict[str, Any]:
    # ClamAV on Windows runs on demand; "enable" refreshes and reschedules.
    return {
        "platform": "windows",
        "av_product": "clamav",
        "files": [],
        "commands": [
            windows_prime_roots_command(),
            _windows_refresh_command(),
            _windows_update_task(WINDOWS_INSTALL_DIR, None, host_info),
        ],
        "service_actions": [],
    }


def _windows_disable() -> Dict[str, Any]:
    return {
        "platform": "windows",
        "av_product": "clamav",
        "files": [],
        "commands": _windows_delete_tasks(),
        "service_actions": [],
    }


def _windows_remove(_host_info: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "platform": "windows",
        "av_product": "clamav",
        "files": [],
        "commands": _windows_delete_tasks(),
        "packages_to_remove": [{"manager": "winget", "name": WINDOWS_PACKAGE}],
        "service_actions": [],
    }


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def _platform_kind(host_info: Dict[str, Any]) -> str:
    plat = (host_info.get("platform") or "").lower()
    if plat == "linux":
        return "linux"
    if plat in ("freebsd", "openbsd", "netbsd", "darwin", "macos"):
        return "bsd"
    if plat == "windows":
        return "windows"
    return "linux"


def build_deploy_plan(
    host_info: Dict[str, Any],
    antivirus_package: str,
    options: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Build a plan that installs and starts the OS-default antivirus.

    `options` may carry:
        checks_per_day (int 1-24): freshclam definition-update cadence
                                   per day (default 12 = every two hours)
        scan_schedule (dict):      see _validate_scan_schedule. When set
                                   the plan adds an /etc/cron.d entry
                                   (Linux/FreeBSD) or a schtasks entry
                                   (Windows) for periodic clamdscan runs.
    """
    kind = _platform_kind(host_info)
    if kind == "linux":
        return _linux_deploy(host_info, antivirus_package, options)
    if kind == "windows":
        return _windows_deploy(host_info, antivirus_package, options)
    return _bsd_deploy(host_info, antivirus_package, options)


def build_enable_plan(host_info: Dict[str, Any]) -> Dict[str, Any]:
    """Build a plan that starts/enables the AV services on a host that already has it installed."""
    kind = _platform_kind(host_info)
    if kind == "linux":
        return _linux_enable(host_info)
    if kind == "windows":
        return _windows_enable(host_info)
    return _bsd_enable(host_info)


def build_remove_plan(host_info: Dict[str, Any]) -> Dict[str, Any]:
    """Build a plan that stops, disables, and uninstalls the AV product."""
    kind = _platform_kind(host_info)
    if kind == "linux":
        return _linux_remove(host_info)
    if kind == "windows":
        return _windows_remove(host_info)
    return _bsd_remove(host_info)


def build_disable_plan(host_info: Dict[str, Any]) -> Dict[str, Any]:
    """Build a plan that stops + disables the AV services without uninstalling."""
    kind = _platform_kind(host_info)
    if kind == "linux":
        _, _, _, clamd_svc, fresh_svc = _linux_clamav_layout(
            os_family.resolve(host_info)
        )
        return {
            "platform": "linux",
            "av_product": "clamav",
            "files": [],
            "commands": [],
            "service_actions": [
                {"service": clamd_svc, "action": "stop"},
                {"service": clamd_svc, "action": "disable"},
                {"service": fresh_svc, "action": "stop"},
                {"service": fresh_svc, "action": "disable"},
            ],
        }
    if kind == "windows":
        return _windows_disable()
    plat = (host_info.get("platform") or "").lower()
    _, _, _, clamd_svc, fresh_svc = _bsd_clamav_layout(plat, host_info)
    return {
        "platform": plat,
        "av_product": "clamav",
        "files": [],
        "commands": _macos_unload_job() if plat in ("darwin", "macos") else [],
        "service_actions": [
            {"service": clamd_svc, "action": "stop"},
            {"service": clamd_svc, "action": "disable"},
            {"service": fresh_svc, "action": "stop"},
            {"service": fresh_svc, "action": "disable"},
        ],
    }
