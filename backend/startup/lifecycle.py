# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Application lifecycle management module for the SysManage server.

This module provides the FastAPI lifespan context manager that handles
startup and shutdown events including certificate generation, heartbeat
monitoring, message processing, and discovery beacon services.  The Pro+
engine startup lives in ``backend.startup.lifecycle_engines``.
"""

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI

from backend.api.proplus_routes import mount_proplus_routes
from backend.discovery.discovery_service import discovery_beacon
from backend.licensing.license_service import license_service
from backend.monitoring.graylog_health_monitor import graylog_health_monitor_service
from backend.monitoring.heartbeat_monitor import heartbeat_monitor_service
from backend.persistence.db import get_engine
from backend.security.certificate_manager import certificate_manager
from backend.services.background_ticks import start_licensed_ticks
from backend.startup import loop_watchdog
from backend.startup.leadership import check_worker_support, leadership, singleton_task
from backend.startup.lifecycle_engines import (
    _track_background_task,
    initialize_license,
)
from backend.utils.verbosity_logger import get_logger
from backend.websocket import heartbeat_batch
from backend.websocket.message_processor import message_processor

logger = get_logger("backend.startup.lifecycle")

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


def _ensure_certificates_and_invariants() -> None:
    """Generate server certificates and enforce the deployment invariants."""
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


def _overlay_secrets() -> None:
    """Overlay secrets from OpenBAO onto the in-memory config + auth globals.

    jwt_secret / password_salt / admin_password / DB password.  No-op when
    OpenBAO is disabled/empty -- the YAML values loaded at import remain in
    force.  See docs/planning/config-classification.md (Phase 13.1.H).
    """
    logger.info("=== SECRETS OVERLAY (OpenBAO) ===")
    from backend.config.secrets_bootstrap import (  # noqa: PLC0415
        refresh_secrets_from_openbao,
    )

    refresh_secrets_from_openbao()
    # 28.28: never run on a published jwt_secret (dev mode excepted).
    from backend.startup.jwt_secret_guard import enforce_configured_jwt_secret

    enforce_configured_jwt_secret()


def _overlay_db_logging() -> None:
    """Apply DB-stored server logging (Phase 13.3).

    configure_logging ran at import from the yaml file; now the DB is
    reachable, so overlay the server's stored logging setting (DB wins over
    yaml).
    """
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


def _mount_routes_and_check(fastapi_app: FastAPI) -> None:
    """Mount Community stub routes when needed and check for collisions."""
    # Always ensure Pro+ stub routes are mounted for plugin API compatibility.
    # When Pro+ is active, mount_proplus_routes was already called above and
    # only adds stubs for modules that failed to load. When running as
    # Community Edition, this mounts stubs for ALL Pro+ endpoints so
    # plugin pages show "license required" instead of 422/404 errors.
    if not license_service.is_pro_plus_active:
        logger.info("=== MOUNTING PRO+ STUB ROUTES FOR COMMUNITY EDITION ===")
        mount_proplus_routes(fastapi_app)

    # Phase 13.2.1: now that OSS + Pro+ (engine or stub) routes are all
    # mounted, fail fast if any two share the same method+path -- this is the
    # only point where the OSS↔Pro+ route seam is fully assembled.
    from backend.startup.route_registration import (  # noqa: PLC0415
        check_route_collisions,
    )

    check_route_collisions(fastapi_app)


def _start_geolite_refresh(tasks: dict) -> None:
    """Phase 12.7: Start the GeoLite2 weekly-refresh background task.

    Self-skipping when geo_lookup is disabled or no MaxMind license key is
    configured -- operators who don't want geo-IP just leave the config
    defaults and the task sleeps forever without doing any work.  See
    backend/services/geolocation_service.py for the refresh + ipapi.co
    fallback logic.
    """
    try:
        logger.info("=== GEOLITE2 REFRESH STARTUP ===")
        from backend.services.geolocation_service import (  # noqa: PLC0415
            geolite_refresh_service,
        )

        geolite_refresh_task = singleton_task(geolite_refresh_service())
        tasks["geolite_refresh_task"] = geolite_refresh_task
        logger.info("GeoLite2 refresh task created: %s", geolite_refresh_task)
    except Exception as geo_exc:  # pylint: disable=broad-exception-caught
        logger.warning("Failed to start GeoLite2 refresh task: %s", geo_exc)


def _start_clock_resync() -> None:
    """Phase 23.3 S5 (OSS): release queued clock resyncs in waves.

    Also times out the ones whose host went away.
    """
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


def _start_custom_metric_retention() -> None:
    """Start the custom-metric sample retention loop (OSS).

    The tenant ``custom_metric_sample`` table grows unbounded; this daily
    loop prunes samples older than ``custom_metrics.retention_days`` across
    every provisioned tenant DB (or the single collapsed DB in single-tenant
    mode).  Tracked like the other fire-and-forget tasks; guarded against a
    double start.
    """
    global _custom_metric_retention_started  # pylint: disable=global-statement
    if _custom_metric_retention_started:
        return
    logger.info("=== CUSTOM METRIC RETENTION STARTUP ===")
    try:
        from backend.services.custom_metric_retention import (  # noqa: PLC0415
            run_custom_metric_retention_loop,
        )

        _track_background_task(singleton_task(run_custom_metric_retention_loop()))
        _custom_metric_retention_started = True
        logger.info("Custom-metric retention loop started")
    except Exception as cmr_e:  # pylint: disable=broad-exception-caught
        logger.warning("Failed to start custom-metric retention loop: %s", cmr_e)


def _start_audit_chain_sealer() -> None:
    """Start the audit chain sealer (OSS, ROADMAP 28.5): seals new audit
    rows into each database's hash chain every few seconds; leader only."""
    try:
        from backend.services.audit_chain import (  # noqa: PLC0415
            audit_chain_tick_service,
        )

        _track_background_task(singleton_task(audit_chain_tick_service()))
    except Exception as chain_exc:  # pylint: disable=broad-exception-caught
        logger.warning("Failed to start the audit chain sealer: %s", chain_exc)


