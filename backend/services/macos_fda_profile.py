# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The macOS Full Disk Access profile (ROADMAP 28.17).

A configuration profile (``.mobileconfig``) with one Privacy Preferences
Policy Control payload granting ``SystemPolicyAllFiles`` (Full Disk Access)
to the two programs SysManage runs that read protected files:

* restate (``/usr/local/sbin/restate``), when launchd runs it directly;
* the agent's bundled Python, which runs the agent, starts restate for a
  capture (TCC asks about the responsible process) and runs the Notes export.

Each is named by its path AND its code requirement, identifier plus Team ID
(``anchor apple generic and certificate leaf[subject.OU] = "M2M9W5M6KG"``),
so the grant holds across releases that replace the files.  macOS accepts a
PPPC payload only from an MDM (Jamf, Intune, Kandji, Mosyle...): installed by
double-clicking, it is refused.  Without an MDM, the grant is made once per
Mac in System Settings, and since the programs are signed it lasts across
upgrades.  SysManage is not an MDM and does not pretend to be one.

The profile is the same everywhere (fixed UUIDs), so the release signs it
once with the Developer ID (scripts/macos-sign.sh profile, on the macOS
runner: the key never leaves CI) and attaches the signed copy to the release.
The server serves a signed copy when one is installed at ``SIGNED_PROFILE``,
else this unsigned one (an MDM signs what it delivers).

Stdlib only: the release job runs this file as a script to write the profile
it signs::

    python3 backend/services/macos_fda_profile.py --write FILE
