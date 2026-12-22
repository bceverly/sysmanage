# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Swap a newer Pro+ engine build in while the server runs -- no restart.

Bryan, 2026-12-19: "this 'you have to bounce the server twice' to pick up new
modules for pro+ is untenable."  The server started on the cached engine, the
background update then downloaded a newer one, and only another restart ran
it.

HOW IT WORKS
------------
* The license-server download stays ONE fetch per server: the update loop
  runs on the leader worker only (``license_service``).
* Every worker runs ``watch``: every few minutes (``license.
  engine_swap_check_minutes``, jittered; at once when its own download just
  finished) it compares the fingerprint of each engine it loaded with the
  build installed on disk -- one small file read per engine, off the event
  loop.
* A changed engine is swapped by ``swap_engine``:
    1. a runtime copy of the new build is made and verified by the same
       signature gate every load passes (``ModuleLoader.verify_engine_file``);
    2. the build is asked in a child process which database revision it needs
       (``engine_compat.probe_required_revision``): one this server does not
       ship, or one the database has not reached, keeps the old build running
       and records why (a migration-pending build is retried every 30 min);
    3. it is imported from its own path -- new code, same module name -- and
       its translator is bound;
    4. it replaces the old module for ``module_loader.get_module`` and
       ``sys.modules``, and the registered hooks move everything else across:
       its routes (``proplus_route_swap``), its background tasks
       (``startup.engine_tasks``), the multi-tenancy seam, and the OSS state
       that held engine objects.  A hook that cannot complete raises
       ``SwapAborted``; the old build is then put back everywhere.
    5. requests already running on the old code finish on it; the old module
       gets ``on_unload()`` (when it has one) after a drain period
       (``license.engine_swap_drain_seconds``), which is how the multi-tenancy
       engine's per-tenant pools and leases are released.

A mapped library cannot be unloaded (``dlclose`` on a Python extension that
anything still references crashes the process), so each swap leaves the old
build mapped.  ``retired_builds`` records its cost, and ``engine_recycle``
replaces the worker, with no downtime, once that adds up.
"""

import asyncio
import contextlib
import inspect
import os
import random
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from sqlalchemy.orm import sessionmaker

from backend.config.config import get_config
from backend.licensing import engine_compat, engine_restart, engine_runtime
from backend.utils.verbosity_logger import get_logger

logger = get_logger("backend.licensing.engine_swap")

DEFAULT_CHECK_MINUTES = 3.0
MIN_CHECK_SECONDS = 30.0
DEFAULT_DRAIN_SECONDS = 600.0
RETRY_REFUSED_SECONDS = 1800.0
_SPREAD = 0.25

STATE_SWAPPED = "swapped"
STATE_REFUSED = "refused"


# Why a swap was refused: codes the UI translates (the log has the detail).
REASON_NOT_INSTALLED = "not_installed"
REASON_COPY_FAILED = "copy_failed"
REASON_SIGNATURE = "signature"
REASON_SERVER_TOO_OLD = "server_too_old"
REASON_MIGRATION_PENDING = "migration_pending"
REASON_IMPORT_FAILED = "import_failed"
REASON_ROUTES_FAILED = "routes_failed"
REASON_SEAM_FAILED = "seam_failed"
# A validly signed build OLDER than one this server already ran
# (engine_floor): refused by the live swap and by the download.
REASON_DOWNGRADE = "downgrade"
# Only a restart (which loads in place when no copy can be made) helps here.
_RESTART_HELPS = (REASON_COPY_FAILED,)


class SwapAborted(Exception):
    """A swap step failed; the old build stays.  ``reason`` is one of the
    REASON_* codes, the message the detail for the log."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(detail or reason)
        self.reason = reason


@dataclass(frozen=True)
class SwapRecord:
    """The last swap attempt of one engine in this worker."""

    code: str
    from_version: str
    to_version: str
    state: str
    reason: str
    detail: str
    at: str
    pid: int


@dataclass(frozen=True)
class RetiredBuild:
    """An old build still mapped in this worker after a swap."""

    code: str
    version: str
    path: str
    rss_kb: int
    retired_at: float


