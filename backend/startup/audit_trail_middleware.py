# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Every change a signed-in person or API key makes is in the audit log
(ROADMAP 28.5).

Feature code writes its own, descriptive audit entries, but a review found
privileged changes that wrote none: an API key created or revoked, a password
changed, invitations, SCIM provisioning, identity providers, server
settings.  Rather than trust every present and future route to remember,
this middleware writes one entry for each state-changing request (POST, PUT,
PATCH, DELETE) that an authenticated user or API key made and that wrote no
audit entry of its own: who, the route, the status, the address.  A route
that audits itself (``AuditService.log`` marks the request) gets no second,
generic entry.  ``JWTBearer`` marks the
request with its principal; requests it never authenticated (agents, the
login itself, anonymous routes) are not recorded here.

The entry names the route's template (``/api/v1/user/{user_id}``), never
the request's query string, so nothing secret a client put in a URL is
copied into the log.  A refused request (4xx) is recorded as a failure: an
attempt at a privileged action is worth seeing too.  Personal preferences
(column layouts, dashboard cards) are skipped as noise.  The write happens
after the response is sent, on a worker thread, and never fails the request.
"""

import logging
from typing import Optional

from starlette.concurrency import run_in_threadpool

logger = logging.getLogger(__name__)

MUTATING = frozenset({"POST", "PUT", "PATCH", "DELETE"})
PRINCIPAL_KEY = "audit_principal"

# Route templates (prefix match) that only change the caller's own view.
SKIPPED_PREFIXES = (
    "/api/v1/user-preferences/",
    "/api/user-preferences/",
)


def remember_principal(request, user_id: Optional[str], via: str) -> None:
    """Called by JWTBearer once a request is authenticated."""
    try:
        request.state.audit_principal = {"user_id": user_id, "via": via}
    except Exception:  # pylint: disable=broad-exception-caught
        pass  # a request without state is simply not attributed


def _route_template(scope) -> str:
    route = scope.get("route")
    return str(getattr(route, "path", None) or scope.get("path") or "")


def _client(scope) -> Optional[str]:
    from backend.security.client_address import (  # noqa: PLC0415
        client_address,
    )

    peer = (scope.get("client") or (None, None))[0]
    forwarded = None
    for name, value in scope.get("headers") or []:
        if name == b"x-forwarded-for":
            forwarded = value.decode("latin-1")
    try:
        return client_address(peer, forwarded)
    except Exception:  # pylint: disable=broad-exception-caught
        return peer


def _write(principal: dict, method: str, template: str, status: int, client) -> None:
    from sqlalchemy.orm import sessionmaker  # noqa: PLC0415

    from backend.persistence import db as db_module  # noqa: PLC0415
    from backend.persistence.models import User  # noqa: PLC0415
    from backend.services.audit_service import (  # noqa: PLC0415
        ActionType,
        AuditService,
        EntityType,
        Result,
    )

    username = principal.get("user_id")
    session = sessionmaker(
        autocommit=False, autoflush=False, bind=db_module.get_engine()
    )()
    try:
        user = session.query(User).filter(User.userid == username).first()
        # write_entry, not log: this entry must not count as the route's own
        AuditService.write_entry(
            db=session,
            user_id=user.id if user is not None else None,
            username=username,
            action_type=ActionType.EXECUTE,
            entity_type=EntityType.API_REQUEST,
            entity_name=template[:255],
            description=f"{method} {template} -> {status}",
            result=Result.SUCCESS if status < 400 else Result.FAILURE,
            details={
                "method": method,
                "route": template,
                "status": status,
                "via": principal.get("via"),
            },
            ip_address=client,
            category="API",
            entry_type=method,
        )
    finally:
        session.close()


class AuditTrailMiddleware:  # pylint: disable=too-few-public-methods
    """ASGI middleware: one audit entry per authenticated state change."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or scope.get("method") not in MUTATING:
            await self.app(scope, receive, send)
            return
        from backend.services.audit_service import REQUEST_AUDIT  # noqa: PLC0415

        status = {"code": 500}
        holder = {"audited": False}
        marker = REQUEST_AUDIT.set(holder)

        async def recording_send(message):
            if message.get("type") == "http.response.start":
                status["code"] = int(message.get("status", 500))
            await send(message)

        try:
            await self.app(scope, receive, recording_send)
        finally:
            REQUEST_AUDIT.reset(marker)
            if not holder["audited"]:
                await self._record(scope, status["code"])

    @staticmethod
    async def _record(scope, status: int) -> None:
        principal = (scope.get("state") or {}).get(PRINCIPAL_KEY)
        if not principal or status == 401:
            return
        template = _route_template(scope)
        if template.startswith(SKIPPED_PREFIXES):
            return
        try:
            await run_in_threadpool(
                _write, principal, scope.get("method"), template, status, _client(scope)
            )
        except Exception as error:  # pylint: disable=broad-exception-caught
            logger.error("Could not write the request's audit entry: %s", error)
