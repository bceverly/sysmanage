# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Microsoft Defender definition updates are not pending updates (2026-12-20).

Microsoft publishes a new Defender security-intelligence (signature) update
several times a day and Windows installs each one itself, so a Windows
host's update list always showed the next one ("Security Intelligence
Update for Microsoft Defender Antivirus - KB2267602 (Version 1.467.95.0)"):
noise.  A current agent no longer reports them; this drops the ones an
older agent still sends, so they leave the host's list on its next report.
How old the host's signatures are shows on its antivirus details instead,
flagged when stale (``api.commercial_antivirus_status``).

The same rule as the agent's ``update_detection_windows_system``: the
Windows Update classification "Definition Updates" (by its category id, the
same in every language, or its English name), else the knowledge-base
articles they ship under -- KB2267602 (Defender Antivirus), KB2461484
(Security Essentials), KB915597 (the older Windows Defender), KB2310138
(Forefront Endpoint Protection) -- or a title starting "Security
Intelligence Update for" / "Definition Update for".  Only entries from the
"Windows Update" package manager are considered.
"""

import re
from typing import Any, Dict, Iterable, List

PACKAGE_MANAGER = "windows update"
CATEGORY_ID = "e0789628-ce08-4437-be74-2495b842f43b"
CATEGORY_NAME = "definition updates"
_KB = re.compile(r"\bKB(?:2267602|2461484|915597|2310138)\b", re.IGNORECASE)
_TITLE = re.compile(r"^(?:Security Intelligence|Definition) Update for ", re.IGNORECASE)


def _definition_category(category: Any) -> bool:
    if not isinstance(category, dict):
        return False
    if str(category.get("Id") or "").strip().lower() == CATEGORY_ID:
        return True
    return str(category.get("Name") or "").strip().lower() == CATEGORY_NAME


def _categories(value: Any) -> Iterable[Any]:
    if isinstance(value, dict):
        return [value]
    return value if isinstance(value, list) else []


def is_definition_update(package_update: Any) -> bool:
    """Is this reported update a Defender definition update?"""
    if not isinstance(package_update, dict):
        return False
    manager = str(package_update.get("package_manager") or "").strip().lower()
    if manager != PACKAGE_MANAGER:
        return False
    if any(map(_definition_category, _categories(package_update.get("categories")))):
        return True
    name = str(package_update.get("package_name") or "")
    return bool(_KB.search(name) or _TITLE.match(name))


def without_definition_updates(updates: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """``updates`` without Defender definition updates, in order."""
    return [update for update in updates if not is_definition_update(update)]
