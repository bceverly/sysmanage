# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The explicit development mode (ROADMAP 28.28).

``sysmanage-dev.yaml.example`` ships in the source tree with a fixed
``jwt_secret``, so anyone who has read it can sign login tokens for a server
running on it.  The config loader used to fall back to that file whenever
``/etc/sysmanage.yaml`` and ``sysmanage-dev.yaml`` were missing, which a
packaged server started from the wrong directory (or with its config
removed) could do without anyone noticing.

Now the example is only ever read when the developer asks for it by setting
``SYSMANAGE_DEV_MODE=1`` (the test suites set it themselves).  The same
switch is the only thing that lets a server start on a published
``jwt_secret`` (``backend/startup/jwt_secret_guard.py``).

No imports from the rest of ``backend``: ``config.py`` reads this at import.
"""

import os

DEV_MODE_ENV = "SYSMANAGE_DEV_MODE"
DEV_CONFIG = "sysmanage-dev.yaml"
DEV_EXAMPLE_CONFIG = "sysmanage-dev.yaml.example"

_TRUE = frozenset(("1", "true", "yes", "on"))


def dev_mode_enabled() -> bool:
    """True only when ``SYSMANAGE_DEV_MODE`` is set to 1 / true / yes / on."""
    return os.environ.get(DEV_MODE_ENV, "").strip().lower() in _TRUE


def missing_config_message(system_path: str) -> str:
    """What to print when there is no config and only the example remains."""
    return (
        f"ERROR: SysManage found no configuration file ({system_path} does not "
        "exist).\n"
        f"It did not fall back to {DEV_EXAMPLE_CONFIG}: that file is a "
        "development example with a published jwt_secret, and it is only read "
        f"when {DEV_MODE_ENV}=1 is set.\n"
        "This is a setup problem on this machine, not a bug in SysManage.\n"
        "To fix it:\n"
        f"  1. On a server: create {system_path} (sudo cp sysmanage.yaml.example "
        f"{system_path}, then sudo vim {system_path}), or reinstall the "
        "package, which creates it with generated secrets.\n"
        f"  2. In a source checkout for development: cp {DEV_EXAMPLE_CONFIG} "
        f"{DEV_CONFIG} and give it your own jwt_secret, or run with "
        f"{DEV_MODE_ENV}=1 to use the example as it is.\n"
        "  3. Start the server again."
    )


def resolve_fallback_config(system_path: str) -> str:
    """The config file to read when ``system_path`` does not exist.

    ``sysmanage-dev.yaml`` (a developer's own copy) is always allowed; the
    example only in development mode.  Returns ``system_path`` unchanged when
    neither applies, so the caller reports the missing file.
    """
    if os.path.exists(DEV_CONFIG):
        return DEV_CONFIG
    if os.path.exists(DEV_EXAMPLE_CONFIG) and dev_mode_enabled():
        return DEV_EXAMPLE_CONFIG
    return system_path
