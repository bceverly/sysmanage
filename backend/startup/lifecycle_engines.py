# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Pro+ engine startup for the SysManage server lifespan.

Split out of ``backend.startup.lifecycle``: loads the licensed Pro+ modules,
bridges the multi-tenancy engine, mounts the Pro+ routes and starts every
engine-gated background task.  Tasks the lifespan must cancel at shutdown are
stored in the ``tasks`` dict it passes in; the others are retained there (or
in ``_BACKGROUND_TASKS``) so they are never garbage-collected mid-flight.
"""

import asyncio

from backend.api.proplus_routes import mount_proplus_routes
from backend.licensing import engine_swap
from backend.licensing.engine_swap import SwapAborted
from backend.licensing.license_service import license_service
from backend.licensing.module_loader import module_loader
from backend.persistence.db import get_db
from backend.persistence.partitions import get_shared_db
from backend.services.email_service import email_service
from backend.startup import engine_tasks
from backend.startup.leadership import singleton_task
from backend.utils.verbosity_logger import get_logger

logger = get_logger("backend.startup.lifecycle")

# Strong references to fire-and-forget background tasks.  ``asyncio`` only
# keeps a WEAK reference to a task, so a task whose handle isn't retained
# can be garbage-collected mid-flight; the done-callback discards it once
# it finishes.  (Tasks held in the lifespan's ``tasks`` dict are kept alive
# by the suspended frame; the ones started here use this set instead.)
_BACKGROUND_TASKS: set = set()


def _track_background_task(task) -> None:
    """Retain a strong ref to ``task`` until it completes (GC-safe)."""
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)


def _provides(engine, key: str = "provides_background_task") -> bool:
    """True when a loaded engine advertises ``key`` in its module info."""
    return bool(engine.get_module_info().get(key, False))


async def _load_one_module(module_code: str) -> bool:
    """Load one licensed module; False when it did not become available."""
    logger.info("Loading Pro+ module: %s", module_code)
    try:
        ok = await module_loader.ensure_module_available(module_code)
        return ok is not False
    except Exception as mod_e:
        logger.warning("Failed to load module %s: %s", module_code, mod_e)
        return False


async def _load_licensed_modules() -> None:
    """Load every licensed Pro+ module and summarize the ones that failed."""
    logger.info("=== PRO+ MODULE LOADING ===")
    module_loader.initialize()
    if not license_service.cached_license:
        return
    failed_modules = []
    for module_code in license_service.cached_license.modules:
        if not await _load_one_module(module_code):
            failed_modules.append(module_code)
    # Surface licensed-but-unavailable engines as ONE loud
    # summary instead of leaving the operator to find the
    # individual 404 lines.  Most common cause: the license
    # server has no build of the engine for this host's
    # Python version (see module_loader's "ENGINE UNAVAILABLE"
    # log).  Anything gated on these engines stays disabled.
    if failed_modules:
        logger.error(
            "Pro+ ENGINES LICENSED BUT UNAVAILABLE (%d): %s -- these "
            "did not load (typically: no build for this platform/"
            "Python on the license server); their features and any "
            "orchestrators/ticks gated on them are DISABLED.",
            len(failed_modules),
            ", ".join(failed_modules),
        )


def _backup_orchestrator_task():
    """Phase 13.1.F -- the per-tenant backup/RPO orchestrator task, or None.

    Only if the engine provides it AND backups are configured.  None
    otherwise (single-tenant, or no backup command in config), so we never
    spin an idle loop.  Built from the loaded engine each time it is called
    (a live swap restarts it, ``engine_tasks``).
    """
    multitenancy_engine = module_loader.get_module("multitenancy_engine")
    try:
        if not multitenancy_engine or not _provides(multitenancy_engine):
            return None
        from backend.services.tenant_backup import (  # noqa: PLC0415
            get_backup_config,
        )

        if not get_backup_config().enabled:
            logger.info(
                "Backup orchestrator idle: no backup command "
                "configured (set backup.command in sysmanage.yaml)"
            )
            return None
        logger.info("=== MULTITENANCY BACKUP ORCHESTRATOR STARTUP ===")
        task = singleton_task(
            multitenancy_engine.start_backup_orchestrator(
                db_maker=get_db,
                logger=logger,
            )
        )
        logger.info("Multi-tenant backup orchestrator started")
        return task
    except Exception as backup_e:  # noqa: BLE001
        logger.warning("Failed to start backup orchestrator: %s", backup_e)
        return None


def _start_backup_orchestrator() -> None:
    _track_background_task_or_none(
        engine_tasks.start(
            "multitenancy_engine", "mt_backup_orchestrator", _backup_orchestrator_task
        )
    )


def _track_background_task_or_none(task) -> None:
    if task is not None:
        _track_background_task(task)


def _bridge_multitenancy() -> None:
    """Bridge the multi-tenancy engine into the OSS seam if loaded.

    Runs BEFORE mounting Pro+ routes, so mount_multitenancy_routes sees the
    registered engine and mounts ITS control-plane router (not the OSS
    fallback).  The bridge also feeds the data-plane resolver in
    backend/persistence/partitions.py (a runtime hot path).  No-op
    (single-tenant) when the engine isn't licensed.
    """
    multitenancy_engine = module_loader.get_module("multitenancy_engine")
    if not multitenancy_engine:
        return
    from backend.multitenancy import bridge  # noqa: PLC0415

    bridge.bridge_loaded_engine(multitenancy_engine)
    _start_backup_orchestrator()


def _mount_proplus(app) -> None:
    """Mount Pro+ routes now that modules are loaded + bridged."""
    logger.info("=== MOUNTING PRO+ MODULE ROUTES ===")
    proplus_results = mount_proplus_routes(app)
    if any(proplus_results.values()):
        logger.info("Pro+ module routes mounted: %s", proplus_results)
    else:
        logger.warning(
            "No Pro+ module routes were mounted despite modules being loaded"
        )


def _engine_task(code: str, spec: tuple):
    """An engine's background task, from the loaded build; None if it has none.

    ``spec`` is (banner, start, started message, failure format); ``start``
    takes the engine and returns the coroutine to run as a singleton task.
    """
    banner, start, started_msg, fail_fmt = spec
    engine = module_loader.get_module(code)
    if not engine or not _provides(engine):
        return None
    logger.info(banner)
    try:
        task = singleton_task(start(engine))
        logger.info(started_msg)
        return task
    except Exception as exc:
        logger.warning(fail_fmt, exc)
        return None


def _start_engine_task(tasks: dict, key: str, code: str, spec: tuple) -> None:
    """Start an engine's background task (restarted on a live swap)."""
    engine_tasks.start(code, key, lambda: _engine_task(code, spec), tasks)