def _start_openbao_token_renewal() -> None:
    """Renew the server's periodic OpenBAO token (ROADMAP 28.5); leader only."""
    try:
        from backend.services.vault_service import (  # noqa: PLC0415
            token_renewal_service,
        )

        _track_background_task(singleton_task(token_renewal_service()))
    except Exception as renew_exc:  # pylint: disable=broad-exception-caught
        logger.warning("Failed to start the OpenBAO renewal tick: %s", renew_exc)


def _start_secret_delete_retries() -> None:
    """Retry automation secret deletes OpenBAO refused (ROADMAP 28.5); leader
    only.  OSS, so a lapsed license never leaves values behind in OpenBAO."""
    try:
        from backend.services import automation_secret_deletes  # noqa: PLC0415

        task = automation_secret_deletes.start()
        if task is not None:
            _track_background_task(task)
    except Exception as retry_exc:  # pylint: disable=broad-exception-caught
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure -- an import or task start error; no path or value is in scope
        logger.warning("Failed to start secret delete retries: %s", retry_exc)


def _start_openbao_watch() -> None:
    """Log OpenBAO outages and recoveries (ROADMAP 28.5); leader only, and
    only when OpenBAO is configured."""
    try:
        from backend.services import openbao_watch  # noqa: PLC0415

        task = openbao_watch.start()
        if task is not None:
            _track_background_task(task)
    except Exception as watch_exc:  # pylint: disable=broad-exception-caught
        logger.warning("Failed to start the OpenBAO outage watch: %s", watch_exc)


def _start_package_catalog_refresh() -> None:
    """Refresh every host's available-package catalog daily.

    Nothing did this before: a host was asked for its packages once, when it
    had no rows, and never again -- so the catalog froze at enrollment.  A bug
    was accidentally covering the gap by re-requesting forever; the fix
    removed the accidental refresh along with the 9.4 GB of traffic.
    """
    global _package_catalog_refresh_started  # pylint: disable=global-statement
    if _package_catalog_refresh_started:
        return
    logger.info("=== PACKAGE CATALOG REFRESH STARTUP ===")
    try:
        from backend.services.package_catalog_refresh import (  # noqa: PLC0415
            run_package_catalog_refresh_loop,
        )

        _track_background_task(singleton_task(run_package_catalog_refresh_loop()))
        _package_catalog_refresh_started = True
        logger.info("Package-catalog refresh loop started")
    except Exception as pcr_e:  # pylint: disable=broad-exception-caught
        logger.warning("Failed to start package-catalog refresh loop: %s", pcr_e)


