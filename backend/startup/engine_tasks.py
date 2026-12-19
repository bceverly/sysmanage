# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Background tasks that run a Pro+ engine's own code, restartable on a swap.

Some engines hand the server a coroutine that IS the engine's loop -- the
alert evaluator, report / retention / rotation schedulers, the automation
and fleet schedule dispatchers, the federation push and sync workers, the
multi-tenancy backup orchestrator, the CVE refresh scheduler.  Such a task
keeps running the code of the build that created it, so a live engine swap
(``engine_swap``) must stop it and start the new build's.

Every such task is started through ``start(code, key, starter, tasks)``:
``starter`` builds the task from whatever module ``module_loader`` gives NOW
(None when the engine does not provide one).  On a swap of ``code`` each of
its tasks is cancelled and awaited -- the old loop is fully stopped before
the new one starts, so no tick ever runs twice -- then started again.  The
lifespan's ``tasks`` dict gets the new task under the same key, so shutdown
cancels the running one.

Ticks the OSS server owns (backup, advisory, compliance, the air-gap ticks,
...) look the engine up through ``module_loader.get_module`` on every pass,
so they pick up a swapped build by themselves and are not registered here.
"""

import asyncio
from typing import Callable, Dict, List, Optional

from backend.utils.verbosity_logger import get_logger

logger = get_logger("backend.startup.engine_tasks")

STOP_TIMEOUT_SECONDS = 30.0


class _Entry:  # pylint: disable=too-few-public-methods
    def __init__(self, key: str, starter: Callable, tasks: Optional[dict]):
        self.key = key
        self.starter = starter
        self.tasks = tasks
        self.task = None


_entries: Dict[str, List[_Entry]] = {}


def _run(entry: _Entry):
    task = entry.starter()
    entry.task = task
    if entry.tasks is not None and task is not None:
        entry.tasks[entry.key] = task
    return task


def start(code: str, key: str, starter: Callable, tasks: Optional[dict] = None):
    """Start an engine task now and remember how to restart it; the task."""
    entry = _Entry(key, starter, tasks)
    _entries.setdefault(code, []).append(entry)
    return _run(entry)


async def _stop(entry: _Entry) -> None:
    task = entry.task
    if task is None or task.done():
        return
    task.cancel()
    try:
        await asyncio.wait_for(
            asyncio.gather(task, return_exceptions=True), STOP_TIMEOUT_SECONDS
        )
    except asyncio.TimeoutError:
        logger.warning("%s did not stop within %.0f s", entry.key, STOP_TIMEOUT_SECONDS)


async def restart(code: str) -> int:
    """Stop every task of engine ``code`` and start it from the loaded build.

    Returns how many were started again.  A task that fails to start is
    logged; the others still restart."""
    started = 0
    for entry in _entries.get(code, []):
        await _stop(entry)
        try:
            if _run(entry) is not None:
                started += 1
        except Exception:  # pylint: disable=broad-except
            logger.exception("Could not restart %s after the %s swap", entry.key, code)
    if started:
        logger.info("Restarted %d background task(s) of %s", started, code)
    return started


async def on_swap(code: str, _old, _new) -> None:
    """``engine_swap`` hook: the engine's own loops follow the new build."""
    await restart(code)


def registered(code: str) -> List[str]:
    """The task keys registered for ``code``."""
    return [entry.key for entry in _entries.get(code, [])]


def reset() -> None:
    """Forget every registration (tests)."""
    _entries.clear()