class _State:  # pylint: disable=too-few-public-methods
    """This worker's swap state (one per process)."""

    def __init__(self) -> None:
        self.hooks: List[Callable] = []
        self.records: Dict[str, SwapRecord] = {}
        self.retired: List[RetiredBuild] = []
        self.refused: Dict[str, Tuple[str, float]] = {}
        self.old_modules: List[Any] = []  # kept alive: their code is mapped
        self.unload_tasks: set = set()
        self.wake: Optional[asyncio.Event] = None
        self.lock: Optional[asyncio.Lock] = None


_state = _State()


def register_hook(hook: Callable) -> None:
    """Call ``hook(code, old_module, new_module)`` on every swap (sync or
    async).  It moves one piece of server state from the old module to the
    new; raising ``SwapAborted`` undoes the swap."""
    if hook not in _state.hooks:
        _state.hooks.append(hook)


def request_check() -> None:
    """Check for changed engines now rather than at the next interval."""
    if _state.wake is not None:
        _state.wake.set()


def swap_records() -> List[SwapRecord]:
    """The last swap attempt per engine in this worker."""
    return [_state.records[code] for code in sorted(_state.records)]


def retired_builds() -> List[RetiredBuild]:
    """Old builds this worker still maps."""
    return list(_state.retired)


def _license_config() -> dict:
    return get_config().get("license", {}) or {}


def check_interval_seconds() -> float:
    """``license.engine_swap_check_minutes`` (default 3) in seconds."""
    try:
        minutes = float(
            _license_config().get("engine_swap_check_minutes", DEFAULT_CHECK_MINUTES)
        )
    except (TypeError, ValueError):
        minutes = DEFAULT_CHECK_MINUTES
    return max(MIN_CHECK_SECONDS, minutes * 60.0)


def drain_seconds() -> float:
    """How long an old build's requests get before ``on_unload``."""
    try:
        return max(
            0.0,
            float(
                _license_config().get(
                    "engine_swap_drain_seconds", DEFAULT_DRAIN_SECONDS
                )
            ),
        )
    except (TypeError, ValueError):
        return DEFAULT_DRAIN_SECONDS


def _jittered(seconds: float) -> float:
    return seconds * random.uniform(1 - _SPREAD, 1 + _SPREAD)  # nosec B311


def _loader():
    from backend.licensing.module_loader import (
        module_loader,
    )  # noqa: PLC0415  (import cycle)

    return module_loader


async def watch() -> None:
    """This worker's watcher: swap in changed engines until cancelled."""
    engine_restart.set_live_swap(True)
    _state.wake = asyncio.Event()
    logger.info(
        "Live engine swap on (worker pid %d): checking every ~%.0f s",
        os.getpid(),
        check_interval_seconds(),
    )
    try:
        while True:
            # Woken early, or the interval ran out: check either way.
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(
                    _state.wake.wait(), timeout=_jittered(check_interval_seconds())
                )
            _state.wake.clear()
            try:
                await check_now()
            except Exception:  # pylint: disable=broad-except
                logger.exception("Engine swap check failed; will retry")
    finally:
        engine_restart.set_live_swap(False)
        _state.wake = None


async def check_now() -> List[str]:
    """Swap in every engine whose installed build changed; the codes swapped."""
    changed = await asyncio.to_thread(_changed_with_stamps)
    swapped = []
    for code, entry, digest, stamp in changed:
        if _recently_refused(code, stamp):
            continue
        if await swap_engine(code, entry, digest, stamp):
            swapped.append(code)
    await asyncio.to_thread(_cleanup_copies)
    return swapped


def _changed_with_stamps() -> List[Tuple[str, Any, str, str]]:
    """``changed_on_disk`` plus a stamp of each changed install (a thread)."""
    return [
        (code, entry, digest, engine_runtime.dir_stamp(entry.live_dir))
        for code, entry, digest in engine_restart.changed_on_disk()
    ]


def _recently_refused(code: str, stamp: str) -> bool:
    """Refused within the last 30 min, and not a byte of the install changed."""
    found = _state.refused.get(code)
    return (
        found is not None
        and found[0] == stamp
        and time.monotonic() - found[1] < RETRY_REFUSED_SECONDS
    )