def _start_core_services(tasks: dict) -> None:
    """Start the heartbeat monitor and the OSS background loops."""
    # Startup: Start the heartbeat monitor service
    logger.info("=== HEARTBEAT MONITOR STARTUP ===")
    logger.info("About to start heartbeat monitor service")
    tasks["heartbeat_task"] = singleton_task(heartbeat_monitor_service())
    logger.info("Heartbeat monitor task created: %s", tasks["heartbeat_task"])
    logger.info("Heartbeat monitor service started successfully")

    _start_geolite_refresh(tasks)
    _start_clock_resync()
    _start_custom_metric_retention()
    _start_package_catalog_refresh()
    _start_audit_chain_sealer()
    _start_openbao_token_renewal()
    _start_secret_delete_retries()
    _start_openbao_watch()

    # Startup: Start the Graylog health monitor service
    logger.info("=== GRAYLOG HEALTH MONITOR STARTUP ===")
    logger.info("About to start Graylog health monitor service")
    tasks["graylog_health_task"] = asyncio.create_task(graylog_health_monitor_service())
    logger.info("Graylog health monitor task created: %s", tasks["graylog_health_task"])
    logger.info("Graylog health monitor service started successfully")

    # Startup: Start the message processor service
    logger.info("=== MESSAGE PROCESSOR STARTUP ===")
    logger.info("About to start message processor")

    # Every worker drains the queues (claims are atomic; see 22.2 notes in
    # inbound_processor / outbound_processor).
    tasks["message_processor_task"] = asyncio.create_task(message_processor.start())
    logger.info("Created message processor task: %s", tasks["message_processor_task"])


async def _start_discovery_beacon() -> None:
    """Start the discovery beacon service."""
    logger.info("=== DISCOVERY BEACON STARTUP ===")
    logger.info("About to start discovery beacon service")
    if leadership.is_leader:  # one UDP listener per server, not per worker
        await discovery_beacon.start_beacon_service()
    else:
        _track_background_task(singleton_task(discovery_beacon.start_beacon_service()))


def _request_nginx_mtls() -> None:
    """28.4: once the CA exists (made above on a first start), have the root
    helper write nginx's agent-mtls snippet if the package could not yet."""
    from backend.services import server_restart  # noqa: PLC0415

    try:
        server_restart.request_nginx_mtls(str(certificate_manager.ca_cert_path))
    except Exception as exc:  # pylint: disable=broad-exception-caught
        logger.warning("Agent certificate request for nginx skipped: %s", exc)


async def _startup(fastapi_app: FastAPI, tasks: dict) -> None:
    """Run every startup step in order; ``tasks`` receives the task handles."""
    _ensure_certificates_and_invariants()

    # Phase 22.2: with several workers, one leader runs the server-wide
    # background work (every singleton_task below); see leadership.py.
    check_worker_support(get_engine())
    await leadership.start(get_engine())

    _overlay_secrets()
    _overlay_db_logging()

    # Post-quantum (28.18): nginx's flag file follows the stored setting.
    from backend.services import post_quantum  # noqa: PLC0415

    post_quantum.reconcile()
    post_quantum.warn_if_fips_override()

    # Agent certificates (28.4): enforced on a new installation; an existing
    # one keeps its mode until the admin switches.
    from backend.security import agent_mtls_defaults  # noqa: PLC0415

    agent_mtls_defaults.reconcile()
    _request_nginx_mtls()

    # Startup: Initialize Pro+ license service (and, when active, its engines)
    await initialize_license(fastapi_app, tasks)

    # Background ticks, each gating itself on its own license -- in EVERY
    # edition: the backup scheduler is Community, and inside the Pro+
    # branch it never ran without a license (found 2026-11-06, the
    # server-loss drill: no scheduled capture, no export re-prepare).
    start_licensed_ticks()

    _mount_routes_and_check(fastapi_app)
    _start_core_services(tasks)
    await _start_discovery_beacon()

    logger.info("=== ALL STARTUP TASKS COMPLETED SUCCESSFULLY ===")
    logger.info("Server is ready to accept requests")
    # The worker supervisor starts a replacement worker before it retires an
    # old one; this tells it the replacement is up (engine_recycle).
    from backend.licensing import engine_recycle  # noqa: PLC0415

    engine_recycle.mark_ready()


