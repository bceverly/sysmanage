# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Is this Windows host in the Windows Insider program, and on which channel?

An Insider host gets preview builds instead of the released Windows versions.
Microsoft publishes no security fixes or CVE data for them, so the UI flags
such a host everywhere it matters (host list, host page, updates, OS
upgrades).  That is safety information, so it is shown whatever the license.

The source is the agent's ``windows_insider_channel`` fact: the registry's
``WindowsSelfHost\\Applicability\\BranchName`` (Dev, Beta, Canary,
ReleasePreview), reported since agent 3.15 (2026-12-20), with the "Manage
preview builds" policy (``ManagePreviewBuildsPolicyValue`` 1: leave the
program when the next version is released).

An older agent reports no channel, and the server cannot tell an Insider build
from its build number alone: it would need the list of builds Microsoft
services, which only the licensed vulnerability engine holds (it flags those
hosts itself, from the build).  So without the fact no badge is shown here.
"""

from typing import Any, Dict, Optional

from backend.services import os_family

# BranchName values -> the channel's name as Microsoft writes it.
_CHANNELS = {
    "dev": "Dev",
    "beta": "Beta",
    "canary": "Canary",
    "canarychannel": "Canary",
    "releasepreview": "Release Preview",
    "release preview": "Release Preview",
}
_RELEASE_PREVIEW = "Release Preview"
# ManagePreviewBuildsPolicyValue: 1 = stop preview builds at the next release.
_LEAVE_AT_NEXT_RELEASE = 1


def _as_int(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def view(host: Any) -> Optional[Dict[str, Any]]:
    """``{channel, preview_builds, leaving_at_next_release}`` for a Windows
    Insider host, else None.

    ``channel`` is None for a BranchName this table does not know (it is still
    an Insider host).  ``preview_builds`` is False only on Release Preview,
    whose builds are released, serviced builds.
    """
    if (getattr(host, "platform", None) or "").lower() != "windows":
        return None
    details = os_family.details_of(getattr(host, "os_details", None))
    raw = str(details.get("windows_insider_channel") or "").strip()
    if not raw:
        return None
    channel = _CHANNELS.get(raw.lower())
    leaving = (
        _as_int(details.get("windows_manage_preview_builds")) == 1
        and _as_int(details.get("windows_preview_builds_policy"))
        == _LEAVE_AT_NEXT_RELEASE
    )
    return {
        "channel": channel,
        "preview_builds": channel != _RELEASE_PREVIEW,
        "leaving_at_next_release": leaving,
    }
