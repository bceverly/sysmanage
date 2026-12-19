# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Bridge a loaded ``multitenancy_engine`` Pro+ module into the OSS seam.

The Pro+ engine follows the standard SysManage engine convention: it is a
*passive* compiled module that exports ``get_module_info()``, a
``get_multitenancy_engine_router(...)`` factory, and a ``resolve_tenant_engine``
hook -- discovered and loaded by ``backend.licensing.module_loader`` like every
other engine.  Engines never register themselves.

This module is the OSS-side glue that *pulls* the loaded engine into the seam:
it wraps the engine's exported functions in an object satisfying the
:class:`~backend.multitenancy.seam.MultitenancyEngine` protocol and calls
``seam.register_engine(...)``.  Keeping the engine passive (OSS pulls) matches
how every other Pro+ engine integrates; keeping the seam as the internal plug
point is what lets the *data-plane resolver* defer to the engine -- something a
plain router-factory mount cannot express.

Called once at server start, after ``module_loader`` has loaded modules (see
``backend/startup/lifecycle.py``).  With no engine loaded this is never called
and the OSS built-in path stays in effect -- i.e. single-tenant behavior.
"""

import logging

from backend.multitenancy import seam

logger = logging.getLogger(__name__)


class _EngineAdapter:
    """Adapt a loaded ``multitenancy_engine`` module to the seam protocol.

    Thin delegation only -- the engine module holds the logic.  Imports of OSS
    dependencies for the control-plane router are deferred to call time so this
    adapter has no import-time coupling to FastAPI or the route layer.
    """

    def __init__(self, module):
        self._module = module

    def resolve_tenant_engine(self, tenant_id):
        """Data-plane hook: per-tenant engine resolution (runtime hot path)."""
        return self._module.resolve_tenant_engine(tenant_id)

    def control_plane_router(self):
        """Build the control-plane router from the engine's factory.

        The engine owns the entire control-plane surface (routes, models, and
        logic) and imports its own ``backend`` dependencies lazily, so no
        dependency injection is needed here -- it is mounted in place of the OSS
        501 stub by ``mount_multitenancy_routes`` when the engine is loaded.
        """
        return self._module.get_multitenancy_engine_router()


def bridge_loaded_engine(module) -> bool:
    """Register a loaded ``multitenancy_engine`` module into the seam.

    Args:
        module: the loaded engine module (from ``module_loader.get_module(
            "multitenancy_engine")``), or ``None`` if it isn't loaded.

    Returns:
        True if an engine was bridged and registered; False otherwise (no
        engine loaded → OSS stays on its built-in single-tenant path).
    """
    if module is None:
        return False

    # Sanity-check the contract before registering, so a malformed/partial
    # module fails loudly here rather than at the first tenant resolution.
    for symbol in ("resolve_tenant_engine", "get_multitenancy_engine_router"):
        if not callable(getattr(module, symbol, None)):
            logger.error(
                "multitenancy_engine is loaded but missing required hook %r; "
                "NOT bridging -- falling back to the OSS built-in path.",
                symbol,
            )
            return False

    seam.register_engine(_EngineAdapter(module), module=module)
    version = "unknown"
    try:
        version = module.get_module_info().get("version", "unknown")
    except Exception as exc:  # noqa: BLE001 - version is best-effort logging only
        logger.debug("Could not read multitenancy_engine module info: %s", exc)
    logger.info("Bridged multitenancy_engine v%s into the multi-tenancy seam.", version)
    return True


def release_tenant_engines() -> int:
    """Revoke this process's OpenBAO database leases and close its tenant
    connection pools (server shutdown).

    Each worker leases one temporary PostgreSQL user per tenant database, for
    an hour, renewed while it runs.  Nothing revoked them at shutdown, so
    every stopped worker left its users alive until they expired -- 76 live
    leases on the dev server where the running workers needed 12
    (2026-11-17).  The engine has always had the revoke-all; this calls it.

    Returns how many tenant engines were released (0 when no engine is loaded
    or the engine predates the hook).  Never raises: shutdown must finish.
    """
    return release_module_engines(seam.engine_module())


def release_module_engines(module) -> int:
    """Close ``module``'s tenant connection pools and revoke its OpenBAO
    leases -- at shutdown, and for the OLD build after a live engine swap
    (``engine_swap``), once its in-flight requests have drained.  The new
    build leases its own; each build's manager is private to it.

    Returns how many tenant engines were released (0 when there is no module
    or it predates the hook).  Never raises.
    """
    get_manager = getattr(module, "get_manager", None) if module else None
    if not callable(get_manager):
        return 0
    try:
        manager = get_manager()
        count = len(getattr(manager, "_entries", {}) or {})
        manager.shutdown()
    except Exception:  # pylint: disable=broad-except
        logger.exception("Could not release tenant database leases")
        return 0
    logger.info("Released %d tenant database lease(s)", count)
    return count
