# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Settings for agent mutual TLS (ROADMAP 25.10).

``GET /api/agent-certificates`` -- the rollout mode (off / optional /
enforced) and where the fleet stands: how many approved hosts present a
certificate, which do not yet, and how many are expiring or expired.

``POST /api/agent-certificates/request`` (28.4) -- the upgrade path for an
existing fleet: ask the agents on the named hosts (or every approved host not
presenting a valid certificate) to request a certificate now and reconnect to
present it, instead of waiting for their daily check.  Hosts whose agent says
it cannot (too old to know the command) are listed: they need an agent update.

``PUT /api/agent-certificates`` -- change the mode.  Per tenant when
multi-tenancy is on and a tenant is active, else server-wide.  Turning on
enforcement while approved hosts are not yet presenting a certificate would
cut them off, so it is refused with their count unless ``force`` is set --
the rollout is off -> optional -> enforced, and the Hosts list (or this
endpoint) shows who is not ready.
"""

from datetime import datetime, timezone
from typing import List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from backend.api.role_required import role_required
from backend.auth.auth_bearer import JWTBearer, get_current_user
from backend.config import config, settings_service
from backend.config.dev_mode import dev_mode_enabled
from backend.i18n import _
from backend.persistence import models
from backend.persistence.partitions import request_sessionmaker
from backend.persistence.tenant_context import get_active_tenant
from backend.security import agent_mtls, agent_mtls_defaults, proxy_auth
from backend.security.roles import SecurityRoles
from backend.services.audit_service import ActionType, AuditService, EntityType
from backend.utils.verbosity_logger import get_logger

logger = get_logger("backend.api.agent_mtls_settings")

router = APIRouter()

# How many hosts not yet presenting are named in the response.
LISTED = 50
# The most hosts one "Request certificates" asks at once.
REQUEST_MAX = 1000
# The agent command (sysmanage-agent registration/host_certificate.py).
REQUEST_COMMAND = "request_host_certificate"


class HostRef(BaseModel):
    id: str
    fqdn: str
    status: str


class FleetStatus(BaseModel):
    approved: int
    presenting: int
    not_presenting: int
    expiring: int
    expired: int
    not_ready: List[HostRef]


class MtlsSettings(BaseModel):
    mode: str
    modes: List[str]
    fleet: FleetStatus
    # 28.4: new installations enforce; an existing one keeps its mode and is
    # shown the recommendation.  installation_default: applied / existing /
    # None (not decided yet).  certificates_received: nginx has passed at
    # least one valid agent certificate on, so enforcement is in effect.
    recommended_mode: str = agent_mtls_defaults.RECOMMENDED_MODE
    installation_default: Optional[str] = None
    certificates_received: bool = False
    # 2026-12-22: did THIS request come through nginx carrying the proxy
    # secret?  ok / not_sent (nginx's site predates it: certificates are
    # ignored) / not_configured (no secret file); None in dev mode.
    nginx_proxy_status: Optional[str] = None


class MtlsUpdate(BaseModel):
    mode: str
    force: bool = False


class CertificateRequestOrder(BaseModel):
    # Empty: every approved host not presenting a valid certificate.
    host_ids: List[UUID] = Field(default_factory=list, max_length=REQUEST_MAX)


class CertificateRequestResult(BaseModel):
    requested: int
    agent_too_old: List[HostRef]
    failed: int


def _tenant() -> Optional[str]:
    return get_active_tenant() if config.is_multitenancy_enabled() else None


def _mode() -> str:
    tenant_id = _tenant()
    if tenant_id:
        value = agent_mtls._normalize(  # pylint: disable=protected-access
            settings_service.get_tenant_setting(tenant_id, agent_mtls.MODE_SETTING)
        )
        if value:
            return value
    return (
        agent_mtls._normalize(  # pylint: disable=protected-access
            settings_service.get_setting(agent_mtls.MODE_SETTING)
        )
        or agent_mtls.DEFAULT_MODE
    )


_NOT_READY = (
    agent_mtls.STATUS_NONE,
    agent_mtls.STATUS_NOT_PRESENTED,
    agent_mtls.STATUS_EXPIRED,
)


def _fleet() -> FleetStatus:
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with request_sessionmaker(_tenant())() as session:
        hosts = (
            session.query(models.Host)
            .filter(
                models.Host.approval_status == "approved",
                models.Host.active.is_(True),
            )
            .all()
        )
        statuses = [(h, agent_mtls.certificate_status(h, now)) for h in hosts]
    counts = {}
    for _host, status in statuses:
        counts[status] = counts.get(status, 0) + 1
    not_ready = [
        HostRef(id=str(h.id), fqdn=h.fqdn, status=status)
        for h, status in statuses
        if status in _NOT_READY
    ]
    return FleetStatus(
        approved=len(statuses),
        presenting=counts.get(agent_mtls.STATUS_PRESENTING, 0)
        + counts.get(agent_mtls.STATUS_EXPIRING, 0),
        not_presenting=len(not_ready),
        expiring=counts.get(agent_mtls.STATUS_EXPIRING, 0),
        expired=counts.get(agent_mtls.STATUS_EXPIRED, 0),
        not_ready=not_ready[:LISTED],
    )


def _nginx_proxy_status(request: Optional[Request]) -> Optional[str]:
    if request is None or dev_mode_enabled():
        return None
    # Set by ProxyAuthMiddleware on every request it saw.
    verdict = request.scope.get("sysmanage.proxy_auth")
    return proxy_auth.status(verdict) if verdict else None


def _current() -> MtlsSettings:
    return MtlsSettings(
        mode=_mode(),
        modes=list(agent_mtls.MODES),
        fleet=_fleet(),
        installation_default=agent_mtls_defaults.installation_default(),
        certificates_received=agent_mtls_defaults.certificate_seen(),
    )


def _with_proxy_status(current, request: Optional[Request]):
    """``current`` with the request's nginx proxy secret status filled in."""
    if isinstance(current, MtlsSettings):
        current.nginx_proxy_status = _nginx_proxy_status(request)
    return current


