# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Which routes each Pro+ engine mounted, so a live engine swap can replace them.

``mount_proplus_routes`` mounts every engine through ``mount_recorded``, which
remembers the route objects the engine's mount function added.  When
``engine_swap`` swaps a newer build in, ``remount`` calls the same mount
function again -- it reads the NEW module from ``module_loader`` -- and puts
the new routes where the old ones were, in one list assignment:

* route matching walks ``app.router.routes`` on every request, so the next
  request matches the new routes;
* a request already matched holds its old endpoint and finishes on the old
  code (nothing here waits for it or interrupts it);
* the positions are kept, so route precedence is what startup produced;
* ``app.openapi_schema`` is dropped, so ``/openapi.json`` is rebuilt.

The assignment runs on the event loop between requests, so no request ever
sees half the change.  A mount that fails (returns False, or adds nothing
where routes were before) leaves the routes exactly as they were and aborts
the swap.
"""

from typing import Callable, Dict, List, Optional

from fastapi import FastAPI

from backend.licensing.engine_swap import REASON_ROUTES_FAILED, SwapAborted
from backend.utils.verbosity_logger import get_logger

logger = get_logger("backend.api.proplus_route_swap")


class _Mounted:  # pylint: disable=too-few-public-methods
    def __init__(self) -> None:
        self.app: Optional[FastAPI] = None
        self.mounts: Dict[str, Callable] = {}
        self.routes: Dict[str, List] = {}


_mounted = _Mounted()


def _added(app: FastAPI, before: List) -> List:
    known = {id(route) for route in before}
    return [route for route in app.router.routes if id(route) not in known]


def mount_recorded(app: FastAPI, code: str, mount: Callable) -> bool:
    """Run ``mount(app)`` for engine ``code`` and remember what it added."""
    _mounted.app = app
    _mounted.mounts[code] = mount
    before = list(app.router.routes)
    mounted = mount(app)
    _mounted.routes[code] = _added(app, before)
    return mounted


def routes_of(code: str) -> List:
    """The routes engine ``code`` has mounted now."""
    return list(_mounted.routes.get(code, []))


def remount(code: str) -> int:
    """Replace engine ``code``'s routes with ones from the loaded module.

    Returns how many routes the engine now has (0 for an engine that mounts
    none of its own).  Raises ``SwapAborted`` and changes nothing when the
    new build's routes do not mount.
    """
    app, mount = _mounted.app, _mounted.mounts.get(code)
    if app is None or mount is None:
        return 0
    old = _mounted.routes.get(code, [])
    snapshot = list(app.router.routes)
    try:
        mounted = mount(app)
    except Exception as exc:  # pylint: disable=broad-except
        app.router.routes[:] = snapshot
        raise SwapAborted(REASON_ROUTES_FAILED, f"routes did not mount: {exc}") from exc
    new = _added(app, snapshot)
    if (old and not new) or (not mounted and old):
        app.router.routes[:] = snapshot
        raise SwapAborted(REASON_ROUTES_FAILED, "routes did not mount (see the log)")
    app.router.routes[:] = _replaced(snapshot, old, new)
    _mounted.routes[code] = new
    app.openapi_schema = None
    logger.info("Remounted %d route(s) of %s", len(new), code)
    return len(new)


def _replaced(snapshot: List, old: List, new: List) -> List:
    """``snapshot`` with ``old`` taken out and ``new`` where ``old`` began."""
    old_ids = {id(route) for route in old}
    result, placed = [], False
    for route in snapshot:
        if id(route) in old_ids:
            if not placed:
                result.extend(new)
                placed = True
            continue
        result.append(route)
    if not placed:
        result.extend(new)
    return result


def on_swap(code: str, _old, _new) -> None:
    """``engine_swap`` hook: the engine's routes follow the new build."""
    # The services-bundle answer is cached per factory object (proplus_routes_
    # mounts); the new build's factories are new objects.
    from backend.api import proplus_routes_mounts  # noqa: PLC0415

    proplus_routes_mounts.forget_factory_answers()
    remount(code)


def reset() -> None:
    """Forget every recorded mount (tests)."""
    _mounted.__init__()  # pylint: disable=unnecessary-dunder-call