def _cleanup_copies() -> None:
    for code, entry in engine_restart.loaded_items():
        engine_runtime.cleanup(code, entry.live_dir)


async def swap_engine(code: str, entry, digest: str, stamp: str = "") -> bool:
    """Swap the installed build of ``code`` in for ``entry``; True on success."""
    if _state.lock is None:
        _state.lock = asyncio.Lock()
    async with _state.lock:
        loader = _loader()
        old = loader.get_module(code)
        if old is None:
            return False
        try:
            new, path, rss_kb = await asyncio.to_thread(_prepare, loader, code, entry)
        except SwapAborted as exc:
            _refused(code, entry, (digest, stamp or digest), exc)
            return False
        _install(loader, code, new, path, entry.live_dir)
        try:
            await _run_hooks(code, old, new)
        except SwapAborted as exc:
            _install(loader, code, old, entry.path, entry.live_dir)
            await _run_hooks(code, new, old, best_effort=True)
            _refused(code, entry, (digest, stamp or digest), exc)
            return False
        _retire(code, old, entry, rss_kb)
        loader.note_engine_loaded(code, path)
        _record(code, entry.version, _version_of(new, path), STATE_SWAPPED)
        logger.info(
            "Pro+ engine %s swapped live: %s -> %s (worker pid %d; the old "
            "build stays mapped, %d KiB resident)",
            code,
            entry.version or "?",
            _version_of(new, path),
            os.getpid(),
            rss_kb,
        )
        return True


def _version_of(module: Any, path: str) -> str:
    return engine_compat.installed_version(os.path.dirname(path)) or str(
        getattr(module, "__version__", "") or "?"
    )


def _prepare(loader, code: str, entry) -> Tuple[Any, str, int]:
    """Copy, verify, check and import the installed build (worker thread)."""
    live_so = engine_compat.compiled_module_in(entry.live_dir)
    if live_so is None:
        raise SwapAborted(REASON_NOT_INSTALLED, "no compiled engine is installed")
    try:
        copy_so = engine_runtime.prepare_copy(code, live_so)
    except (OSError, ValueError) as exc:
        raise SwapAborted(
            REASON_COPY_FAILED, f"could not copy the new build: {exc}"
        ) from exc
    refusal = loader.engine_refusal(code, copy_so)
    if refusal == REASON_DOWNGRADE:
        raise SwapAborted(
            REASON_DOWNGRADE, "the new build is older than the one running"
        )
    if refusal:
        raise SwapAborted(
            REASON_SIGNATURE, "the new build failed signature verification"
        )
    _check_schema(loader, code, copy_so)
    before = engine_runtime.current_rss_kb() or 0
    try:
        module = loader._exec_engine(code, copy_so)  # pylint: disable=protected-access
    except Exception as exc:  # pylint: disable=broad-except
        raise SwapAborted(
            REASON_IMPORT_FAILED, f"the new build did not import: {exc}"
        ) from exc
    after = engine_runtime.current_rss_kb() or before
    # What keeping the OLD build costs: its resident pages (exact on Linux),
    # else what importing a build of the same engine just cost.
    old_pages = engine_runtime.mapped_rss_kb(entry.path)
    return module, copy_so, old_pages if old_pages else max(0, after - before)


def _check_schema(loader, code: str, copy_so: str) -> None:
    """Refuse a build whose database revision this server cannot satisfy.

    Asked of the build in a child process, so a refused build is never
    mapped here."""
    from backend.licensing import migration_compat  # noqa: PLC0415
    from backend.persistence import db as db_module  # noqa: PLC0415

    required = engine_compat.probe_required_revision(copy_so, code)
    if not required:
        return
    cfg = loader._get_alembic_cfg_path()  # pylint: disable=protected-access
    if migration_compat.is_known_revision(required, cfg) is False:
        raise SwapAborted(
            REASON_SERVER_TOO_OLD,
            f"the new build needs a newer SysManage server (migration {required})",
        )
    with sessionmaker(bind=db_module.get_engine())() as session:
        current = migration_compat.get_current_oss_revision(session)
    if not migration_compat.is_at_or_above(current, required, cfg):
        raise SwapAborted(
            REASON_MIGRATION_PENDING,
            f"the new build waits for database migration {required} "
            f"(the database is at {current or 'none'})",
        )