def _alerting_start(engine):
    return engine.start_alert_evaluator(
        db_maker=get_db,
        email_service=email_service,
        logger=logger,
    )


def _reporting_start(engine):
    from backend.persistence import models  # noqa: PLC0415

    return engine.start_report_scheduler(
        db_maker=get_db,
        models=models,
        logger=logger,
        email_service=email_service,
    )


def _audit_start(engine):
    from backend.persistence import models  # noqa: PLC0415

    return engine.start_retention_scheduler(
        db_maker=get_db,
        models=models,
        logger=logger,
    )


def _secrets_start(engine):
    from backend.persistence import models  # noqa: PLC0415

    return engine.start_rotation_scheduler(
        db_maker=get_db,
        models=models,
        logger=logger,
    )


def _automation_start(engine):
    from backend.services.proplus_dispatch import (  # noqa: PLC0415
        queue_automation_execution,
    )

    return engine.start_schedule_dispatcher(
        dispatch_fn=queue_automation_execution,
        logger=logger,
    )


def _fleet_start(engine):
    from backend.services.proplus_dispatch import (  # noqa: PLC0415
        build_host_provider,
        queue_fleet_bulk_op,
    )

    return engine.start_schedule_dispatcher(
        dispatch_fn=queue_fleet_bulk_op,
        host_provider=build_host_provider(get_db),
        logger=logger,
    )


