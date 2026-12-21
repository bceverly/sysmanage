# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Release upgrades per host, for every OS the agent can upgrade (28.16 G24).

``GET /os-upgrades/hosts`` -- every active host with the release-upgrade
method its agent reports, whether it can run it (and the reason when not),
its version, the targets it knows, and its newest job with the agent's
result.  ``POST /os-upgrades/hosts/{host_id}/release-upgrade`` starts one
(services/release_upgrade_service).
``POST /os-upgrades/hosts/{host_id}/install-tool`` installs the package a
host's missing release-upgrade tool comes in (NetBSD's pkgsrc sysupgrade)
through the ordinary package install, then asks the agent for a fresh
capability report, so the next look at the table offers the upgrade.
"""

import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend.api.child_host_utils import load_user_on_main
from backend.api.error_constants import error_internal_server
from backend.api.packages_models import PackageInstallRequest
from backend.api.packages_operations import install_packages_operation
from backend.auth.auth_bearer import JWTBearer, get_current_user
from backend.i18n import _
from backend.persistence import models
from backend.persistence.partitions import request_sessionmaker
from backend.security.roles import SecurityRoles
from backend.services import agent_capability_service
from backend.services import release_upgrade_service as service
from backend.services.audit_service import ActionType, AuditService, EntityType, Result

logger = logging.getLogger(__name__)
router = APIRouter()


class ReleaseUpgradeStart(BaseModel):
    """The target release; omitted when the method finds its own."""

    to_version: Optional[str] = None


def _refusal(error: service.ReleaseUpgradeError) -> str:
    """The server's sentence for a refusal code (the UI also translates the
    code itself from the eligibility row)."""
    known = {
        service.REASON_NEEDS_TARGET: _("Choose the release to upgrade to"),
        "invalid_target": _("Invalid target version"),
        service.REASON_NOT_NEWER: _("Only a newer release can be upgraded to"),
        service.REASON_NOTHING_OFFERED: _("No newer release is offered to this host"),
    }
    return known.get(
        error.code, _("This host cannot take a release upgrade (%s)") % error.code
    )


@router.get("/os-upgrades/hosts")
def release_upgrade_hosts(dependencies=Depends(JWTBearer())):
    """Every active host's release-upgrade eligibility and newest job."""
    try:
        with request_sessionmaker()() as session:
            hosts = (
                session.query(models.Host)
                .filter(models.Host.active.is_(True))
                .order_by(models.Host.fqdn)
                .all()
            )
            return {"hosts": service.host_rows(session, hosts)}
    except Exception as error:
        logger.exception("Error listing release-upgrade eligibility: %s", error)
        raise HTTPException(status_code=500, detail=error_internal_server()) from error


@router.post("/os-upgrades/hosts/{host_id}/release-upgrade")
def start_release_upgrade(
    host_id: str,
    body: ReleaseUpgradeStart,
    dependencies=Depends(JWTBearer()),
    current_user: str = Depends(get_current_user),
):
    """Queue a release upgrade for one host."""
    user = load_user_on_main(current_user)
    if not user.has_role(SecurityRoles.APPLY_HOST_OS_UPGRADE):
        raise HTTPException(
            status_code=403,
            detail=_("Permission denied: APPLY_HOST_OS_UPGRADE role required"),
        )
    with request_sessionmaker()() as session:
        host = (
            session.query(models.Host)
            .filter(models.Host.id == host_id, models.Host.active.is_(True))
            .first()
        )
        if host is None:
            raise HTTPException(status_code=404, detail=_("Host not found"))
        try:
            job = service.start(session, host, body.to_version, user_id=user.id)
        except service.ReleaseUpgradeError as error:
            raise HTTPException(status_code=409, detail=_refusal(error)) from error
        session.commit()
        AuditService.log(
            db=session,
            action_type=ActionType.UPDATE,
            entity_type=EntityType.HOST,
            description=_(
                "Requested a release upgrade of host %(fqdn)s to %(version)s"
                " (%(method)s)"
            )
            % {
                "fqdn": host.fqdn,
                "version": job.get("to_version") or _("the latest release"),
                "method": job.get("method"),
            },
            result=Result.SUCCESS,
            user_id=user.id,
            username=current_user,
            entity_id=host_id,
            entity_name=host.fqdn,
            details={"job_id": job["id"], "method": job.get("method")},
        )
        return {"result": True, "job": job}


@router.post("/os-upgrades/hosts/{host_id}/install-tool")
def install_release_upgrade_tool(
    host_id: str,
    dependencies=Depends(JWTBearer()),
    current_user: str = Depends(get_current_user),
):
    """Install the package that provides this host's missing release-upgrade
    tool.  The server names the package, from the agent's report: the
    request carries none.  The package install checks the Add Package role,
    writes its own audit entry and installation request; the capability
    refresh is queued behind it (the agent runs commands in order), so its
    report already sees the tool.  The role is checked first, before the
    host is looked up, so a refusal reveals nothing (ROADMAP 28.5)."""
    user = load_user_on_main(current_user)
    if not user.has_role(SecurityRoles.ADD_PACKAGE):
        raise HTTPException(
            status_code=403,
            detail=_("Permission denied: ADD_PACKAGE role required"),
        )
    with request_sessionmaker()() as session:
        host = (
            session.query(models.Host)
            .filter(models.Host.id == host_id, models.Host.active.is_(True))
            .first()
        )
        if host is None:
            raise HTTPException(status_code=404, detail=_("Host not found"))
        answer = service.eligibility(host, service.detected_targets(session, host.id))
        package = answer.get("install_package")
        if not package:
            raise HTTPException(
                status_code=409,
                detail=_("This host is not missing a tool SysManage can install"),
            )
        result = install_packages_operation(
            str(host.id),
            PackageInstallRequest(package_names=[package], requested_by=current_user),
            session,
            current_user,
        )
        agent_capability_service.request_refresh(session, host.id)
        session.commit()
        return dict(result.model_dump(), package=package)
