# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
This module houses Graylog-related API routes for hosts in SysManage.
"""

import logging
import uuid
from typing import Dict

from fastapi import APIRouter, Body, Depends, HTTPException

from backend.api.host_utils import validate_host_approval_status
from backend.api.role_required import role_required
from backend.auth.auth_bearer import JWTBearer, get_current_user
from backend.i18n import _
from backend.persistence import models
from backend.persistence.partitions import request_sessionmaker
from backend.security.roles import SecurityRoles
from backend.services import os_family
from backend.services.observability_shim import try_engine_graylog_attach
from backend.services.observability_support import (
    BSD_GRAYLOG_MECHANISMS,
    REASON_ENGINE_NOT_LOADED,
    WINDOWS_GRAYLOG_MECHANISM,
    engine_loaded,
    graylog_refusal,
)
from backend.utils.verbosity_logger import sanitize_log

router = APIRouter()
logger = logging.getLogger(__name__)


@router.get("/host/{host_id}/graylog_attachment")
def get_host_graylog_attachment(
    host_id: str, current_user: str = Depends(get_current_user)
):
    """
    Get Graylog attachment status for a host.

    Returns the Graylog attachment information including:
    - is_attached: whether the host is forwarding logs to Graylog
    - target_hostname: hostname of the Graylog server
    - target_ip: IP address of the Graylog server
    - mechanism: how logs are being forwarded (syslog_tcp, syslog_udp, gelf_tcp, windows_sidecar)
    - port: port number
    - detected_at: when this was first detected
    - updated_at: when this was last updated
    """
    try:
        from backend.persistence.models import GraylogAttachment

        logger.info("Fetching Graylog attachment for host %s", sanitize_log(host_id))

        # The tenant's database on a multi-tenant server (28.16): the main
        # one has no rows for a tenant's hosts, so this read 404s there.
        session_local = request_sessionmaker()

        with session_local() as session:
            # Convert string UUID to UUID object if needed
            host_uuid = uuid.UUID(host_id)

            # Get the Graylog attachment for this host
            graylog_attachment = (
                session.query(GraylogAttachment)
                .filter(GraylogAttachment.host_id == host_uuid)
                .first()
            )

            if graylog_attachment:
                logger.info(
                    "Found Graylog attachment for host %s", sanitize_log(host_id)
                )
                return graylog_attachment.to_dict()

            # Return default "not attached" status if no record exists
            logger.info(
                "No Graylog attachment found for host %s, returning default",
                sanitize_log(host_id),
            )
            return {
                "is_attached": False,
                "target_hostname": None,
                "target_ip": None,
                "mechanism": None,
                "port": None,
                "detected_at": None,
                "updated_at": None,
            }

    except ValueError as e:
        logger.exception("Invalid host ID format for %s: %s", sanitize_log(host_id), e)
        raise HTTPException(status_code=400, detail=_("Invalid host ID format")) from e
    except Exception as e:
        # The cause stays in the server log; the browser gets a fixed message.
        logger.exception(
            "Error fetching Graylog attachment for host %s", sanitize_log(host_id)
        )
        raise HTTPException(
            status_code=500,
            detail=_("Failed to fetch Graylog attachment status"),
        ) from e


@router.get("/host/{host_id}/graylog_eligibility", dependencies=[Depends(JWTBearer())])
def get_host_graylog_eligibility(
    host_id: str,
    current_user: str = Depends(get_current_user),
):
    """Can this host be attached to Graylog, and if not, why (28.16 G8).

    The same answer the attach endpoint gives, asked ahead so the UI can
    disable Attach with the reason instead of failing after a click::

        {"eligible": bool, "reason": code | None, "detail": str | None,
         "mechanisms": [...] | None, "engine_loaded": bool}

    ``reason``: ``unsupported_platform`` or ``engine_not_loaded``.
    ``mechanisms`` narrows the choice where the platform does (the BSDs:
    syslog only; Windows: the Sidecar only); None means every mechanism.
    """
    del current_user  # authenticated by the dependency; no role is needed to read
    try:
        host_uuid = uuid.UUID(host_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=_("Invalid host ID format")) from e

    with request_sessionmaker()() as session:
        host = session.query(models.Host).filter(models.Host.id == host_uuid).first()
        if not host:
            raise HTTPException(status_code=404, detail=_("Host not found"))
        refusal = graylog_refusal(host)
        mechanisms = _graylog_mechanisms(host)

    loaded = engine_loaded()
    if refusal is not None:
        return {
            "eligible": False,
            "reason": refusal.reason,
            "detail": refusal.detail,
            "mechanisms": [],
            "engine_loaded": loaded,
        }
    if not loaded:
        return {
            "eligible": False,
            "reason": REASON_ENGINE_NOT_LOADED,
            "detail": _(
                "Graylog attach requires the Pro+ observability_engine "
                "to be loaded on the server."
            ),
            "mechanisms": mechanisms,
            "engine_loaded": False,
        }
    return {
        "eligible": True,
        "reason": None,
        "detail": None,
        "mechanisms": mechanisms,
        "engine_loaded": True,
    }


def _graylog_mechanisms(host):
    """The mechanisms this host's platform allows, or None for all of them."""
    identity = os_family.os_family(host)
    if identity.is_bsd:
        return list(BSD_GRAYLOG_MECHANISMS)
    if identity.family == os_family.WINDOWS:
        return [WINDOWS_GRAYLOG_MECHANISM]
    return None