# (task key, engine module, (banner, start, started message, failure format))
_ENGINE_TASKS = (
    (
        "alerting_task",
        "alerting_engine",
        (
            "=== ALERTING ENGINE BACKGROUND TASK STARTUP ===",
            _alerting_start,
            "Alerting engine background task started",
            "Failed to start alerting background task: %s",
        ),
    ),
    (
        "reporting_task",
        "reporting_engine",
        (
            "=== REPORTING ENGINE BACKGROUND TASK STARTUP ===",
            _reporting_start,
            "Reporting engine background task started",
            "Failed to start reporting background task: %s",
        ),
    ),
    (
        "audit_retention_task",
        "audit_engine",
        (
            "=== AUDIT ENGINE BACKGROUND TASK STARTUP ===",
            _audit_start,
            "Audit engine retention background task started",
            "Failed to start audit retention background task: %s",
        ),
    ),
    (
        "secrets_rotation_task",
        "secrets_engine",
        (
            "=== SECRETS ENGINE BACKGROUND TASK STARTUP ===",
            _secrets_start,
            "Secrets engine rotation background task started",
            "Failed to start secrets rotation background task: %s",
        ),
    ),
)

_AUTOMATION_SPEC = (
    "=== AUTOMATION ENGINE SCHEDULE DISPATCHER STARTUP ===",
    _automation_start,
    "Automation engine schedule dispatcher started",
    "Failed to start automation schedule dispatcher: %s",
)

_FLEET_SPEC = (
    "=== FLEET ENGINE SCHEDULE DISPATCHER STARTUP ===",
    _fleet_start,
    "Fleet engine schedule dispatcher started",
    "Failed to start fleet schedule dispatcher: %s",
)


def _start_automation(tasks: dict) -> None:
    """Start the automation_engine schedule dispatcher (Phase 5)."""
    automation_engine = module_loader.get_module("automation_engine")
    if not automation_engine:
        return
    _start_engine_task(
        tasks, "automation_sched_task", "automation_engine", _AUTOMATION_SPEC
    )
    # 26.1: automatic update policies run on the same engine.
    try:
        from backend.services.auto_update_runner import (  # noqa: PLC0415
            auto_update_tick_service,
        )

        _track_background_task(singleton_task(auto_update_tick_service()))
    except Exception as au_e:  # pylint: disable=broad-except
        logger.warning("Failed to start automatic updates: %s", au_e)


def _read_federation_role() -> str:
    """The federation role (Settings -> Server Role), 'none' when unreadable.

    It gates which worker runs: a coordinator runs the push worker, a site
    runs the sync worker, and a server with role 'none' runs neither even
    when an engine is licensed/loaded.  Read once.
    """
    try:
        from backend.config import (  # noqa: PLC0415
            config as _fed_config,  # pylint: disable=import-outside-toplevel
        )

        return _fed_config.get_federation_role()
    except Exception:  # pylint: disable=broad-exception-caught
        return "none"


def _start_federation_worker(code: str, spec: tuple) -> None:
    """Start a federation worker the engine provides (restarted on a swap)."""
    _track_background_task_or_none(
        engine_tasks.start(code, code + "_worker", lambda: _engine_task(code, spec))
    )


