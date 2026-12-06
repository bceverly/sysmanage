# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Which Pro+ engines this process runs an OLDER version of than the one on disk.

An engine update swaps the files in ``<modules>/<code>_<pyver>/`` and then
re-imports ``<code>.so`` from the SAME path.  That re-import does not run the
new code: the dynamic loader hands back the library this process already
mapped (and CPython's extension cache does the same), so the old engine keeps
running until the process restarts.  Proven 2026-12-05 with two tiny Cython
modules, and seen in production the same day: the server ran vuln_engine
2.0.49 for hours with 2.0.50 on disk, and nothing said so.

This module does not try to hot-load (it cannot) or restart anything.  It
records, per engine, the version this PROCESS actually loaded -- the first
load from a given file, read from the bundle's ``metadata.json`` at that
moment -- and compares it with the version on disk now.  A later load from
the same file is a no-op as far as running code goes, so it does not change
what was recorded.  A load from a different file really does map new code,
so that one replaces the record.

Multi-worker (22.2): every uvicorn worker imports its own engines, so the
record is per process, while the on-disk version is shared.  Whichever worker
answers, it reports what IT runs against what is installed.
"""

import os
from dataclasses import dataclass
from threading import RLock
from typing import Any, Dict, List, Optional

from backend.licensing.engine_compat import installed_version
from backend.utils.verbosity_logger import get_logger

logger = get_logger("backend.licensing.engine_restart")


@dataclass(frozen=True)
class EngineRestartPending:
    """An engine whose newer version on disk only a restart will load."""

    code: str
    loaded_version: str
    available_version: str


@dataclass(frozen=True)
class _LoadedEngine:
    path: str
    version: Optional[str]


class _LoadedRegistry:
    """Per-process record of the engine versions actually loaded."""

    def __init__(self) -> None:
        self._lock = RLock()
        self._loaded: Dict[str, _LoadedEngine] = {}

    def note(self, code: str, path: str, version: Optional[str]) -> None:
        with self._lock:
            known = self._loaded.get(code)
            if known is not None and known.path == path:
                return  # same file: the process still runs what it first loaded
            self._loaded[code] = _LoadedEngine(path=path, version=version)

    def items(self) -> List[tuple]:
        with self._lock:
            return list(self._loaded.items())

    def reset(self) -> None:
        with self._lock:
            self._loaded.clear()


_registry = _LoadedRegistry()


def note_loaded(code: str, file_path: str, module: Any = None) -> None:
    """Record that this process imported ``code`` from ``file_path``.

    Called right after the import.  The version is the bundle's
    ``metadata.json`` beside the file (what was just mapped), or the module's
    own ``__version__`` when the bundle has no metadata.
    """
    path = os.path.realpath(file_path)
    version = installed_version(os.path.dirname(path))
    if version is None and module is not None:
        found = getattr(module, "__version__", None)
        version = str(found) if found else None
    _registry.note(code, path, version)


def pending_restart() -> List[EngineRestartPending]:
    """Engines whose on-disk version differs from the one this process runs."""
    pending = []
    for code, loaded in sorted(_registry.items()):
        if not loaded.version:
            continue
        on_disk = installed_version(os.path.dirname(loaded.path))
        if on_disk and on_disk != loaded.version:
            pending.append(
                EngineRestartPending(
                    code=code,
                    loaded_version=loaded.version,
                    available_version=on_disk,
                )
            )
    return pending


def log_pending_restart() -> List[EngineRestartPending]:
    """One WARNING naming every engine a restart would update (none if none).

    Called once at the end of each update pass, so it repeats only as often
    as the update check runs (once a day), not on every status poll.
    """
    pending = pending_restart()
    if pending:
        logger.warning(
            "Engine updates downloaded but not running: %s. "
            "Restart SysManage to load them.",
            ", ".join(
                f"{item.code} {item.loaded_version} -> {item.available_version}"
                for item in pending
            ),
        )
    return pending


def reset() -> None:
    """Forget every recorded load (a fresh process; for tests)."""
    _registry.reset()