@router.post(
    "/host/{host_id}/attach_to_graylog",
    dependencies=[
        Depends(JWTBearer()),
        role_required(SecurityRoles.CONNECT_HOST_TO_GRAYLOG),
    ],
)
def attach_host_to_graylog(
    host_id: str,
    request: Dict = Body(...),
    current_user: str = Depends(get_current_user),
):
    """
    Queue a command to attach a host to Graylog using the specified mechanism.

    Args:
        host_id: ID of the host to attach
        request: Graylog attachment configuration (mechanism, graylog_server, port)
        current_user: Current authenticated user

    Returns:
        Success message with command ID
    """
    # The tenant's database on a multi-tenant server (28.16), like the
    # eligibility endpoint: the main one has no rows for a tenant's hosts.
    session_local = request_sessionmaker()

    with session_local() as session:
        # Get host
        host = session.query(models.Host).filter(models.Host.id == host_id).first()
        if not host:
            raise HTTPException(status_code=404, detail=_("Host not found"))

        # Validate host approval status
        validate_host_approval_status(host)

        mechanism = request.get("mechanism")
        graylog_server = request.get("graylog_server")
        port = request.get("port")

        # Engine path only (Phase 10.2 step 7 close-out, 2026-05-14).
        # Routes Linux + *BSD + Windows-sidecar through the engine's
        # plan-builders (Linux autodetect rsyslog/syslog-ng, BSD
        # execute-time sed merge, Windows no-token PowerShell
        # install).  The legacy ``attach_to_graylog`` WS-command
        # branch was removed alongside the agent's
        # ``graylog_attachment.py`` module.
        if not (mechanism and graylog_server and port is not None):
            raise HTTPException(
                status_code=400,
                detail=_(
                    "Graylog attach requires mechanism, graylog_server, "
                    "and port in the request body."
                ),
            )

        # A platform (or mechanism) with no plan gets its reason as a 409,
        # not the "engine not loaded" 503 below (ROADMAP 28.16 G8).
        refusal = graylog_refusal(host, mechanism)
        if refusal is not None:
            raise refusal

        try:
            engine_message_id = try_engine_graylog_attach(
                host=host,
                mechanism=mechanism,
                graylog_server=graylog_server,
                port=int(port),
            )
        except Exception as exc:  # pylint: disable=broad-exception-caught
            logger.warning(
                "Engine Graylog attach raised unexpectedly for host %s: %s",
                sanitize_log(host_id),
                exc,
            )
            engine_message_id = None

        if engine_message_id is None:
            raise HTTPException(
                status_code=503,
                detail=_(
                    "Graylog attach requires the Pro+ observability_engine "
                    "to be loaded on the server."
                ),
            )

        logger.info(
            "Graylog attach for host %s routed through engine; queued message_id=%s",
            sanitize_log(host_id),
            engine_message_id,
        )

        return {
            "success": True,
            "message": _("Graylog attachment command queued successfully"),
        }
