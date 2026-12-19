# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Free the memory of swapped-out engine builds by replacing the worker.

A live swap (``engine_swap``) leaves the old build mapped: a Python
extension cannot be unloaded (``dlclose`` with anything still pointing into
the library -- a class, a function in a route, a pending callback -- crashes
the process).  The only clean way to give that memory back is a process that
never loaded the old build.  So, once the old builds a worker maps add up to
``license.engine_recycle_mb`` (default 64 MiB), or the oldest has been
retired for ``license.engine_recycle_hours`` (default 24), the worker asks
the supervisor (``startup.worker_supervisor``) to replace it:

1. it waits for a quiet moment -- no HTTP request in flight for three
   checks in a row -- for up to ``license.engine_recycle_quiet_minutes``
   (default 30), and never while a
   tick pass runs (``critical_section``), however long that takes;
2. it writes ``<pid>.recycle`` in the supervisor's directory;
3. the supervisor starts a NEW worker, waits until it serves requests, and
   only then stops this one gracefully (no new connections; requests in
   flight finish; the leader lock, if this worker held it, passes to another
   worker).  It replaces one worker at a time, so it works with a single
   worker too.

Only when the server runs under that supervisor (PostgreSQL; the default
since 2026-12-19, ``SYSMANAGE_WORKER_DIR`` set).  On SQLite two processes
cannot overlap safely, so nothing is replaced and the cost is logged once
instead: a restart frees it.
"""

import asyncio
import os
import random
import time
from typing import Optional, Tuple

from backend.config.config import get_config
from backend.licensing import engine_swap
from backend.utils.verbosity_logger import get_logger

logger = get_logger("backend.licensing.engine_recycle")

ENV_DIR = "SYSMANAGE_WORKER_DIR"
DEFAULT_RECYCLE_MB = 64.0
DEFAULT_RECYCLE_HOURS = 24.0
CHECK_SECONDS = 60.0
QUIET_SAMPLES = 3
QUIET_SAMPLE_SECONDS = 5.0
DEFAULT_QUIET_MINUTES = 30.0
REQUEST_SUFFIX = ".recycle"
READY_SUFFIX = ".ready"


def worker_dir() -> Optional[str]:
    """The supervisor's directory, or None when not run under it."""
    return os.environ.get(ENV_DIR) or None


def _setting(key: str, default: float) -> float:
    try:
        return float((get_config().get("license", {}) or {}).get(key, default))
    except (TypeError, ValueError):
        return default


def recycle_due(now: Optional[float] = None) -> Tuple[bool, str]:
    """``(due, why)``: whether this worker's old builds call for a recycle."""
    retired = engine_swap.retired_builds()
    if not retired:
        return False, ""
    now = time.time() if now is None else now
    total_mb = sum(item.rss_kb for item in retired) / 1024.0
    limit_mb = _setting("engine_recycle_mb", DEFAULT_RECYCLE_MB)
    if total_mb >= limit_mb:
        return True, (
            f"{len(retired)} retired engine build(s) hold ~{total_mb:.0f} MiB "
            f"(limit {limit_mb:.0f} MiB)"
        )
    age_hours = (now - min(item.retired_at for item in retired)) / 3600.0
    limit_hours = _setting("engine_recycle_hours", DEFAULT_RECYCLE_HOURS)
    if age_hours >= limit_hours:
        return True, (
            f"the oldest retired engine build is {age_hours:.1f} h old "
            f"(limit {limit_hours:.0f} h)"
        )
    return False, ""


def _quiet() -> bool:
    from backend.persistence.pool_watch import http_in_flight  # noqa: PLC0415
    from backend.startup.critical_section import busy  # noqa: PLC0415

    return http_in_flight() == 0 and not busy()


def quiet_wait_seconds() -> float:
    """How long to wait for a quiet moment before replacing a busy worker."""
    return (
        max(0.0, _setting("engine_recycle_quiet_minutes", DEFAULT_QUIET_MINUTES)) * 60.0
    )


async def wait_for_quiet_moment(
    max_wait: Optional[float] = None, sample: float = QUIET_SAMPLE_SECONDS
) -> None:
    """Return at a quiet moment, or after ``max_wait`` once no tick pass runs.

    A tick pass in progress always delays the return, however long."""
    from backend.startup.critical_section import busy  # noqa: PLC0415

    if max_wait is None:
        max_wait = quiet_wait_seconds()
    deadline = time.monotonic() + max_wait
    quiet = 0
    while True:
        quiet = quiet + 1 if _quiet() else 0
        if quiet >= QUIET_SAMPLES:
            return
        if time.monotonic() >= deadline and not busy():
            return
        await asyncio.sleep(sample)


def request_recycle(directory: str, why: str) -> str:
    """Ask the supervisor to replace this worker; the request file."""
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, f"{os.getpid()}{REQUEST_SUFFIX}")
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.write(why)
    os.replace(tmp, path)
    return path


def mark_ready() -> Optional[str]:
    """Tell the supervisor this worker serves requests (startup finished)."""
    directory = worker_dir()
    if not directory:
        return None
    try:
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, f"{os.getpid()}{READY_SUFFIX}")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(str(time.time()))
        return path
    except OSError as exc:
        logger.warning(
            "Could not tell the worker supervisor this worker is ready: %s", exc
        )
        return None


async def watch() -> None:
    """This worker's recycle check: ask once, when due, at a quiet moment."""
    directory = worker_dir()
    warned = False
    while True:
        await asyncio.sleep(CHECK_SECONDS * random.uniform(0.75, 1.25))  # nosec B311
        due, why = recycle_due()
        if not due:
            continue
        if directory is None:
            if not warned:
                warned = True
                logger.warning(
                    "Worker pid %d keeps old engine builds mapped (%s); this "
                    "server runs without the worker supervisor, so a restart "
                    "of SysManage frees that memory",
                    os.getpid(),
                    why,
                )
            continue
        await wait_for_quiet_moment()
        path = await asyncio.to_thread(request_recycle, directory, why)
        logger.info(
            "Worker pid %d asked to be replaced (%s): %s", os.getpid(), why, path
        )
        return
