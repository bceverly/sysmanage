# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
This module provides the main setup and entry point for the SysManage server
process.  It reads and processes the sysmanage.yaml configuration file, sets
up the CORS configuration in the middleware, includes all of the various
routers for the system and then launches the application.
"""

import os
import sys

# A supervised server's parent process imports none of the application: it
# binds the socket and starts the workers, each of which imports this module
# and serves (startup/worker_supervisor.py; 2026-12-19, Bryan: ~270 MB for a
# process that only starts workers was too much on a 4 GB server).
if __name__ == "__main__":
    # Red Hat-family crypto policy: add ML-KEM to the TLS groups of this
    # server's own connections (re-executes once, before OpenSSL is used;
    # ROADMAP 28.18, startup/crypto_policy.py).
    from backend.startup import crypto_policy as _crypto_policy

    CRYPTO_POLICY = _crypto_policy.apply()
    from backend.startup import worker_supervisor as _supervisor

    _PLAN = _supervisor.load_plan()
    if _PLAN:
        sys.exit(_supervisor.run(_PLAN))

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from backend.config import config
from backend.security.tls_policy import uvicorn_tls_kwargs
from backend.startup.cors_config import get_cors_origins
from backend.startup.exception_handlers import register_exception_handlers
from backend.startup.lifecycle import lifespan
from backend.startup.logging_config import configure_logging
from backend.startup.malloc_arenas import cap_arenas
from backend.startup.openapi_config import get_openapi_kwargs
from backend.startup.route_registration import register_app_routes, register_routes
from backend.telemetry.otel_config import setup_telemetry, telemetry_settings
from backend.utils.verbosity_logger import get_logger

# Before the server starts its threads; again in each worker, which imports
# this module.  See startup/malloc_arenas.py.
cap_arenas()

# Initialize logger for startup debugging
startup_logger = get_logger("backend.startup")
startup_logger.info("=== STARTUP DEBUG LOGGING INITIALIZED ===")
startup_logger.info("Logger type: %s", type(startup_logger).__name__)
startup_logger.info("Python version: %s", sys.version)
startup_logger.info("Current working directory: %s", os.getcwd())
startup_logger.info("Environment variables count: %d", len(os.environ))

# Parse the /etc/sysmanage.yaml file
startup_logger.info("=== LOADING CONFIGURATION ===")
try:
    app_config = config.get_config()
    startup_logger.info("Configuration loaded successfully")
    startup_logger.info("Config keys: %s", list(app_config.keys()))
    startup_logger.info("WebUI config: %s", app_config.get("webui", "NOT FOUND"))
    startup_logger.info("API config: %s", app_config.get("api", "NOT FOUND"))
except Exception as e:
    startup_logger.exception("Failed to load configuration: %s", e, exc_info=True)
    raise

# Configure logging with UTC timestamp formatter
configure_logging()

# Start the application
startup_logger.info("=== CREATING FASTAPI APPLICATION ===")
startup_logger.info("Creating FastAPI app with lifespan manager")
app = FastAPI(lifespan=lifespan, **get_openapi_kwargs())
startup_logger.info("FastAPI app created successfully")
startup_logger.info(
    "App info - Title: %s, Version: %s",
    getattr(app, "title", "Not set"),
    getattr(app, "version", "Not set"),
)

# Set up OpenTelemetry instrumentation
startup_logger.info("=== SETTING UP OPENTELEMETRY ===")
try:
    setup_telemetry(
        app,
        service_name="sysmanage",
        service_version="1.0.0",
        **telemetry_settings(),
    )
    startup_logger.info("OpenTelemetry setup completed")
except Exception as e:
    startup_logger.warning(f"OpenTelemetry setup failed (non-fatal): {e}")
startup_logger.info("=== OPENTELEMETRY SETUP COMPLETE ===")

# Set up the CORS configuration - dynamically discover hostnames
startup_logger.info("=== SETTING UP CORS CONFIGURATION ===")
webui_port = app_config["webui"]["port"]
api_port = app_config["api"]["port"]
startup_logger.info("Ports from config - WebUI: %s, API: %s", webui_port, api_port)

# Get dynamic origins including hostname discovery
startup_logger.info("Calling get_cors_origins()")
origins = get_cors_origins(webui_port, api_port)
startup_logger.info("Initial origins count: %d", len(origins))

# Add any additional origins specified in config
if "cors" in app_config and "additional_origins" in app_config["cors"]:
    additional = app_config["cors"]["additional_origins"]
    startup_logger.info("Adding additional origins from config: %s", additional)
    origins.extend(additional)
else:
    startup_logger.info("No additional CORS origins in config")

# Add HTTPS origins if certificates are configured
cert_file = app_config["api"].get("certFile")
key_file = app_config["api"].get("keyFile")
startup_logger.info("SSL cert config - certFile: %s, keyFile: %s", cert_file, key_file)
if cert_file and key_file:
    https_origins = []
    for origin in origins:
        https_origins.append(origin.replace("http://", "https://"))  # NOSONAR
    startup_logger.info("Adding HTTPS origins: %d origins", len(https_origins))
    origins.extend(https_origins)
else:
    startup_logger.info("No SSL certificates configured, skipping HTTPS origins")

# Debug logging
startup_logger.info("=== FINAL CORS CONFIGURATION ===")
startup_logger.info("WebUI Port: %s", webui_port)
startup_logger.info("API Port: %s", api_port)
startup_logger.info("Total origins count: %d", len(origins))
startup_logger.info("First 10 origins: %s", origins[:10] if origins else [])
if len(origins) > 10:
    startup_logger.info("... and %d more origins", len(origins) - 10)

# Bind the active tenant (from the JWT) for per-tenant config resolution.
# No-op when multi-tenancy is disabled (the default).  Added BEFORE CORS so that
# CORSMiddleware is the last middleware in the chain (Starlette runs middleware
# in reverse order of registration, so CORS must be registered last to remain
# the outermost layer and tag every response -- including error responses).
from backend.startup.tenant_middleware import ActiveTenantMiddleware  # noqa: E402

# Every authenticated state change gets an audit entry (ROADMAP 28.5).  Added
# before the tenant middleware, so inside it: the entry goes to the log of the
# tenant the request worked in.
from backend.startup.audit_trail_middleware import (  # noqa: E402
    AuditTrailMiddleware,
)

# Four-eyes rate-based hold (28.5): innermost, so a route's RateHeld reaches it
# directly and the active tenant is already bound around it.
from backend.startup.fleet_rate_middleware import FleetRateMiddleware  # noqa: E402

app.add_middleware(FleetRateMiddleware)
app.add_middleware(AuditTrailMiddleware)
app.add_middleware(ActiveTenantMiddleware)
startup_logger.info("Active-tenant middleware added")

# Name the request in database-pool warnings (backend/persistence/pool_watch.py).
from backend.persistence.pool_watch import RequestLabel  # noqa: E402

app.add_middleware(RequestLabel)

from backend.config.bind_policy import check_api_bind, resolve_api_bind_host

# Request rate limiting (Phase 13.2).  Opt-in (disabled by default); added
# inside CORS so CORS preflight is handled first and never counted.
from backend.startup.rate_limit_middleware import RateLimitMiddleware  # noqa: E402

app.add_middleware(RateLimitMiddleware)
startup_logger.info("Rate-limit middleware added")

# Answer each request in the language the user picked in the UI (its
# Accept-Language), per request, so concurrent users never share one.
# Outside the rate limiter so its refusal is in that language too.
from backend.startup.language_middleware import (  # noqa: E402
    RequestLanguageMiddleware,
)

app.add_middleware(RequestLanguageMiddleware)

# Phase 13.2.1 bridge RETIRED: the ApiVersionMiddleware /api/v1->/api rewrite is
# gone.  Every feature now serves natively under /api/v1 (all migration slices
# complete), so the bridge was dead code -- /api/v1 requests match native routes
# directly and the deliberately-unversioned surfaces (agent, auth/mfa, IdP
# SSO/ACS, SCIM) keep their bare /api paths.

# CORS MUST be added LAST so it is the outermost middleware (Starlette runs
# middleware in reverse order of registration) and tags every response,
# including error responses.
startup_logger.info("Adding CORS middleware to FastAPI app")
# NOSONAR below: ProxyAuthMiddleware is deliberately outside CORS (see its
# comment); it never answers a request, so CORS still tags every response.
app.add_middleware(  # NOSONAR
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Authorization"],
)
startup_logger.info("CORS middleware added successfully")

# nginx's proxy secret (2026-12-22): OUTSIDE CORS, so nothing -- CORS
# included -- reads X-SSL-Client-Cert or X-Forwarded-For before the request
# is proved to have come through nginx (startup/proxy_auth_middleware.py).
# It never answers a request itself, so CORS still tags every response.
from backend.startup.proxy_auth_middleware import ProxyAuthMiddleware  # noqa: E402

app.add_middleware(ProxyAuthMiddleware)

# Add exception handlers to ensure CORS headers are always present
register_exception_handlers(app, origins)

# Register all API routes
register_routes(app)

# Register basic application routes
register_app_routes(app)

# Secret store readiness beside /api/health/db (ROADMAP 28.5)
from backend.api.openbao_readiness import (  # noqa: E402
    register_secret_store_health,
)

register_secret_store_health(app)


def serve_worker(sockets) -> None:
    """Serve as one worker of the supervised server, on its parent's socket."""
    _serve(sockets)