@asynccontextmanager
async def lifespan(_fastapi_app: FastAPI):  # NOSONAR
    """
    Application lifespan manager to handle startup and shutdown events.
    """
    logger.info("=== FASTAPI LIFESPAN STARTUP BEGIN ===")
    logger.info("lifespan function called with app: %s", type(_fastapi_app).__name__)
    logger.info("FastAPI app instance ID: %s", id(_fastapi_app))

    # Every task handle startup creates.  Held here, by the suspended
    # lifespan frame, so none is garbage-collected mid-flight; shutdown
    # cancels the ones it owns.
    tasks: dict = {}

    try:
        await _startup(_fastapi_app, tasks)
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
        await _shutdown(tasks)


async def _stop_core_services(tasks: dict) -> None:
    """Stop the license service, discovery beacon, processor and Graylog."""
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
        if tasks.get("message_processor_task"):
            await _stop_task(tasks["message_processor_task"], "Message processor task")
        logger.info("Message processor service stopped")
    except Exception as e:
        logger.exception("Error stopping message processor: %s", e)

    # Shutdown: Cancel the Graylog health monitor service
    logger.info("Stopping Graylog health monitor service")
    try:
        if tasks.get("graylog_health_task"):
            await _stop_task(
                tasks["graylog_health_task"], "Graylog health monitor task"
            )
        logger.info("Graylog health monitor service stopped")
    except Exception as e:
        logger.exception("Error stopping Graylog health monitor: %s", e)


def _log_secrets_stop_error(e: Exception) -> None:
    # Logs only the exception class name, never a secret.
    logger.exception(  # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
        "Error stopping secrets engine rotation task (%s)", type(e).__name__
    )


# Pro+ engine tasks canceled at shutdown, in order:
# (task key, "stopping" message, task name, "stopped" message, error handler)
_ENGINE_STOPS = (
    (
        "alerting_task",
        "Stopping alerting engine background task",
        "Alerting engine task",
        "Alerting engine background task stopped",
        lambda e: logger.exception("Error stopping alerting engine task: %s", e),
    ),
    (
        "reporting_task",
        "Stopping reporting engine background task",
        "Reporting engine task",
        "Reporting engine background task stopped",
        lambda e: logger.exception("Error stopping reporting engine task: %s", e),
    ),
    (
        "audit_retention_task",
        "Stopping audit engine retention background task",
        "Audit engine retention task",
        "Audit engine retention background task stopped",
        lambda e: logger.exception("Error stopping audit engine retention task: %s", e),
    ),
    (
        "secrets_rotation_task",
        "Stopping secrets engine rotation background task",
        "Secrets engine rotation task",
        "Secrets engine rotation background task stopped",
        _log_secrets_stop_error,
    ),
    (
        "cve_refresh_task",
        "Stopping CVE refresh background task",
        "CVE refresh task",
        "CVE refresh background task stopped",
        lambda e: logger.exception("Error stopping CVE refresh task: %s", e),
    ),
    (
        "automation_sched_task",
        "Stopping automation engine schedule dispatcher",
        "Automation schedule dispatcher",
        None,
        lambda e: logger.exception(
            "Error stopping automation schedule dispatcher: %s", e
        ),
    ),
    (
        "fleet_sched_task",
        "Stopping fleet engine schedule dispatcher",
        "Fleet schedule dispatcher",
        None,
        lambda e: logger.exception("Error stopping fleet schedule dispatcher: %s", e),
    ),
)


async def _stop_engine_tasks(tasks: dict) -> None:
    """Cancel each Pro+ engine background task that was started."""
    for key, stopping, name, stopped, on_error in _ENGINE_STOPS:
        task = tasks.get(key)
        if not task:
            continue
        logger.info(stopping)
        try:
            await _stop_task(task, name)
            if stopped:
                logger.info(stopped)
        except Exception as e:
            on_error(e)


async def _shutdown(tasks: dict) -> None:
    """Stop every service startup began, then release the shared resources."""
    logger.info("=== FASTAPI LIFESPAN SHUTDOWN BEGIN ===")
    loop_watchdog.stop()
    await _stop_core_services(tasks)
    await _stop_engine_tasks(tasks)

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
        if tasks.get("heartbeat_task"):
            await _stop_task(tasks["heartbeat_task"], "Heartbeat monitor task")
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
