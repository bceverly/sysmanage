# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
The live engine update settings, read from the Settings database.

``sysmanage.yaml`` is for bootstrap only (docs/planning/config-classification.md);
these are operational, so since 2026-12-26 (Bryan) they are server settings
edited in Settings > Configuration > "Pro+ engine updates" and stored in the
``server_configuration.settings`` bag.  A value still set under ``license:``
in ``sysmanage.yaml`` is the fallback until one is saved in the database, so
an existing install keeps its tuning (``settings_service`` logs once that it
came from the file).

The database keys are the old YAML names, so the two never disagree about
what a value means.
"""

from typing import Any, Optional

from backend.config import settings_service
from backend.config.config import get_config

# key -> (default, the smallest value Settings accepts).  ``engine_recycle``
# is a switch.
NUMBERS = {
    "engine_swap_check_minutes": (3, 1),
    "engine_swap_drain_seconds": (600, 0),
    "engine_recycle_mb": (64, 1),
    "engine_recycle_hours": (24, 1),
    "engine_recycle_quiet_minutes": (30, 0),
}
RECYCLE = "engine_recycle"
KEYS = tuple(NUMBERS) + (RECYCLE,)


def _yaml(key: str, app_config: Optional[dict] = None) -> Any:
    config = app_config if app_config is not None else get_config()
    return ((config or {}).get("license", {}) or {}).get(key)


def value(key: str, app_config: Optional[dict] = None) -> Any:
    """The raw setting: the database first, then ``license.<key>`` in the YAML."""
    default = True if key == RECYCLE else NUMBERS[key][0]
    return settings_service.get_setting(
        key,
        lambda: _yaml(key, app_config),
        default=default,
        yaml_path=("license", key),
    )


def number(key: str) -> float:
    """A numeric setting, never negative; the default if unreadable.

    (Settings refuses values below each minimum; a hand-edited YAML value is
    taken as given, as before.)"""
    default = NUMBERS[key][0]
    try:
        found = float(value(key))
    except (TypeError, ValueError):
        return float(default)
    return max(0.0, found)


def recycle_enabled(app_config: Optional[dict] = None) -> bool:
    """Whether workers holding old engine builds are replaced (default on).

    Only ``false`` (or ``"false"``) turns it off.  Read once, when the server
    starts its worker supervisor: a change applies at the next restart."""
    found = value(RECYCLE, app_config)
    if isinstance(found, str):
        return found.strip().lower() not in ("false", "0", "no", "off")
    return found is not False