def _start_federation_workers() -> None:
    """Start the federation push (coordinator) or sync (site) worker."""
    federation_role = _read_federation_role()

    # Start federation_controller_engine outbound push
    # worker (Phase 12.10 Slice 3).  Walks pending policy
    # assignments + queued dispatched commands and posts
    # them to subordinate sites' ``/site/policies`` and
    # ``/site/commands`` endpoints using each site's
    # ``coordinator_outbound_bearer_token``.  Idles on any
    # tick where no work is pending.  Only runs when this server's
    # federation role is 'coordinator'.
    federation_controller_engine = module_loader.get_module(
        "federation_controller_engine"
    )
    if federation_controller_engine and federation_role == "coordinator":
        _start_federation_worker(
            "federation_controller_engine",
            (
                "=== FEDERATION CONTROLLER ENGINE PUSH WORKER STARTUP ===",
                lambda engine: engine.start_federation_push_worker(
                    db_maker=get_db,
                    logger=logger,
                ),
                "Federation controller engine push worker started",
                "Failed to start federation push worker: %s",
            ),
        )

    # Start federation_site_engine outbound sync worker
    # (Phase 12.10 Slice 2).  Drains
    # ``federation_sync_queue`` to the coordinator's
    # ingest endpoints on the interval configured in the
    # singleton ``federation_coordinator`` row.  Only
    # makes outbound HTTP calls when the row is in
    # ``enrolled`` state with a bearer token; idles
    # otherwise.  Only runs when this server's federation role
    # is 'site'.
    federation_site_engine = module_loader.get_module("federation_site_engine")
    if federation_site_engine and federation_role == "site":
        _start_federation_worker(
            "federation_site_engine",
            (
                "=== FEDERATION SITE ENGINE SYNC WORKER STARTUP ===",
                lambda engine: engine.start_federation_sync_worker(
                    db_maker=get_db,
                    logger=logger,
                ),
                "Federation site engine sync worker started",
                "Failed to start federation sync worker: %s",
            ),
        )


def _start_tick(tasks: dict, key: str, factory, started_fmt: str, fail_fmt: str):
    """Start a tick service as a singleton task, retained under ``key``.

    Never fatal: a scheduler that will not start must not take the whole
    server with it.
    """
    try:
        task = singleton_task(factory())
        tasks[key] = task
        logger.info(started_fmt, task)
    except Exception as exc:  # pylint: disable=broad-except
        logger.warning(fail_fmt, exc)


def _query_pack_tick():
    from backend.services.query_pack_tick import (  # noqa: PLC0415
        query_pack_tick_service,
    )

    return query_pack_tick_service()


def _config_assignment_tick():
    from backend.services.config_mgmt_assignment_tick import (  # noqa: PLC0415
        config_mgmt_assignment_tick_service,
    )

    return config_mgmt_assignment_tick_service()


def _config_job_tick():
    from backend.services.config_mgmt_job_runner import (  # noqa: PLC0415
        config_mgmt_job_tick_service,
    )

    return config_mgmt_job_tick_service()


def _airgap_schedule_tick():
    from backend.services.airgap_schedule_tick import (  # noqa: PLC0415
        airgap_schedule_tick_service,
    )

    return airgap_schedule_tick_service()


def _airgap_run_tick():
    from backend.services.airgap_run_tick import (  # noqa: PLC0415
        airgap_run_tick_service,
    )

    return airgap_run_tick_service()


def _airgap_ingest_tick():
    from backend.services.airgap_ingest_tick import (  # noqa: PLC0415
        airgap_ingest_tick_service,
    )

    return airgap_ingest_tick_service()


def _start_query_pack_tick(tasks: dict) -> None:
    """Start the query-pack collection tick if its engine is loaded.

    Same gate and same reason as the config assignment tick below:
    assignments cannot exist without the module, so without it the loop
    would wake every minute to find nothing.
    """
    if module_loader.get_module("query_pack_engine") is None:
        return
    logger.info("=== QUERY PACK TICK STARTUP ===")
    _start_tick(
        tasks,
        "query_pack_task",
        _query_pack_tick,
        "Query pack tick task started: %s",
        "Failed to start query pack tick task: %s",
    )


def _start_file_watch_tick() -> None:
    """File-watch collection tick (Phase 21.1 S7).

    Gated like the ticks around it -- run_one_tick() re-checks the same
    module.
    """
    if not module_loader.get_module("config_management_engine"):
        return
    try:
        from backend.services.file_watch_tick import (  # noqa: PLC0415
            file_watch_tick_service,
        )

        _track_background_task(singleton_task(file_watch_tick_service()))
        logger.info("File watch tick task started")
    except Exception as tick_e:  # pylint: disable=broad-except
        # Never fatal: a failed scheduler must not kill the server.
        logger.warning("File watch tick did not start: %s", tick_e)


