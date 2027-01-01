# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
What the worker supervisor needs to know, worked out in a throwaway process.

The supervisor's parent process imports none of the application, so it does
not pay for the configuration, database or web stack (2026-12-19: the
parent of a single-worker server held about 270 MB, too much on a 4 GB
server).  It runs ``python -m backend.startup.worker_plan`` once at startup;
this module answers with one line of JSON on stdout, from the very same
functions the server itself uses (configuration, worker count, bind
address, database kind), and exits -- its memory goes with it.

``{"supervise": false}`` means: start the server as before, no supervisor
(SQLite, the ``engine_recycle`` server setting off, or no writable
directory).
"""

import json
import logging
import os
import sys
from typing import Optional

logger = logging.getLogger("backend.startup.worker_plan")

DEFAULT_MODULES_PATH = "/var/lib/sysmanage/modules"


def _recycle_enabled(app_config: Optional[dict]) -> bool:
    """The ``engine_recycle`` server setting (``sysmanage.yaml`` as fallback)."""
    from backend.licensing import engine_settings  # noqa: PLC0415

    return engine_settings.recycle_enabled(app_config)


def worker_dir_for(app_config: Optional[dict], sqlite: bool) -> Optional[str]:
    """The supervisor's directory, or None to run uvicorn as before.

    None on SQLite (two overlapping workers are not safe there) and when
    the ``engine_recycle`` server setting is off.  The directory sits beside the
    engines' runtime copies: ``<modules>/.runtime/workers``.
    """
    license_config = (app_config or {}).get("license", {}) or {}
    if sqlite or not _recycle_enabled(app_config):
        return None
    modules = license_config.get("modules_path", DEFAULT_MODULES_PATH)
    path = os.path.join(modules, ".runtime", "workers")
    try:
        os.makedirs(path, exist_ok=True)
    except OSError as exc:
        logger.warning("No worker supervisor (cannot create %s: %s)", path, exc)
        return None
    return path


def plan() -> dict:
    """The supervisor's plan for this server, from its own configuration."""
    # pylint: disable=import-outside-toplevel
    from backend.config import config as config_module
    from backend.config.bind_policy import resolve_api_bind_host
    from backend.persistence.db import get_database_url
    from backend.startup import workers as worker_count

    app_config = config_module.get_config()
    sqlite = get_database_url().startswith("sqlite")
    directory = worker_dir_for(app_config, sqlite)
    if not directory:
        return {"supervise": False}
    workers, why = worker_count.resolve(app_config, sqlite)
    return {
        "supervise": True,
        "workers": workers,
        "why": why,
        "host": resolve_api_bind_host(app_config),
        "port": int(app_config["api"]["port"]),
        "worker_dir": directory,
        "healthcheck_timeout": worker_count.healthcheck_timeout(app_config),
    }


def main() -> int:
    """Print the plan as the last line on stdout."""
    try:
        result = plan()
    except Exception as exc:  # pylint: disable=broad-except
        # The server then starts without a supervisor, and reports the real
        # problem (a bad configuration, say) itself.
        logger.warning("No worker supervisor: %s", exc)
        result = {"supervise": False}
    sys.stdout.write(json.dumps(result) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