"""

import argparse
import os
import plistlib
import sys
import tempfile
import uuid
from typing import Any, Dict, List, Optional

TEAM_ID = "M2M9W5M6KG"
ORGANIZATION = "SysManage"
FILENAME = "SysManage-Full-Disk-Access.mobileconfig"
MEDIA_TYPE = "application/x-apple-aspen-config"
# Where an administrator (or a package) puts the release's signed copy.
SIGNED_PROFILE = "/var/lib/sysmanage/macos/" + FILENAME
MAX_SIGNED_BYTES = 256 * 1024

PROFILE_ID = "org.sysmanage.full-disk-access"
# Fixed, so every server serves byte-for-byte the profile the release signed
# and an MDM sees a new upload as the same profile.
_NAMESPACE = uuid.UUID("6f1c3b52-9a3e-4c0b-8d1e-3b9f2a7c5d10")

# The real interpreter file (the venv's python3 is a link to it).  Follows
# the agent's pinned Python (sysmanage-agent installer/macos-python/
# install-python-macos.sh, PBS_PYTHON): change it with a new minor version.
AGENT_PYTHON_PATH = "/opt/sysmanage-agent/python/bin/python3.12"
AGENT_PYTHON_ID = "org.sysmanage.agent.python"
RESTATE_PATH = "/usr/local/sbin/restate"
RESTATE_ID = "restate"


def requirement(identifier: str, team: str = TEAM_ID) -> str:
    return (
        f'identifier "{identifier}" and anchor apple generic and '
        f'certificate leaf[subject.OU] = "{team}"'
    )


def programs() -> List[Dict[str, str]]:
    """What the profile grants Full Disk Access to (also shown in the UI)."""
    return [
        {
            "name": "restate",
            "path": RESTATE_PATH,
            "identifier": RESTATE_ID,
            "requirement": requirement(RESTATE_ID),
            "why": "Backups: reads every file a capture includes",
        },
        {
            "name": "sysmanage-agent",
            "path": AGENT_PYTHON_PATH,
            "identifier": AGENT_PYTHON_ID,
            "requirement": requirement(AGENT_PYTHON_ID),
            "why": "The agent: starts restate's captures and runs the Notes export",
        },
    ]


def _uuid(name: str) -> str:
    return str(uuid.uuid5(_NAMESPACE, name)).upper()


def _entry(program: Dict[str, str]) -> Dict[str, Any]:
    return {
        "Identifier": program["path"],
        "IdentifierType": "path",
        "CodeRequirement": program["requirement"],
        # macOS 11+ reads Authorization; older releases read Allowed.
        "Authorization": "Allow",
        "Allowed": True,
        "StaticCode": False,
        "Comment": program["why"],
    }


def profile_dict() -> Dict[str, Any]:
    policy = {
        "PayloadType": "com.apple.TCC.configuration-profile-policy",
        "PayloadVersion": 1,
        "PayloadIdentifier": PROFILE_ID + ".tcc",
        "PayloadUUID": _uuid("tcc"),
        "PayloadDisplayName": "SysManage Full Disk Access",
        "PayloadOrganization": ORGANIZATION,
        "Services": {"SystemPolicyAllFiles": [_entry(p) for p in programs()]},
    }
    return {
        "PayloadType": "Configuration",
        "PayloadVersion": 1,
        "PayloadIdentifier": PROFILE_ID,
        "PayloadUUID": _uuid("profile"),
        "PayloadDisplayName": "SysManage Full Disk Access",
        "PayloadDescription": (
            "Grants Full Disk Access to restate and the SysManage agent "
            f"(Developer ID, Team ID {TEAM_ID}), so backups read every file "
            "and the Notes export can open the Notes database. Deliver it "
            "with an MDM: macOS installs privacy payloads only from one."
        ),
        "PayloadOrganization": ORGANIZATION,
        "PayloadScope": "System",
        "PayloadRemovalDisallowed": False,
        "PayloadContent": [policy],
    }


def unsigned_profile() -> bytes:
    """The profile as an XML property list (deterministic bytes)."""
    return plistlib.dumps(profile_dict(), fmt=plistlib.FMT_XML, sort_keys=True)


def signed_profile(path: str = SIGNED_PROFILE) -> Optional[bytes]:
    """The release's signed copy when installed (a CMS SignedData blob,
    DER: it starts with a SEQUENCE byte), else None."""
    try:
        if not os.path.isfile(path) or os.path.getsize(path) > MAX_SIGNED_BYTES:
            return None
        with open(path, "rb") as handle:
            data = handle.read(MAX_SIGNED_BYTES + 1)
    except OSError:
        return None
    if not data or data[0] != 0x30 or len(data) > MAX_SIGNED_BYTES:
        return None
    return data


def profile(path: str = SIGNED_PROFILE) -> Dict[str, Any]:
    """``{"content": bytes, "signed": bool}``: the signed copy if installed."""
    signed = signed_profile(path)
    if signed is not None:
        return {"content": signed, "signed": True}
    return {"content": unsigned_profile(), "signed": False}


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--write", required=True, help="the file to write")
    args = parser.parse_args(argv)
    target = _output_path(args.write)
    if target is None:
        parser.error(
            "--write must name a new or regular .mobileconfig file in an existing "
            "directory under the current, temporary or runner's temporary "
            "directory (no symbolic link)"
        )
    with open(target, "wb") as handle:
        handle.write(unsigned_profile())
    return 0


def _allowed_roots() -> List[str]:
    """Where --write may put the file: the current directory, the system's
    temporary directory and the CI runner's (the release job writes to
    $RUNNER_TEMP), each resolved."""
    roots = [os.getcwd(), tempfile.gettempdir(), os.environ.get("RUNNER_TEMP", "")]
    return [os.path.realpath(root) for root in roots if root]


def _inside(path: str, root: str) -> bool:
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:  # different drives, or a relative/absolute mix
        return False


def _output_path(given: str) -> Optional[str]:
    """The file --write may create: a ``.mobileconfig`` in a directory that
    exists under one of _allowed_roots() once resolved (no ``..`` or link
    leads out of them), never a symbolic link or a non-regular file (a
    build-time tool, but its argument is still checked rather than trusted)."""
    if not given.endswith(".mobileconfig") or os.path.islink(given):
        return None
    target = os.path.realpath(given)
    if not any(_inside(target, root) for root in _allowed_roots()):
        return None
    if not os.path.isdir(os.path.dirname(target)):
        return None
    if os.path.exists(target) and not os.path.isfile(target):
        return None
    return target


if __name__ == "__main__":
    sys.exit(main())