def _start_config_ticks(tasks: dict) -> None:
    """Start the config-profile assignment tick and the fleet job tick.

    Gated on the config management engine, like the air-gap tick below and
    for the same reason: assignments cannot exist without the module, so
    without it the loop would wake every minute to find nothing.
    """
    if module_loader.get_module("config_management_engine") is None:
        return
    logger.info("=== CONFIG ASSIGNMENT TICK STARTUP ===")
    _start_tick(
        tasks,
        "config_tick_task",
        _config_assignment_tick,
        "Config assignment tick task started: %s",
        "Failed to start config assignment tick task: %s",
    )
    # Fleet jobs share the gate: they cannot exist without the
    # module either, and the runner both launches scheduled
    # templates and releases the next wave of anything already
    # running -- the second of which has to survive a restart
    # mid-job, since a job's state lives in its rows.
    _start_tick(
        tasks,
        "job_tick_task",
        _config_job_tick,
        "Config fleet job tick task started: %s",
        "Failed to start config fleet job tick task: %s",
    )


def _start_airgap_collector_ticks(tasks: dict) -> None:
    """Start the air-gap schedule tick and run orchestrator.

    Only when the collector engine is loaded.  The /tick endpoint and DB
    model are always available (OSS-side), but the background tick driver
    only runs when the engine whose plans the tick produces is actually
    present -- otherwise scheduled runs would queue forever with no consumer.
    """
    if module_loader.get_module("airgap_collector_engine") is None:
        return
    logger.info("=== AIRGAP SCHEDULE TICK STARTUP ===")
    _start_tick(
        tasks,
        "airgap_tick_task",
        _airgap_schedule_tick,
        "Air-gap schedule tick task started: %s",
        "Failed to start air-gap schedule tick task: %s",
    )
    # And the run-lifecycle orchestrator.  The
    # schedule-tick above CREATES QUEUED runs but
    # nothing else advances them -- the run-tick is
    # what actually walks a run through MIRRORING ->
    # STAGING_COMPLETE -> BUILDING_ISO -> ISO_BUILT ->
    # COMPLETE.  Same gate (collector engine present);
    # same blast-radius treatment if it fails to start.
    logger.info("=== AIRGAP RUN ORCHESTRATOR STARTUP ===")
    _start_tick(
        tasks,
        "airgap_run_task",
        _airgap_run_tick,
        "Air-gap run orchestrator started: %s",
        "Failed to start air-gap run orchestrator: %s",
    )


def _start_airgap_ingest_tick(tasks: dict) -> None:
    """Repository-side ingestion orchestrator.

    Gated on the repository engine (the other half of the air gap): walks an
    AirgapIngestionRun through mount -> keyring verify -> copy -> COMPLETE.
    Without it, a transferred ISO POSTed to /ingest queues forever with no
    consumer -- the exact gap the collector run-tick above closed for the
    collector side.
    """
    if module_loader.get_module("airgap_repository_engine") is None:
        return
    logger.info("=== AIRGAP INGEST ORCHESTRATOR STARTUP ===")
    _start_tick(
        tasks,
        "airgap_ingest_task",
        _airgap_ingest_tick,
        "Air-gap ingest orchestrator started: %s",
        "Failed to start air-gap ingest orchestrator: %s",
    )


def _cve_refresh_starter():
    """The CVE refresh scheduler task from the loaded vuln_engine, or None.

    The first start runs the orphaned-run cleanup; a restart after a live
    swap does not (a refresh the old build started may still be running).
    """
    first = {"cleanup": True}

    def _start():
        vuln_engine = module_loader.get_module("vuln_engine")
        if not vuln_engine or not _provides(vuln_engine, "provides_cve_refresh"):
            return None
        logger.info("=== VULN ENGINE BACKGROUND TASK STARTUP ===")
        try:
            from backend.vulnerability.cve_refresh_service import (  # noqa: PLC0415
                cve_refresh_service,
            )

            # A new build's refresh service is not configured yet.
            cve_refresh_service.forget_engine_binding()
            # Leader only, cleanup first, the refresh off the event loop.
            task = cve_refresh_service.start_scheduler(
                db_maker=get_shared_db if first["cleanup"] else None
            )
            first["cleanup"] = False
            logger.info("CVE refresh scheduler started")
            return task
        except Exception as vuln_e:
            logger.warning("Failed to start CVE refresh background task: %s", vuln_e)
            return None

    return _start