def _serve(sockets=None) -> None:  # pylint: disable=too-many-locals,too-many-statements
    """Start uvicorn: alone, with uvicorn's workers, or on given sockets."""
    startup_logger.info("=== STARTING UVICORN SERVER ===")
    startup_logger.info("Main module entry point reached")

    # Check if SSL certificates are configured
    startup_logger.info("Checking SSL certificate configuration")
    ssl_config = {}
    key_file = app_config["api"].get("keyFile")
    cert_file = app_config["api"].get("certFile")
    chain_file = app_config["api"].get("chainFile")

    startup_logger.info("SSL Config - keyFile: %s", key_file)
    startup_logger.info("SSL Config - certFile: %s", cert_file)
    startup_logger.info("SSL Config - chainFile: %s", chain_file)

    if key_file and cert_file:
        startup_logger.info("SSL certificates found, configuring HTTPS")
        # AEAD-only ciphers: no CBC suites (Lucky Thirteen); see tls_policy.
        ssl_config = uvicorn_tls_kwargs(key_file, cert_file, chain_file)
        startup_logger.info("SSL config: %s", ssl_config)
    else:
        startup_logger.info("No SSL certificates configured, using HTTP")

    # Configure uvicorn logging to match our format
    startup_logger.info("Configuring uvicorn logging")
    log_config = uvicorn.config.LOGGING_CONFIG
    startup_logger.info("Original uvicorn log config keys: %s", list(log_config.keys()))

    # Update both formatters to use our custom UTC timestamp format
    startup_logger.info("Setting custom formatters for uvicorn")
    log_config["formatters"]["access"] = {
        "()": "backend.utils.logging_formatter.UTCTimestampFormatter",
        "fmt": "%(levelname)s: %(name)s: %(message)s",
    }
    log_config["formatters"]["default"] = {
        "()": "backend.utils.logging_formatter.UTCTimestampFormatter",
        "fmt": "%(levelname)s: %(name)s: %(message)s",
    }
    startup_logger.info("Uvicorn logging configuration complete")

    # Prepare uvicorn configuration
    # Dev mode binds every interface so agents on this machine AND elsewhere on
    # the LAN can reach the API with no extra configuration; production keeps
    # the configured loopback address, which is all nginx needs.
    host = resolve_api_bind_host(app_config)
    port = app_config["api"]["port"]

    # A wildcard bind publishes the API directly, bypassing nginx -- and agent
    # registration is unauthenticated by design.  Warn loudly rather than refuse:
    # see backend/config/bind_policy.py for why.
    check_api_bind(app_config, startup_logger)
    ws_ping_interval = 60.0  # pylint: disable=invalid-name
    ws_ping_timeout = 60.0  # pylint: disable=invalid-name
    ws_max_size = 100 * 1024 * 1024  # 100MB max message size for software inventory

    startup_logger.info("=== UVICORN CONFIGURATION ===")
    startup_logger.info("Host: %s", host)
    startup_logger.info("Port: %s", port)
    startup_logger.info("WebSocket ping interval: %s seconds", ws_ping_interval)
    startup_logger.info("WebSocket ping timeout: %s seconds", ws_ping_timeout)
    startup_logger.info(
        "WebSocket max message size: %s MB", ws_max_size / (1024 * 1024)
    )
    startup_logger.info("SSL enabled: %s", bool(ssl_config))
    startup_logger.info("Log level: INFO")

    # There used to be a pre-flight bind here: a throwaway socket bound to
    # (host, port) purely so a busy port produced a friendlier message than
    # uvicorn's.  Removed 2026-08-14, and not only because it was the standing
    # source of CodeQL py/bind-socket-all-network-interfaces.
    #
    # It never earned its keep.  uvicorn binds the same socket a moment later
    # and says "[Errno 98] error while attempting to bind on address
    # ('0.0.0.0', 443): address already in use" -- the address, the port and the
    # reason.  And because the probe released the port before uvicorn claimed
    # it, the check was a race: a "successful" result guaranteed nothing about
    # the bind that actually mattered, which is the worst property a pre-flight
    # check can have.
    #
    # The bind that IS worth policing -- a wildcard outside dev mode -- is
    # policed above by check_api_bind(), which warns rather than probes.
    startup_logger.info("=== LAUNCHING UVICORN SERVER ===")
    startup_logger.info("About to call uvicorn.run()")

    # Workers: sized for this machine unless sysmanage.yaml (api.workers) or
    # SYSMANAGE_UVICORN_WORKERS says otherwise (Phase 22.2; startup/workers.py).
    # Exported so every worker -- and its pool sizing and leader election --
    # sees the same count.  >1 worker needs an import string (uvicorn
    # re-imports the app per worker) and PostgreSQL.
    from backend.persistence.db import get_database_url  # noqa: E402
    from backend.startup import workers as worker_count  # noqa: E402

    workers, why = worker_count.resolve(
        app_config, get_database_url().startswith("sqlite")
    )
    os.environ[worker_count.ENV_VAR] = str(workers)
    startup_logger.info("Server workers: %d (%s)", workers, why)
    run_kwargs = {
        "host": host,
        "port": port,
        "ws_ping_interval": ws_ping_interval,  # match agent config (default 20s)
        "ws_ping_timeout": ws_ping_timeout,  # handle large message transmissions
        "ws_max_size": ws_max_size,  # 100MB for large software inventories
        "log_config": log_config,
        # Off: uvicorn believed X-Forwarded-For / X-Forwarded-Proto from any
        # loopback process.  ProxyAuthMiddleware applies them, from nginx only.
        "proxy_headers": False,
        **ssl_config,
    }
    try:
        if sockets is not None:
            # A worker of the supervised server (startup/worker_supervisor):
            # it serves on the socket its parent bound.
            uvicorn.Server(uvicorn.Config(app, **run_kwargs)).run(sockets=sockets)
        elif workers > 1:
            startup_logger.info("Launching uvicorn with %d workers", workers)
            uvicorn.run(
                "backend.main:app",
                workers=workers,
                timeout_worker_healthcheck=worker_count.healthcheck_timeout(app_config),
                **run_kwargs,
            )
        else:
            uvicorn.run(app, **run_kwargs)
    except Exception as e:
        startup_logger.exception("UVICORN SERVER STARTUP FAILED: %s", e, exc_info=True)
        startup_logger.exception("Server startup exception details:")
        startup_logger.exception("Exception type: %s", type(e).__name__)
        startup_logger.exception("Exception args: %s", e.args)
        raise

    startup_logger.info("Uvicorn.run() completed - this should not normally be reached")
    startup_logger.info("If you see this message, the server has shut down")


if __name__ == "__main__":
    _serve()
