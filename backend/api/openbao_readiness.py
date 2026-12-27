# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""``/api/health/secrets``: is the secret store usable?  (ROADMAP 28.5,
Bryan 2026-12-21: "an OpenBAO outage is seen everywhere".)

A readiness probe beside ``/api/health/db`` for an external monitor (Nagios,
Uptime Kuma, a load balancer) that has no login: 200 when OpenBAO serves
secrets or is not configured on this server, 503 when it is configured and
unreachable or sealed.  Up or down only -- which of the two, and what it
breaks, is on the authenticated ``/api/v1/openbao/health`` -- and it answers
from the same 30 s cached ``sys/health`` probe as the banner, so polling it
cannot make the server hammer OpenBAO.  ``/api/health`` (liveness) is
unchanged: an OpenBAO outage does not make the server itself dead.
"""

from fastapi import FastAPI
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from backend.services import openbao_health


def readiness() -> JSONResponse:
    """The probe's answer (also called from tests)."""
    health = openbao_health.status()
    if not health.get("configured"):
        return JSONResponse(
            status_code=200,
            content={"status": "healthy", "secret_store": "not_configured"},
        )
    if health.get("reachable") and not health.get("sealed"):
        return JSONResponse(
            status_code=200, content={"status": "healthy", "secret_store": "up"}
        )
    return JSONResponse(
        status_code=503, content={"status": "unhealthy", "secret_store": "down"}
    )


def register_secret_store_health(app: FastAPI) -> None:
    """Mount ``GET``/``HEAD /api/health/secrets``."""

    # nosemgrep: sysmanage-route-without-auth -- readiness probe, up/down only
    @app.get("/api/health/secrets")
    @app.head("/api/health/secrets")
    async def health_check_secrets():
        """Readiness of the secret store; the probe runs in a thread so a
        slow OpenBAO never blocks the event loop."""
        return await run_in_threadpool(readiness)