@router.get("/agent-certificates", dependencies=[Depends(JWTBearer())])
def get_agent_certificates(
    request: Request = None,
    _user: str = Depends(get_current_user),
) -> MtlsSettings:
    """The rollout mode and the fleet's certificate status."""
    return _with_proxy_status(_current(), request)


@router.put(
    "/agent-certificates",
    dependencies=[
        Depends(JWTBearer()),
        role_required(SecurityRoles.MANAGE_SERVER_SETTINGS),
    ],
)
def update_agent_certificates(
    payload: MtlsUpdate,
    request: Request = None,
    user: str = Depends(get_current_user),
) -> MtlsSettings:
    """Change the rollout mode."""
    mode = agent_mtls._normalize(payload.mode)  # pylint: disable=protected-access
    if mode is None:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "mode_invalid",
                "message": _("The mode must be off, optional or enforced"),
            },
        )
    if mode == agent_mtls.MODE_ENFORCED and not payload.force:
        fleet = _fleet()
        if fleet.not_presenting:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "hosts_not_presenting",
                    "count": fleet.not_presenting,
                    "message": _(
                        "%d approved host(s) have not presented a valid client "
                        "certificate in the last 24 hours; enforcing now would "
                        "refuse them. Update their agents, or confirm to enforce "
                        "anyway."
                    )
                    % fleet.not_presenting,
                },
            )
    tenant_id = _tenant()
    if tenant_id:
        settings_service.set_tenant_setting(tenant_id, agent_mtls.MODE_SETTING, mode)
    else:
        settings_service.set_setting(agent_mtls.MODE_SETTING, mode)
    logger.info("Agent certificate mode set to %s by %s", mode, user)
    return _with_proxy_status(_current(), request)


def _hosts_to_ask(session, host_ids: List[UUID]):
    query = session.query(models.Host).filter(
        models.Host.approval_status == "approved",
        models.Host.active.is_(True),
    )
    if host_ids:
        return query.filter(models.Host.id.in_(host_ids)).limit(REQUEST_MAX).all()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    return [
        host
        for host in query.all()
        if agent_mtls.certificate_status(host, now) in _NOT_READY
    ][:REQUEST_MAX]


def _ask(session, host) -> str:
    """Queue the command for one host: "requested", "too_old" or "failed"."""
    # pylint: disable=import-outside-toplevel
    from backend.services.agent_capability_service import (  # noqa: PLC0415
        UnsupportedCapabilityError,
    )
    from backend.services.config_mgmt_dispatch import queue_command  # noqa: PLC0415

    try:
        queue_command(session, host.id, REQUEST_COMMAND, {})
    except UnsupportedCapabilityError:
        return "too_old"
    except Exception:  # pylint: disable=broad-exception-caught
        logger.exception("Could not queue a certificate request for host %s", host.id)
        return "failed"
    return "requested"


@router.post(
    "/agent-certificates/request",
    dependencies=[
        Depends(JWTBearer()),
        role_required(SecurityRoles.MANAGE_SERVER_SETTINGS),
    ],
)
def request_agent_certificates(
    payload: CertificateRequestOrder,
    user: str = Depends(get_current_user),
) -> CertificateRequestResult:
    """Ask agents to request their client certificate now (28.4)."""
    requested, failed, too_old = 0, 0, []
    with request_sessionmaker(_tenant())() as session:
        for host in _hosts_to_ask(session, payload.host_ids):
            outcome = _ask(session, host)
            if outcome == "requested":
                requested += 1
            elif outcome == "too_old":
                too_old.append(HostRef(id=str(host.id), fqdn=host.fqdn, status=""))
            else:
                failed += 1
        AuditService.log(
            db=session,
            user_id=None,
            username=user,
            action_type=ActionType.EXECUTE,
            entity_type=EntityType.HOST,
            entity_name="agent-certificates",
            description="Agents asked to request their client certificate",
            details={
                "requested": requested,
                "agent_too_old": len(too_old),
                "failed": failed,
            },
            commit=False,
        )
        session.commit()
    logger.info(
        "Certificate requests sent to %d host(s) by %s (%d too old, %d failed)",
        requested,
        user,
        len(too_old),
        failed,
    )
    return CertificateRequestResult(
        requested=requested, agent_too_old=too_old[:LISTED], failed=failed
    )
