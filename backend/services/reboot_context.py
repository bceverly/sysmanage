# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""What a host's "reboot required" means, on its own page (2026-12-01).

The flag reached the UI without its reason ("Kernel 7.0.0-44-generic is
installed; 7.0.0-30-generic is running", t14 that morning) and without the
Livepatch state beside it -- the thing that says whether the reboot can wait
for its maintenance window (Livepatch is applying the running kernel's
fixes) or should not.  One host's page reads the host's Ubuntu Pro row;
the host list does not, so it costs no query per row.
"""

from typing import Any, Dict

from backend.persistence import models
from backend.services import agent_activity


def livepatch(session, host) -> Dict[str, Any]:
    """``{"livepatch": {...}}`` when Livepatch is on, else ``{"livepatch": None}``."""
    info = (
        session.query(models.UbuntuProInfo)
        .filter(models.UbuntuProInfo.host_id == host.id)
        .first()
    )
    if info is None or not info.livepatch_enabled:
        return {"livepatch": None}
    return {
        "livepatch": {
            "patch_state": info.livepatch_patch_state,
            "check_state": info.livepatch_check_state,
            "kernel": info.livepatch_kernel,
        }
    }


def deferral(host) -> Dict[str, Any]:
    """``{"reboot_deferred": {...}}`` while the host's agent holds a reboot
    for a running backup job (2026-12-20), else ``{"reboot_deferred": None}``:
    the page says "Reboot waiting for ..." rather than nothing happening."""
    return {"reboot_deferred": agent_activity.reboot_deferred(host)}
