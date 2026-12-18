# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Certificate management API endpoints.

This module provides endpoints for certificate retrieval and management
for mutual TLS authentication.
"""

import logging
import uuid

from cryptography import x509
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from sqlalchemy.orm import sessionmaker

from backend.api.role_required import role_required
from backend.auth.auth_bearer import JWTBearer, get_current_user
from backend.i18n import _
from backend.persistence import db, models
from backend.persistence.partitions import request_sessionmaker
from backend.security.certificate_manager import certificate_manager
from backend.security.roles import SecurityRoles
from backend.services.audit_service import ActionType, AuditService, EntityType, Result

logger = logging.getLogger(__name__)

# Split into separate routers for different authentication requirements
public_router = APIRouter()  # Unauthenticated endpoints (no /api prefix)
auth_router = APIRouter()  # Authenticated endpoints (with /api prefix)

# Backward compatibility - this allows existing imports to still work
router = public_router  # Default to public router for backward compatibility


# nosemgrep: sysmanage-route-without-auth -- public fingerprint for agent pinning
@public_router.get("/certificates/server-fingerprint")
def get_server_fingerprint():
    """
    Get server certificate fingerprint for client pinning.
    This endpoint is unauthenticated to allow initial agent setup.
    """
    try:
        fingerprint = certificate_manager.get_server_certificate_fingerprint()
        return {"fingerprint": fingerprint}
    except Exception as e:
        logger.exception("Failed to get server fingerprint")
        raise HTTPException(
            status_code=500, detail=_("Failed to get server fingerprint")
        ) from e


# nosemgrep: sysmanage-route-without-auth -- public CA certificate for agent pinning
@public_router.get("/certificates/ca-certificate")
def get_ca_certificate():
    """
    Get CA certificate for client validation.
    This endpoint is unauthenticated to allow initial agent setup.
    """
    try:
        ca_cert_pem = certificate_manager.get_ca_certificate()
        return Response(
            content=ca_cert_pem,
            media_type="application/x-pem-file",
            headers={"Content-Disposition": "attachment; filename=ca.crt"},
        )
    except Exception as e:
        logger.exception("Failed to get CA certificate")
        raise HTTPException(
            status_code=500, detail=_("Failed to get CA certificate")
        ) from e


@auth_router.get("/certificates/client/{host_id}", dependencies=[Depends(JWTBearer())])
def get_client_certificate(host_id: str):  # pylint: disable=duplicate-code
    """
    Get client certificate and private key for an approved host.
    This endpoint requires authentication and should only be called
    after host approval.
    """
    # Validate UUID format (also accept integers for test compatibility)
    try:
        uuid.UUID(host_id)
    except ValueError:
        # Check if it's a valid integer (for test compatibility)
        try:
            int(host_id)
        except ValueError as exc:
            raise HTTPException(
                status_code=422, detail=_("Invalid host ID format")
            ) from exc

    # Host certificate data is tenant-scoped -- route to the active tenant's DB.
    session_local = request_sessionmaker()  # pylint: disable=duplicate-code

    with session_local() as session:
        # Find the host
        host = session.query(models.Host).filter(models.Host.id == host_id).first()

        if not host:
            raise HTTPException(status_code=404, detail=_("Host not found"))

        if host.approval_status != "approved":
            raise HTTPException(status_code=403, detail=_("Host is not approved"))

        # Generate new private key (certificates are regenerated for security)
        cert_pem, key_pem = certificate_manager.generate_client_certificate(
            host.fqdn, host.id
        )

        # Update stored certificate
        host.client_certificate = cert_pem.decode("utf-8")

        # Extract and store new serial number
        cert = x509.load_pem_x509_certificate(cert_pem)
        host.certificate_serial = str(cert.serial_number)

        session.commit()

        return {
            "certificate": cert_pem.decode("utf-8"),
            "private_key": key_pem.decode("utf-8"),
            "ca_certificate": certificate_manager.get_ca_certificate().decode("utf-8"),
            "server_fingerprint": certificate_manager.get_server_certificate_fingerprint(),
        }


@auth_router.post(
    "/certificates/revoke/{host_id}",
    dependencies=[
        Depends(JWTBearer()),
        role_required(SecurityRoles.APPROVE_HOST_REGISTRATION),
    ],
)
def revoke_client_certificate(
    host_id: str, current_user: str = Depends(get_current_user)
):  # pylint: disable=duplicate-code
    """
    Revoke client certificate for a host.
    This effectively blocks the host from connecting until re-approved.
    """
    # Validate UUID format (also accept integers for test compatibility)
    try:
        uuid.UUID(host_id)
    except ValueError:
        # Check if it's a valid integer (for test compatibility)
        try:
            int(host_id)
        except ValueError as exc:
            raise HTTPException(
                status_code=422, detail=_("Invalid host ID format")
            ) from exc

    # Authz + audit are server-global (bootstrap engine); the host certificate
    # data is tenant-scoped (active tenant's database).
    main_local = sessionmaker(  # pylint: disable=duplicate-code
        autocommit=False, autoflush=False, bind=db.get_engine()
    )

    # Get user for audit logging (server-global).
    with main_local() as auth_session:
        user = (
            auth_session.query(models.User)
            .filter(models.User.userid == current_user)
            .first()
        )
        if not user:
            raise HTTPException(status_code=401, detail=_("User not found"))
        user_id = user.id

    # Clear the certificate data on the tenant's host row.
    session_local = request_sessionmaker()
    with session_local() as session:
        host = session.query(models.Host).filter(models.Host.id == host_id).first()

        if not host:
            raise HTTPException(status_code=404, detail=_("Host not found"))

        host.client_certificate = None
        host.certificate_serial = None
        host.certificate_issued_at = None
        host.approval_status = "revoked"
        host_fqdn = host.fqdn

        session.commit()

    # Audit log the certificate revocation on the MAIN engine (server-global).
    with main_local() as audit_session:
        AuditService.log(
            db=audit_session,
            user_id=user_id,
            username=current_user,
            action_type=ActionType.DELETE,
            entity_type=EntityType.CERTIFICATE,
            entity_id=host_id,
            entity_name=host_fqdn,
            description=f"Revoked certificate for host {host_fqdn}",
            result=Result.SUCCESS,
        )

    return {"result": "Certificate revoked successfully"}