def _install(loader, code: str, module: Any, path: str, live_dir: str) -> None:
    """Make ``module`` the one ``get_module(code)`` and ``sys.modules`` give."""
    loader._inject_module_translator(  # pylint: disable=protected-access
        code, module, path
    )
    loader._loaded_modules[code] = module  # pylint: disable=protected-access
    sys.modules[code] = module
    engine_restart.note_loaded(code, path, module, live_dir=live_dir)


async def _run_hooks(code: str, old: Any, new: Any, best_effort: bool = False):
    # A snapshot: a hook awaits, and a module loaded meanwhile may register
    # another, which must not run in the middle of this swap.
    for hook in list(_state.hooks):  # NOSONAR - the copy is the point, see above
        try:
            result = hook(code, old, new)
            if inspect.isawaitable(result):
                await result
        except SwapAborted:
            if not best_effort:
                raise
            logger.exception("Undoing the %s swap: a hook failed", code)
        except Exception:  # pylint: disable=broad-except
            logger.exception("Engine swap hook %r failed for %s", hook, code)


def _retire(code: str, old: Any, entry, rss_kb: int) -> None:
    _state.old_modules.append(old)
    _state.retired.append(
        RetiredBuild(
            code=code,
            version=entry.version or "?",
            path=entry.path,
            rss_kb=rss_kb,
            retired_at=time.time(),
        )
    )
    task = asyncio.create_task(_unload_later(code, old))
    _state.unload_tasks.add(task)
    task.add_done_callback(_state.unload_tasks.discard)


async def _unload_later(code: str, old: Any) -> None:
    """After the drain period, let the old build release what it holds."""
    await asyncio.sleep(drain_seconds())
    await asyncio.to_thread(release_module, code, old)


def release_module(code: str, old: Any) -> None:
    """``old.on_unload()`` if the engine has one; the multi-tenancy engine's
    pools and leases otherwise.  Never raises."""
    try:
        on_unload = getattr(old, "on_unload", None)
        if callable(on_unload):
            on_unload()
        elif code == "multitenancy_engine":
            from backend.multitenancy import bridge  # noqa: PLC0415

            bridge.release_module_engines(old)
        else:
            return
        logger.info("Released the old %s build's resources", code)
    except Exception:  # pylint: disable=broad-except
        logger.exception("Releasing the old %s build failed", code)


def _refused(code: str, entry, keys: Tuple[str, str], exc: SwapAborted) -> None:
    digest, stamp = keys
    _state.refused[code] = (stamp, time.monotonic())
    if exc.reason in _RESTART_HELPS:
        engine_restart.block(code, digest, exc.reason)
    on_disk = engine_compat.installed_version(entry.live_dir) or "?"
    _record(code, entry.version, on_disk, STATE_REFUSED, exc.reason, str(exc))
    logger.warning(
        "Pro+ engine %s %s -> %s NOT swapped in (worker pid %d): %s. "
        "The running build stays in use.",
        code,
        entry.version or "?",
        on_disk,
        os.getpid(),
        exc,
    )


def _record(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    code, from_version, to_version, state: str, reason: str = "", detail: str = ""
) -> None:
    _state.records[code] = SwapRecord(
        code=code,
        from_version=from_version or "?",
        to_version=to_version or "?",
        state=state,
        reason=reason,
        detail=detail,
        at=datetime.now(timezone.utc).isoformat(),
        pid=os.getpid(),
    )


def record_refusal(code: str, current, offered, detail: str) -> None:
    """A downgrade refused outside a swap (the download), for the banner."""
    _record(code, current, offered, STATE_REFUSED, REASON_DOWNGRADE, detail)


def reset() -> None:
    """Forget this worker's swap state (tests)."""
    hooks = list(_state.hooks)
    _state.__init__()  # pylint: disable=unnecessary-dunder-call
    _state.hooks = hooks