def _start_cve_refresh(tasks: dict) -> None:
    """Start the vuln_engine CVE refresh scheduler and staleness check."""
    engine_tasks.start("vuln_engine", "cve_refresh_task", _cve_refresh_starter(), tasks)


def _bridge_on_swap(code: str, _old, new) -> None:
    """Swap hook: the multi-tenancy seam follows a new multitenancy_engine.

    Requests already resolving tenants on the old build finish on it; its
    pools and leases are released after the drain (``engine_swap``)."""
    if code != "multitenancy_engine":
        return
    from backend.multitenancy import bridge  # noqa: PLC0415
    from backend.services import host_tenant_index  # noqa: PLC0415

    if not bridge.bridge_loaded_engine(new):
        raise SwapAborted(
            engine_swap.REASON_SEAM_FAILED, "the build lacks the multi-tenancy hooks"
        )
    host_tenant_index.clear_cache()


def _caches_on_swap(code: str, _old, _new) -> None:
    """Swap hook: OSS state bound to an engine object is bound again."""
    if code == "vuln_engine":
        from backend.vulnerability.cve_refresh_service import (  # noqa: PLC0415
            cve_refresh_service,
        )

        cve_refresh_service.forget_engine_binding()


def start_engine_swap() -> None:
    """Swap newer engine builds in while this worker runs (``engine_swap``),
    and replace the worker once the old builds it maps add up
    (``engine_recycle``).  Hooks run in this order: seam, routes, cached
    engine state, engine-owned tasks."""
    from backend.api import proplus_route_swap  # noqa: PLC0415
    from backend.licensing import engine_recycle  # noqa: PLC0415

    for hook in (
        _bridge_on_swap,
        proplus_route_swap.on_swap,
        _caches_on_swap,
        engine_tasks.on_swap,
    ):
        engine_swap.register_hook(hook)
    _track_background_task(asyncio.create_task(engine_swap.watch()))
    _track_background_task(asyncio.create_task(engine_recycle.watch()))


async def start_proplus_engines(app, tasks: dict) -> None:
    """Load licensed modules, mount their routes and start their tasks."""
    logger.info("Pro+ license active: tier=%s", license_service.license_tier)
    await _load_licensed_modules()
    _bridge_multitenancy()
    _mount_proplus(app)
    for key, module_name, spec in _ENGINE_TASKS:
        _start_engine_task(tasks, key, module_name, spec)
    _start_automation(tasks)
    _start_engine_task(tasks, "fleet_sched_task", "fleet_engine", _FLEET_SPEC)
    _start_federation_workers()
    _start_query_pack_tick(tasks)
    _start_file_watch_tick()
    _start_config_ticks(tasks)
    _start_airgap_collector_ticks(tasks)
    _start_airgap_ingest_tick(tasks)
    _start_cve_refresh(tasks)
    start_engine_swap()


async def initialize_license(app, tasks: dict) -> None:
    """Initialize the Pro+ license service and, when active, its engines."""
    logger.info("=== LICENSE SERVICE INITIALIZATION ===")
    logger.info("About to initialize license service")
    try:
        await license_service.initialize(update_now=False)  # update: background
        if license_service.is_pro_plus_active:
            await start_proplus_engines(app, tasks)
        else:
            logger.info("Running as Community Edition (no Pro+ license)")
    except Exception as lic_e:
        logger.warning("License service initialization failed: %s", lic_e)
        logger.info("Continuing as Community Edition")
