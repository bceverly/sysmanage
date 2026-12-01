# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Say what is holding the event loop when the server stops answering.

Production, 2026-12-01: the server answered nothing for four and a half
minutes (14:46:48-14:51:15) -- no request, no log line, the main thread at
100 % CPU -- then carried on as if nothing had happened.  The heartbeat
monitor marked three healthy hosts down, and nothing said what had run.

A coroutine on the loop stamps the time every second; a daemon thread
watches the stamp.  When it is ``STALL_SECONDS`` old the thread logs every
thread's stack, once per stall, and logs again when the loop is back with
how long it was gone.  Cheap (one wake-up a second), changes nothing, and the
next stall names its cause instead of leaving it to be guessed.
"""

import asyncio
import logging
import sys
import threading
import time
import traceback
from typing import Optional

logger = logging.getLogger(__name__)

STALL_SECONDS = 10.0
_BEAT_SECONDS = 1.0
_MAX_FRAMES = 40

_state = {"beat": 0.0}
_stop = threading.Event()
_task: Optional[asyncio.Task] = None
_thread: Optional[threading.Thread] = None


async def _beat() -> None:
    while True:
        _state["beat"] = time.monotonic()
        await asyncio.sleep(_BEAT_SECONDS)


def stacks(frames=None, names=None) -> str:
    """Every thread's stack, innermost frames last, as one block of text."""
    frames = frames if frames is not None else sys._current_frames()  # noqa: SLF001
    names = names or {t.ident: t.name for t in threading.enumerate()}
    parts = []
    for ident, frame in frames.items():
        lines = traceback.format_stack(frame)[-_MAX_FRAMES:]
        parts.append(
            f"--- thread {names.get(ident, '?')} ({ident}) ---\n" + "".join(lines)
        )
    return "\n".join(parts)


def check(now: float, stalled_since: Optional[float]) -> Optional[float]:
    """One look at the beat: log a stall's stacks when it starts and its
    length when it ends.  Returns when the current stall began, or None."""
    age = now - _state["beat"]
    if age >= STALL_SECONDS and stalled_since is None:
        logger.warning(
            "Event loop blocked for %.0f s: no request or task can run. "
            "Every thread's stack follows; the busy one is the cause.\n%s",
            age, stacks(),
        )  # fmt: skip
        return _state["beat"]
    if age < STALL_SECONDS and stalled_since is not None:
        logger.warning(
            "Event loop answering again after %.0f s blocked", now - stalled_since
        )
        return None
    return stalled_since


def _watch() -> None:
    stalled_since = None
    while not _stop.wait(_BEAT_SECONDS):
        try:
            stalled_since = check(time.monotonic(), stalled_since)
        except Exception:  # pylint: disable=broad-except  # never take the server down
            logger.exception("loop watchdog check failed")


def start() -> None:
    """Begin watching the running loop.  Idempotent; never raises."""
    global _task, _thread  # pylint: disable=global-statement
    try:
        _state["beat"] = time.monotonic()
        if _task is None or _task.done():
            _task = asyncio.get_running_loop().create_task(_beat())
        if _thread is None or not _thread.is_alive():
            _stop.clear()
            _thread = threading.Thread(target=_watch, name="loop-watchdog", daemon=True)
            _thread.start()
    except Exception:  # pylint: disable=broad-except
        logger.exception("loop watchdog did not start")


def stop() -> None:
    """Stop watching (shutdown)."""
    _stop.set()
    if _task is not None:
        _task.cancel()
