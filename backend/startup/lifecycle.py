# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Application lifecycle management module for the SysManage server.

This module provides the FastAPI lifespan context manager that handles
startup and shutdown events including certificate generation, heartbeat
monitoring, message processing, and discovery beacon services.
"""

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI

from backend.api.proplus_routes import mount_proplus_routes
from backend.discovery.discovery_service import discovery_beacon
from backend.licensing.license_service import license_service
from backend.licensing.module_loader import module_loader
from backend.monitoring.graylog_health_monitor import graylog_health_monitor_service
from backend.monitoring.heartbeat_monitor import heartbeat_monitor_service
from backend.persistence.db import get_db, get_engine
from backend.persistence.partitions import get_shared_db
from backend.security.certificate_manager import certificate_manager
from backend.services.background_ticks import start_licensed_ticks
from backend.services.email_service import email_service
from backend.startup import loop_watchdog
from backend.startup.leadership import check_worker_support, leadership, singleton_task
from backend.utils.verbosity_logger import get_logger
from backend.websocket import heartbeat_batch
from backend.websocket.message_processor import message_processor

logger = get_logger("backend.startup.lifecycle")

# Strong references to fire-and-forget background tasks.  ``asyncio`` only
# keeps a WEAK reference to a task, so a task whose handle isn't retained
# can be garbage-collected mid-flight; the done-callback discards it once
# it finishes.  (Tasks held in lifespan locals are kept alive by the
# suspended frame; the ones started here use this set instead.)
_BACKGROUND_TASKS: set = set()


def _track_background_task(task) -> None:
    """Retain a strong ref to ``task`` until it completes (GC-safe)."""
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)


# Guard against double-starting the OSS custom-metric retention loop (e.g. if
# the lifespan runs twice under a test harness or a reload).
_custom_metric_retention_started = False
_package_catalog_refresh_started = False


async def _stop_task(task: "asyncio.Task", name: str) -> None:
    """Cancel a background task and wait until it has finished.

    ``gather(..., return_exceptions=True)`` absorbs the CancelledError the
    TASK raises because we canceled it -- re-raising that one aborted the
    rest of shutdown ("Application shutdown failed") and skipped every later
    step, the leader lock included -- while a cancellation of THIS coroutine
    (shutdown itself being canceled) still propagates, which an
    ``except asyncio.CancelledError`` here could not tell apart.
    """
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    logger.info("%s canceled successfully", name)


@asynccontextmanager
async def lifespan(_fastapi_app: FastAPI):  # NOSONAR
    """
    Application lifespan manager to handle startup and shutdown events.
    """
    logger.info("=== FASTAPI LIFESPAN STARTUP BEGIN ===")
    logger.info("lifespan function called with app: %s", type(_fastapi_app).__name__)
    logger.info("FastAPI app instance ID: %s", id(_fastapi_app))

    heartbeat_task = None
    graylog_health_task = None
    message_processor_task = None
    alerting_task = None
    reporting_task = None
    audit_retention_task = None
    secrets_rotation_task = None
    cve_refresh_task = None
    automation_sched_task = None
    fleet_sched_task = None

    try:
        # Startup: Ensure server certificates are generated
        logger.info("=== CERTIFICATE GENERATION ===")
        print(
            "About to call certificate_manager.ensure_server_certificate()",
            flush=True,
        )
        logger.info("About to call certificate_manager.ensure_server_certificate()")
        certificate_manager.ensure_server_certificate()
        logger.info(
            "certificate_manager.ensure_server_certificate() completed successfully"
        )

        # Startup: enforce air-gap appliance invariants (fail fast on an
        # unsupported combination -- e.g. multi-tenancy or federation on a
        # repository-role / air-gapped deployment).  See
        # docs/planning/openbao-deployment-and-airgap.md §5.
        logger.info("=== DEPLOYMENT INVARIANT CHECK ===")
        from backend.startup.deployment_guards import (  # noqa: PLC0415
            enforce_deployment_invariants,
        )

        enforce_deployment_invariants()
        logger.info("Deployment invariants satisfied")
        # Which PostgreSQL driver (Phase 22): the pure-Python fallback is
        # several times slower and used to be chosen silently.
        from backend.persistence.driver_info import (  # noqa: PLC0415
            log_postgres_driver,
        )

        log_postgres_driver(get_engine())

        # Phase 22.2: with several workers, one leader runs the server-wide
        # background work (every singleton_task below); see leadership.py.
        check_worker_support(get_engine())
        await leadership.start(get_engine())

        # Startup: overlay secrets from OpenBAO onto the in-memory config +
        # auth globals (jwt_secret / password_salt / admin_password / DB
        # password).  No-op when OpenBAO is disabled/empty -- the YAML values
        # loaded at import remain in force.  See
        # docs/planning/config-classification.md (Phase 13.1.H).
        logger.info("=== SECRETS OVERLAY (OpenBAO) ===")
        from backend.config.secrets_bootstrap import (  # noqa: PLC0415
            refresh_secrets_from_openbao,
        )

        refresh_secrets_from_openbao()
        # 28.28: never run on a published jwt_secret (dev mode excepted).
        from backend.startup.jwt_secret_guard import enforce_configured_jwt_secret

        enforce_configured_jwt_secret()

        # Startup: apply DB-stored server logging (Phase 13.3).  configure_logging
        # ran at import from the yaml file; now the DB is reachable, so overlay
        # the server's stored logging setting (DB wins over yaml).
        logger.info("=== LOGGING SETTINGS OVERLAY (DB) ===")
        try:
            from sqlalchemy.orm import sessionmaker  # noqa: PLC0415

            from backend.config import config as _cfg  # noqa: PLC0415
            from backend.persistence import db as _db  # noqa: PLC0415
            from backend.services import (  # noqa: PLC0415
                logging_config_service as _logsvc,
            )

            with sessionmaker(bind=_db.get_engine())() as _log_session:
                _logsvc.apply_server_native_logging(
                    _logsvc.resolve_server_logging(
                        _log_session, _cfg.get_config().get("logging", {})
                    )
                )
        except Exception as exc:  # pylint: disable=broad-exception-caught
            logger.warning("Could not apply DB logging settings: %s", exc)

        # Post-quantum (28.18): nginx's flag file follows the stored setting.
        from backend.services import post_quantum  # noqa: PLC0415

        post_quantum.reconcile()
        post_quantum.warn_if_fips_override()

        # Startup: Initialize Pro+ license service
        logger.info("=== LICENSE SERVICE INITIALIZATION ===")
        logger.info("About to initialize license service")
        try:
            await license_service.initialize(update_now=False)  # update: background
            if license_service.is_pro_plus_active:
                logger.info(
                    "Pro+ license active: tier=%s", license_service.license_tier
                )
                # Load licensed modules
                logger.info("=== PRO+ MODULE LOADING ===")
                module_loader.initialize()
                if license_service.cached_license:
                    failed_modules = []
                    for module_code in license_service.cached_license.modules:
                        logger.info("Loading Pro+ module: %s", module_code)
                        try:
                            ok = await module_loader.ensure_module_available(
                                module_code
                            )
                            if ok is False:
                                failed_modules.append(module_code)
                        except Exception as mod_e:
                            logger.warning(
                                "Failed to load module %s: %s", module_code, mod_e
                            )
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
                # Bridge the multi-tenancy engine into the OSS seam if loaded --
                # BEFORE mounting Pro+ routes, so mount_multitenancy_routes sees
                # the registered engine and mounts ITS control-plane router (not
                # the OSS fallback).  The bridge also feeds the data-plane
                # resolver in backend/persistence/partitions.py (a runtime hot
                # path).  No-op (single-tenant) when the engine isn't licensed.
                multitenancy_engine = module_loader.get_module("multitenancy_engine")
                if multitenancy_engine:
                    from backend.multitenancy import bridge  # noqa: PLC0415

                    bridge.bridge_loaded_engine(multitenancy_engine)

                    # Phase 13.1.F -- start the per-tenant backup/RPO orchestrator
                    # if the engine provides it AND backups are configured.  No-op
                    # otherwise (single-tenant, or no backup command in config), so
                    # we never spin an idle loop.
                    try:
                        mt_info = multitenancy_engine.get_module_info()
                        if mt_info.get("provides_background_task", False):
                            from backend.services.tenant_backup import (  # noqa: PLC0415
                                get_backup_config,
                            )

                            if get_backup_config().enabled:
                                logger.info(
                                    "=== MULTITENANCY BACKUP ORCHESTRATOR STARTUP ==="
                                )
                                _track_background_task(
                                    singleton_task(
                                        multitenancy_engine.start_backup_orchestrator(
                                            db_maker=get_db,
                                            logger=logger,
                                        )
                                    )
                                )
                                logger.info("Multi-tenant backup orchestrator started")
                            else:
                                logger.info(
                                    "Backup orchestrator idle: no backup command "
                                    "configured (set backup.command in sysmanage.yaml)"
                                )
                    except Exception as backup_e:  # noqa: BLE001
                        logger.warning(
                            "Failed to start backup orchestrator: %s", backup_e
                        )

                # Mount Pro+ routes now that modules are loaded + bridged
                logger.info("=== MOUNTING PRO+ MODULE ROUTES ===")
                proplus_results = mount_proplus_routes(_fastapi_app)
                if any(proplus_results.values()):
                    logger.info("Pro+ module routes mounted: %s", proplus_results)
                else:
                    logger.warning(
                        "No Pro+ module routes were mounted despite modules being loaded"
                    )

                # Start alerting background task if module is available
                alerting_engine = module_loader.get_module("alerting_engine")
                if alerting_engine:
                    alerting_info = alerting_engine.get_module_info()
                    if alerting_info.get("provides_background_task", False):
                        logger.info("=== ALERTING ENGINE BACKGROUND TASK STARTUP ===")
                        try:
                            alerting_task = singleton_task(
                                alerting_engine.start_alert_evaluator(
                                    db_maker=get_db,
                                    email_service=email_service,
                                    logger=logger,
                                )
                            )
                            logger.info("Alerting engine background task started")
                        except Exception as alert_e:
                            logger.warning(
                                "Failed to start alerting background task: %s",
                                alert_e,
                            )

                # Start reporting engine background task if module is available
                reporting_engine = module_loader.get_module("reporting_engine")
                if reporting_engine:
                    reporting_info = reporting_engine.get_module_info()
                    if reporting_info.get("provides_background_task", False):
                        logger.info("=== REPORTING ENGINE BACKGROUND TASK STARTUP ===")
                        try:
                            from backend.persistence import models

                            reporting_task = singleton_task(
                                reporting_engine.start_report_scheduler(
                                    db_maker=get_db,
                                    models=models,
                                    logger=logger,
                                    email_service=email_service,
                                )
                            )
                            logger.info("Reporting engine background task started")
                        except Exception as rep_e:
                            logger.warning(
                                "Failed to start reporting background task: %s",
                                rep_e,
                            )

                # Start audit engine background task if module is available
                audit_engine = module_loader.get_module("audit_engine")
                if audit_engine:
                    audit_info = audit_engine.get_module_info()
                    if audit_info.get("provides_background_task", False):
                        logger.info("=== AUDIT ENGINE BACKGROUND TASK STARTUP ===")
                        try:
                            from backend.persistence import models

                            audit_retention_task = singleton_task(
                                audit_engine.start_retention_scheduler(
                                    db_maker=get_db,
                                    models=models,
                                    logger=logger,
                                )
                            )
                            logger.info(
                                "Audit engine retention background task started"
                            )
                        except Exception as aud_e:
                            logger.warning(
                                "Failed to start audit retention "
                                "background task: %s",
                                aud_e,
                            )

                # Start secrets engine rotation scheduler if module is available
                secrets_engine = module_loader.get_module("secrets_engine")
                if secrets_engine:
                    secrets_info = secrets_engine.get_module_info()
                    if secrets_info.get("provides_background_task", False):
                        logger.info("=== SECRETS ENGINE BACKGROUND TASK STARTUP ===")
                        try:
                            from backend.persistence import models

                            secrets_rotation_task = singleton_task(
                                secrets_engine.start_rotation_scheduler(
                                    db_maker=get_db,
                                    models=models,
                                    logger=logger,
                                )
                            )
                            logger.info(
                                "Secrets engine rotation background task started"
                            )
                        except Exception as sec_e:
                            logger.warning(
                                "Failed to start secrets rotation "
                                "background task: %s",
                                sec_e,
                            )

                # Start automation_engine schedule dispatcher (Phase 5)
                automation_engine = module_loader.get_module("automation_engine")
                if automation_engine:
                    auto_info = automation_engine.get_module_info()
                    if auto_info.get("provides_background_task", False):
                        logger.info(
                            "=== AUTOMATION ENGINE SCHEDULE DISPATCHER STARTUP ==="
                        )
                        try:
                            from backend.services.proplus_dispatch import (
                                queue_automation_execution,
                            )

                            automation_sched_task = singleton_task(
                                automation_engine.start_schedule_dispatcher(
                                    dispatch_fn=queue_automation_execution,
                                    logger=logger,
                                )
                            )
                            logger.info("Automation engine schedule dispatcher started")
                        except Exception as auto_e:
                            logger.warning(
                                "Failed to start automation schedule dispatcher: %s",
                                auto_e,
                            )
                    # 26.1: automatic update policies run on the same engine.
                    try:
                        from backend.services.auto_update_runner import (
                            auto_update_tick_service,
                        )

                        _track_background_task(
                            singleton_task(auto_update_tick_service())
                        )
                    except Exception as au_e:  # pylint: disable=broad-except
                        logger.warning("Failed to start automatic updates: %s", au_e)

                # Start fleet_engine schedule dispatcher (Phase 5)
                fleet_engine = module_loader.get_module("fleet_engine")
                if fleet_engine:
                    fleet_info = fleet_engine.get_module_info()
                    if fleet_info.get("provides_background_task", False):
                        logger.info("=== FLEET ENGINE SCHEDULE DISPATCHER STARTUP ===")
                        try:
                            from backend.services.proplus_dispatch import (
                                build_host_provider,
                                queue_fleet_bulk_op,
                            )

                            fleet_sched_task = singleton_task(
                                fleet_engine.start_schedule_dispatcher(
                                    dispatch_fn=queue_fleet_bulk_op,
                                    host_provider=build_host_provider(get_db),
                                    logger=logger,
                                )
                            )
                            logger.info("Fleet engine schedule dispatcher started")
                        except Exception as fleet_e:
                            logger.warning(
                                "Failed to start fleet schedule dispatcher: %s",
                                fleet_e,
                            )

                # The federation role (Settings → Server Role) gates which
                # worker runs: a coordinator runs the push worker, a site
                # runs the sync worker, and a server with role 'none' runs
                # neither even when an engine is licensed/loaded.  Read once.
                try:
                    from backend.config import (
                        config as _fed_config,  # pylint: disable=import-outside-toplevel
                    )

                    _federation_role = _fed_config.get_federation_role()
                except Exception:  # pylint: disable=broad-exception-caught
                    _federation_role = "none"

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
                if federation_controller_engine and _federation_role == "coordinator":
                    fed_ctl_info = federation_controller_engine.get_module_info()
                    if fed_ctl_info.get("provides_background_task", False):
                        logger.info(
                            "=== FEDERATION CONTROLLER ENGINE PUSH WORKER STARTUP ==="
                        )
                        try:
                            _track_background_task(
                                singleton_task(
                                    federation_controller_engine.start_federation_push_worker(
                                        db_maker=get_db,
                                        logger=logger,
                                    )
                                )
                            )
                            logger.info(
                                "Federation controller engine push worker started"
                            )
                        except Exception as fed_ctl_e:
                            logger.warning(
                                "Failed to start federation push worker: %s",
                                fed_ctl_e,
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
                federation_site_engine = module_loader.get_module(
                    "federation_site_engine"
                )
                if federation_site_engine and _federation_role == "site":
                    fed_site_info = federation_site_engine.get_module_info()
                    if fed_site_info.get("provides_background_task", False):
                        logger.info(
                            "=== FEDERATION SITE ENGINE SYNC WORKER STARTUP ==="
                        )
                        try:
                            _track_background_task(
                                singleton_task(
                                    federation_site_engine.start_federation_sync_worker(
                                        db_maker=get_db,
                                        logger=logger,
                                    )
                                )
                            )
                            logger.info("Federation site engine sync worker started")
                        except Exception as fed_e:
                            logger.warning(
                                "Failed to start federation sync worker: %s",
                                fed_e,
                            )

                # Start the query-pack collection tick if its engine is
                # loaded.  Same gate and same reason as the config assignment
                # tick below: assignments cannot exist without the module, so
                # without it the loop would wake every minute to find nothing.
                query_pack_engine_for_tick = module_loader.get_module(
                    "query_pack_engine"
                )
                if query_pack_engine_for_tick is not None:
                    logger.info("=== QUERY PACK TICK STARTUP ===")
                    try:
                        from backend.services.query_pack_tick import (
                            query_pack_tick_service,
                        )

                        query_pack_task = singleton_task(query_pack_tick_service())
                        logger.info("Query pack tick task started: %s", query_pack_task)
                    except Exception as tick_e:  # pylint: disable=broad-except
                        # Never fatal: a scheduler that will not start must not
                        # take the whole server with it.
                        logger.warning(
                            "Failed to start query pack tick task: %s", tick_e
                        )

                # File-watch collection tick (Phase 21.1 S7). Gated like the
                # ticks around it -- run_one_tick() re-checks the same module.
                if module_loader.get_module("config_management_engine"):
                    try:
                        from backend.services.file_watch_tick import (
                            file_watch_tick_service,
                        )

                        _track_background_task(
                            singleton_task(file_watch_tick_service())
                        )
                        logger.info("File watch tick task started")
                    except Exception as tick_e:  # pylint: disable=broad-except
                        # Never fatal: a failed scheduler must not kill the server.
                        logger.warning("File watch tick did not start: %s", tick_e)

                # Start the config-profile assignment tick if the config
                # management engine is loaded.  Same gate as the air-gap tick
                # below and for the same reason: assignments cannot exist
                # without the module, so without it the loop would wake every
                # minute to find nothing.
                config_mgmt_engine_for_tick = module_loader.get_module(
                    "config_management_engine"
                )
                if config_mgmt_engine_for_tick is not None:
                    logger.info("=== CONFIG ASSIGNMENT TICK STARTUP ===")
                    try:
                        from backend.services.config_mgmt_assignment_tick import (
                            config_mgmt_assignment_tick_service,
                        )

                        config_tick_task = singleton_task(
                            config_mgmt_assignment_tick_service()
                        )
                        logger.info(
                            "Config assignment tick task started: %s",
                            config_tick_task,
                        )
                    except Exception as tick_e:  # pylint: disable=broad-except
                        # Never fatal: a scheduler that will not start must not
                        # take the whole server with it.
                        logger.warning(
                            "Failed to start config assignment tick task: %s",
                            tick_e,
                        )

                    # Fleet jobs share the gate: they cannot exist without the
                    # module either, and the runner both launches scheduled
                    # templates and releases the next wave of anything already
                    # running -- the second of which has to survive a restart
                    # mid-job, since a job's state lives in its rows.
                    try:
                        from backend.services.config_mgmt_job_runner import (
                            config_mgmt_job_tick_service,
                        )

                        job_tick_task = singleton_task(config_mgmt_job_tick_service())
                        logger.info(
                            "Config fleet job tick task started: %s",
                            job_tick_task,
                        )
                    except Exception as job_e:  # pylint: disable=broad-except
                        logger.warning(
                            "Failed to start config fleet job tick task: %s",
                            job_e,
                        )

                # Start air-gap collection schedule tick service if the
                # collector engine is loaded.  The /tick endpoint and
                # DB model are always available (OSS-side), but the
                # background tick driver only runs when the engine
                # whose plans the tick produces is actually present --
                # otherwise scheduled runs would queue forever with no
                # consumer.
                collector_engine_for_tick = module_loader.get_module(
                    "airgap_collector_engine"
                )
                if collector_engine_for_tick is not None:
                    logger.info("=== AIRGAP SCHEDULE TICK STARTUP ===")
                    try:
                        from backend.services.airgap_schedule_tick import (
                            airgap_schedule_tick_service,
                        )

                        airgap_tick_task = singleton_task(
                            airgap_schedule_tick_service()
                        )
                        logger.info(
                            "Air-gap schedule tick task started: %s",
                            airgap_tick_task,
                        )
                    except Exception as tick_e:
                        logger.warning(
                            "Failed to start air-gap schedule tick task: %s",
                            tick_e,
                        )

                    # And the run-lifecycle orchestrator.  The
                    # schedule-tick above CREATES QUEUED runs but
                    # nothing else advances them -- the run-tick is
                    # what actually walks a run through MIRRORING ->
                    # STAGING_COMPLETE -> BUILDING_ISO -> ISO_BUILT ->
                    # COMPLETE.  Same gate (collector engine present);
                    # same blast-radius treatment if it fails to start.
                    logger.info("=== AIRGAP RUN ORCHESTRATOR STARTUP ===")
                    try:
                        from backend.services.airgap_run_tick import (
                            airgap_run_tick_service,
                        )

                        airgap_run_task = singleton_task(airgap_run_tick_service())
                        logger.info(
                            "Air-gap run orchestrator started: %s",
                            airgap_run_task,
                        )
                    except Exception as run_e:
                        logger.warning(
                            "Failed to start air-gap run orchestrator: %s",
                            run_e,
                        )

                # Repository-side ingestion orchestrator.  Gated on the
                # repository engine (the other half of the air gap):
                # walks an AirgapIngestionRun through mount -> keyring
                # verify -> copy -> COMPLETE.  Without it, a transferred
                # ISO POSTed to /ingest queues forever with no consumer --
                # the exact gap the collector run-tick above closed for
                # the collector side.
                repository_engine_for_tick = module_loader.get_module(
                    "airgap_repository_engine"
                )
                if repository_engine_for_tick is not None:
                    logger.info("=== AIRGAP INGEST ORCHESTRATOR STARTUP ===")
                    try:
                        from backend.services.airgap_ingest_tick import (
                            airgap_ingest_tick_service,
                        )

                        airgap_ingest_task = singleton_task(
                            airgap_ingest_tick_service()
                        )
                        logger.info(
                            "Air-gap ingest orchestrator started: %s",
                            airgap_ingest_task,
                        )
                    except Exception as ingest_e:
                        logger.warning(
                            "Failed to start air-gap ingest orchestrator: %s",
                            ingest_e,
                        )

                # Start vuln_engine CVE refresh scheduler and staleness check
                vuln_engine = module_loader.get_module("vuln_engine")
                if vuln_engine:
                    vuln_info = vuln_engine.get_module_info()
                    if vuln_info.get("provides_cve_refresh", False):
                        logger.info("=== VULN ENGINE BACKGROUND TASK STARTUP ===")
                        try:
                            from backend.vulnerability.cve_refresh_service import (
                                cve_refresh_service,
                            )

                            # Leader only, cleanup first, the refresh off
                            # the event loop (cve_refresh_service).
                            cve_refresh_task = cve_refresh_service.start_scheduler(
                                db_maker=get_shared_db
                            )
                            logger.info("CVE refresh scheduler started")
                        except Exception as vuln_e:
                            logger.warning(
                                "Failed to start CVE refresh background task: %s",
                                vuln_e,
                            )
            else:
                logger.info("Running as Community Edition (no Pro+ license)")
        except Exception as lic_e:
            logger.warning("License service initialization failed: %s", lic_e)
            logger.info("Continuing as Community Edition")

        # Background ticks, each gating itself on its own license -- in EVERY
        # edition: the backup scheduler is Community, and inside the Pro+
        # branch it never ran without a license (found 2026-11-06, the
        # server-loss drill: no scheduled capture, no export re-prepare).
        start_licensed_ticks()

        # Always ensure Pro+ stub routes are mounted for plugin API compatibility.
        # When Pro+ is active, mount_proplus_routes was already called above and
        # only adds stubs for modules that failed to load. When running as
        # Community Edition, this mounts stubs for ALL Pro+ endpoints so
        # plugin pages show "license required" instead of 422/404 errors.
        if not license_service.is_pro_plus_active:
            logger.info("=== MOUNTING PRO+ STUB ROUTES FOR COMMUNITY EDITION ===")
            mount_proplus_routes(_fastapi_app)

        # Phase 13.2.1: now that OSS + Pro+ (engine or stub) routes are all
        # mounted, fail fast if any two share the same method+path -- this is the
        # only point where the OSS↔Pro+ route seam is fully assembled.
        from backend.startup.route_registration import (  # noqa: PLC0415
            check_route_collisions,
        )

        check_route_collisions(_fastapi_app)

        # Startup: Start the heartbeat monitor service
        logger.info("=== HEARTBEAT MONITOR STARTUP ===")
        logger.info("About to start heartbeat monitor service")
        heartbeat_task = singleton_task(heartbeat_monitor_service())
        logger.info("Heartbeat monitor task created: %s", heartbeat_task)
        logger.info("Heartbeat monitor service started successfully")

        # Phase 12.7: Start the GeoLite2 weekly-refresh background task.
        # Self-skipping when geo_lookup is disabled or no MaxMind license
        # key is configured -- operators who don't want geo-IP just leave
        # the config defaults and the task sleeps forever without doing
        # any work.  See backend/services/geolocation_service.py for
        # the refresh + ipapi.co fallback logic.
        try:
            logger.info("=== GEOLITE2 REFRESH STARTUP ===")
            from backend.services.geolocation_service import (  # noqa: PLC0415
                geolite_refresh_service,
            )

            geolite_refresh_task = singleton_task(geolite_refresh_service())
            logger.info("GeoLite2 refresh task created: %s", geolite_refresh_task)
        except Exception as geo_exc:  # pylint: disable=broad-exception-caught
            logger.warning("Failed to start GeoLite2 refresh task: %s", geo_exc)

        # Phase 23.3 S5 (OSS): release queued clock resyncs in waves and time
        # out the ones whose host went away.
        try:
            from backend.services.clock_resync import (  # noqa: PLC0415
                clock_resync_tick_service,
            )

            _track_background_task(singleton_task(clock_resync_tick_service()))
            # S5b: the fleet NTP policy; auto-resyncs breaching clocks even
            # without config_management_engine or any policy.
            from backend.services.ntp_policy import (  # noqa: PLC0415
                ntp_policy_tick_service,
            )

            _track_background_task(singleton_task(ntp_policy_tick_service()))
        except Exception as resync_exc:  # pylint: disable=broad-exception-caught
            logger.warning("Failed to start the clock resync tick: %s", resync_exc)

        # Startup: Start the custom-metric sample retention loop (OSS).  The
        # tenant ``custom_metric_sample`` table grows unbounded; this daily
        # loop prunes samples older than ``custom_metrics.retention_days``
        # across every provisioned tenant DB (or the single collapsed DB in
        # single-tenant mode).  Tracked like the other fire-and-forget tasks;
        # guarded against a double start.
        global _custom_metric_retention_started  # pylint: disable=global-statement
        if not _custom_metric_retention_started:
            logger.info("=== CUSTOM METRIC RETENTION STARTUP ===")
            try:
                from backend.services.custom_metric_retention import (  # noqa: PLC0415
                    run_custom_metric_retention_loop,
                )

                _track_background_task(
                    singleton_task(run_custom_metric_retention_loop())
                )
                _custom_metric_retention_started = True
                logger.info("Custom-metric retention loop started")
            except Exception as cmr_e:  # pylint: disable=broad-exception-caught
                logger.warning(
                    "Failed to start custom-metric retention loop: %s", cmr_e
                )

        # Startup: refresh every host's available-package catalog daily.
        #
        # Nothing did this before: a host was asked for its packages once, when
        # it had no rows, and never again -- so the catalog froze at enrollment.
        # A bug was accidentally covering the gap by re-requesting forever; the
        # fix removed the accidental refresh along with the 9.4 GB of traffic.
        global _package_catalog_refresh_started  # pylint: disable=global-statement
        if not _package_catalog_refresh_started:
            logger.info("=== PACKAGE CATALOG REFRESH STARTUP ===")
            try:
                from backend.services.package_catalog_refresh import (  # noqa: PLC0415
                    run_package_catalog_refresh_loop,
                )

                _track_background_task(
                    singleton_task(run_package_catalog_refresh_loop())
                )
                _package_catalog_refresh_started = True
                logger.info("Package-catalog refresh loop started")
            except Exception as pcr_e:  # pylint: disable=broad-exception-caught
                logger.warning(
                    "Failed to start package-catalog refresh loop: %s", pcr_e
                )

        # Startup: Start the Graylog health monitor service
        logger.info("=== GRAYLOG HEALTH MONITOR STARTUP ===")
        logger.info("About to start Graylog health monitor service")
        graylog_health_task = asyncio.create_task(graylog_health_monitor_service())
        logger.info("Graylog health monitor task created: %s", graylog_health_task)
        logger.info("Graylog health monitor service started successfully")

        # Startup: Start the message processor service
        logger.info("=== MESSAGE PROCESSOR STARTUP ===")
        logger.info("About to start message processor")

        # Every worker drains the queues (claims are atomic; see 22.2 notes in
        # inbound_processor / outbound_processor).
        message_processor_task = asyncio.create_task(message_processor.start())
        logger.info("Created message processor task: %s", message_processor_task)

        # Startup: Start the discovery beacon service
        logger.info("=== DISCOVERY BEACON STARTUP ===")
        logger.info("About to start discovery beacon service")
        if leadership.is_leader:  # one UDP listener per server, not per worker
            await discovery_beacon.start_beacon_service()
        else:
            _track_background_task(
                singleton_task(discovery_beacon.start_beacon_service())
            )

        logger.info("=== ALL STARTUP TASKS COMPLETED SUCCESSFULLY ===")
        logger.info("Server is ready to accept requests")

    except Exception as e:
        logger.exception("=== EXCEPTION IN LIFESPAN STARTUP ===")
        logger.exception("Exception in lifespan startup: %s", e, exc_info=True)
        logger.exception("Exception type: %s", type(e).__name__)
        logger.exception("Exception args: %s", e.args)
        raise

    loop_watchdog.start()  # logs every stack when the loop stops answering
    try:
        yield
    finally:
        # Shutdown runs however the server stops: a normal exit, a
        # cancellation, or an exception thrown into the lifespan.
        logger.info("=== FASTAPI LIFESPAN SHUTDOWN BEGIN ===")
        loop_watchdog.stop()
        # Shutdown: Stop the license service
        logger.info("Stopping license service")
        try:
            await license_service.shutdown()
            logger.info("License service stopped")
        except Exception as e:
            logger.exception("Error stopping license service: %s", e)

        # Shutdown: Stop the discovery beacon service
        logger.info("Stopping discovery beacon service")
        try:
            await discovery_beacon.stop_beacon_service()
            logger.info("Discovery beacon service stopped")
        except Exception as e:
            logger.exception("Error stopping discovery beacon: %s", e)

        # Shutdown: Stop the message processor service
        logger.info("Stopping message processor service")
        try:
            message_processor.stop()
            if message_processor_task:
                await _stop_task(message_processor_task, "Message processor task")
            logger.info("Message processor service stopped")
        except Exception as e:
            logger.exception("Error stopping message processor: %s", e)

        # Shutdown: Cancel the Graylog health monitor service
        logger.info("Stopping Graylog health monitor service")
        try:
            if graylog_health_task:
                await _stop_task(graylog_health_task, "Graylog health monitor task")
            logger.info("Graylog health monitor service stopped")
        except Exception as e:
            logger.exception("Error stopping Graylog health monitor: %s", e)

        # Shutdown: Cancel the alerting engine background task
        if alerting_task:
            logger.info("Stopping alerting engine background task")
            try:
                await _stop_task(alerting_task, "Alerting engine task")
                logger.info("Alerting engine background task stopped")
            except Exception as e:
                logger.exception("Error stopping alerting engine task: %s", e)

        # Shutdown: Cancel the reporting engine background task
        if reporting_task:
            logger.info("Stopping reporting engine background task")
            try:
                await _stop_task(reporting_task, "Reporting engine task")
                logger.info("Reporting engine background task stopped")
            except Exception as e:
                logger.exception("Error stopping reporting engine task: %s", e)

        # Shutdown: Cancel the audit engine retention background task
        if audit_retention_task:
            logger.info("Stopping audit engine retention background task")
            try:
                await _stop_task(audit_retention_task, "Audit engine retention task")
                logger.info("Audit engine retention background task stopped")
            except Exception as e:
                logger.exception("Error stopping audit engine retention task: %s", e)

        # Shutdown: Cancel the secrets engine rotation background task
        if secrets_rotation_task:
            logger.info("Stopping secrets engine rotation background task")
            try:
                await _stop_task(secrets_rotation_task, "Secrets engine rotation task")
                logger.info("Secrets engine rotation background task stopped")
            except Exception as e:
                logger.exception(  # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
                    "Error stopping secrets engine rotation task (%s)", type(e).__name__
                )

        # Shutdown: Cancel the CVE refresh background task
        if cve_refresh_task:
            logger.info("Stopping CVE refresh background task")
            try:
                await _stop_task(cve_refresh_task, "CVE refresh task")
                logger.info("CVE refresh background task stopped")
            except Exception as e:
                logger.exception("Error stopping CVE refresh task: %s", e)

        # Shutdown: Cancel the automation engine schedule dispatcher (Phase 5)
        if automation_sched_task:
            logger.info("Stopping automation engine schedule dispatcher")
            try:
                await _stop_task(
                    automation_sched_task, "Automation schedule dispatcher"
                )
            except Exception as e:
                logger.exception("Error stopping automation schedule dispatcher: %s", e)

        # Shutdown: Cancel the fleet engine schedule dispatcher (Phase 5)
        if fleet_sched_task:
            logger.info("Stopping fleet engine schedule dispatcher")
            try:
                await _stop_task(fleet_sched_task, "Fleet schedule dispatcher")
            except Exception as e:
                logger.exception("Error stopping fleet schedule dispatcher: %s", e)

        # Shutdown: Stop the CVE refresh scheduler
        try:
            from backend.vulnerability.cve_refresh_service import cve_refresh_service

            await cve_refresh_service.stop_scheduler()
            logger.info("CVE refresh scheduler stopped")
        except Exception as e:
            logger.exception("Error stopping CVE refresh scheduler: %s", e)

        # Shutdown: Cancel the heartbeat monitor service
        logger.info("Stopping heartbeat monitor service")
        try:
            if heartbeat_task:
                await _stop_task(heartbeat_task, "Heartbeat monitor task")
            logger.info("Heartbeat monitor service stopped")
        except Exception as e:
            logger.exception("Error stopping heartbeat monitor: %s", e)

        heartbeat_batch.flush()  # heartbeats recorded since the last flush (22.2)
        await leadership.stop()  # releases the leader lock for the next worker
        # Last: every task above is stopped, so no one still uses the tenant
        # pools; revoke this worker's OpenBAO database leases.
        from backend.multitenancy import bridge  # noqa: PLC0415

        bridge.release_tenant_engines()
        logger.info("=== FASTAPI LIFESPAN SHUTDOWN COMPLETE ===")
