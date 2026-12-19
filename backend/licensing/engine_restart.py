# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Which Pro+ engine build this process runs, against the one on disk.

An engine update swaps the files in ``<modules>/<code>_<pyver>/``.  The server
loads every engine from a per-build runtime copy (``engine_runtime``), so a
newer build on disk can be loaded while the server runs: ``engine_swap``
does that, in every worker, within minutes (ROADMAP 28.x, 2026-12-19).  This
module is the per-process record it works from: for each engine, the live
directory it came from, the copy actually mapped, the version and the
build's fingerprint (a digest of its signed manifest).

Before 2026-12-19 a re-import from the same path returned the code already
mapped, so a downloaded update only ran after a restart (proven 2026-12-05;
production ran vuln_engine 2.0.49 for hours with 2.0.50 on disk).  A restart
is now needed only when a swap is refused for a reason only a restart (or an
operator) can fix -- ``block`` records that, and ``pending_restart`` reports
exactly those engines, with the reason, for the UI banner.  Where nothing
swaps engines at all (operator tooling, which never starts the watcher), any
difference is reported as before.

Multi-worker (22.2): every uvicorn worker imports its own engines, so the
record is per process, while the on-disk build is shared.  Whichever worker
answers, it reports what IT runs against what is installed.
"""

import os
from dataclasses import dataclass
from threading import RLock
from typing import Any, Dict, List, Optional, Tuple

from backend.licensing import engine_runtime
from backend.licensing.engine_compat import installed_version
from backend.utils.verbosity_logger import get_logger

logger = get_logger("backend.licensing.engine_restart")


@dataclass(frozen=True)
class EngineRestartPending:
    """An engine whose newer build on disk only a restart will load."""

    code: str
    loaded_version: str
    available_version: str
    reason: str = ""


@dataclass(frozen=True)
class LoadedEngine:
    """The build of one engine this process actually runs."""

    path: str
    version: Optional[str]
    live_dir: str
    fingerprint: Optional[str]


class _LoadedRegistry:
    """Per-process record of the engine builds actually loaded."""

    def __init__(self) -> None:
        self._lock = RLock()
        self._loaded: Dict[str, LoadedEngine] = {}
        # code -> (fingerprint refused, reason): a swap only a restart fixes.
        self._blocked: Dict[str, Tuple[Optional[str], str]] = {}
        self.live_swap = False

    def note(self, code: str, entry: LoadedEngine) -> None:
        with self._lock:
            known = self._loaded.get(code)
            if known is not None and known.path == entry.path:
                return  # same file: the process still runs what it first loaded
            self._loaded[code] = entry
            self._blocked.pop(code, None)

    def get(self, code: str) -> Optional[LoadedEngine]:
        with self._lock:
            return self._loaded.get(code)

    def items(self) -> List[tuple]:
        with self._lock:
            return list(self._loaded.items())

    def block(self, code: str, digest: Optional[str], reason: str) -> None:
        with self._lock:
            self._blocked[code] = (digest, reason)

    def blocked(self, code: str) -> Optional[Tuple[Optional[str], str]]:
        with self._lock:
            return self._blocked.get(code)

    def reset(self) -> None:
        with self._lock:
            self._loaded.clear()
            self._blocked.clear()
            self.live_swap = False


_registry = _LoadedRegistry()


def note_loaded(
    code: str,
    file_path: str,
    module: Any = None,
    live_dir: Optional[str] = None,
) -> None:
    """Record that this process imported ``code`` from ``file_path``.

    Called right after the import.  ``live_dir`` is the installed directory
    the file was copied from (the file's own directory when it was loaded in
    place).  The version is the bundle's ``metadata.json`` beside the file
    (what was just mapped), or the module's own ``__version__``.
    """
    path = os.path.realpath(file_path)
    loaded_dir = os.path.dirname(path)
    version = installed_version(loaded_dir)
    if version is None and module is not None:
        found = getattr(module, "__version__", None)
        version = str(found) if found else None
    _registry.note(
        code,
        LoadedEngine(
            path=path,
            version=version,
            live_dir=os.path.realpath(live_dir) if live_dir else loaded_dir,
            fingerprint=engine_runtime.fingerprint(loaded_dir),
        ),
    )


def loaded(code: str) -> Optional[LoadedEngine]:
    """The build of ``code`` this process runs, or None."""
    return _registry.get(code)


def loaded_items() -> List[Tuple[str, LoadedEngine]]:
    """Every engine this process loaded, as ``(code, LoadedEngine)``."""
    return _registry.items()


def changed_on_disk() -> List[Tuple[str, LoadedEngine, str]]:
    """``(code, loaded, disk fingerprint)`` for every engine whose installed
    build differs from the one this process runs.  Reads one small file per
    engine: call it off the event loop."""
    changed = []
    for code, entry in sorted(_registry.items()):
        if not entry.fingerprint:
            continue
        on_disk = engine_runtime.fingerprint(entry.live_dir)
        if on_disk and on_disk != entry.fingerprint:
            changed.append((code, entry, on_disk))
    return changed


def block(code: str, digest: Optional[str], reason: str) -> None:
    """The build ``digest`` of ``code`` cannot be swapped in: say why."""
    _registry.block(code, digest, reason)


def blocked_reason(code: str, digest: Optional[str]) -> Optional[str]:
    """Why build ``digest`` of ``code`` was refused, or None."""
    found = _registry.blocked(code)
    if found is None or found[0] != digest:
        return None
    return found[1]


def set_live_swap(active: bool) -> None:
    """Whether this process swaps newer builds in while it runs."""
    _registry.live_swap = active


def pending_restart() -> List[EngineRestartPending]:
    """Engines whose newer build on disk only a restart of SysManage loads.

    With live swapping on, that is only a build a swap refused (``block``);
    a build simply waiting for the next check is not reported, because no
    restart is needed for it.  Without live swapping, every difference.
    """
    pending = []
    for code, entry in sorted(_registry.items()):
        if not entry.version:
            continue
        digest = engine_runtime.fingerprint(entry.live_dir)
        if not digest or digest == entry.fingerprint:
            continue
        reason = blocked_reason(code, digest)
        if _registry.live_swap and reason is None:
            continue
        on_disk = installed_version(entry.live_dir) or entry.version
        pending.append(
            EngineRestartPending(
                code=code,
                loaded_version=entry.version,
                available_version=on_disk,
                reason=reason or "",
            )
        )
    return pending


def log_pending_restart() -> List[EngineRestartPending]:
    """One WARNING naming every engine only a restart would update (none if
    none).  Called at the end of each update pass."""
    pending = pending_restart()
    if pending:
        logger.warning(
            "Engine updates downloaded but not running: %s. "
            "Restart SysManage to load them.",
            ", ".join(
                f"{item.code} {item.loaded_version} -> {item.available_version}"
                + (f" ({item.reason})" if item.reason else "")
                for item in pending
            ),
        )
    return pending


def reset() -> None:
    """Forget every recorded load (a fresh process; for tests)."""
    _registry.reset()
