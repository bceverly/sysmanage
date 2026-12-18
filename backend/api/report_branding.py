# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Report branding API (Phase 8.7).

Singleton-row management for the org logo + header text that the Pro+
``reporting_engine`` injects into every generated PDF/HTML.

  GET  /api/report-branding              read singleton (no logo bytes)
  PUT  /api/report-branding              update name / header (and optionally clear logo)
  POST /api/report-branding/logo         upload logo (multipart)
  GET  /api/report-branding/logo         stream logo bytes (used by frontend preview + Pro+ renderer)
  DELETE /api/report-branding/logo       remove logo
"""

import logging
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.api.role_required import role_required
from backend.auth.auth_bearer import JWTBearer, require_authenticated_user
from backend.security.roles import SecurityRoles
from backend.i18n import _
from backend.persistence import models
from backend.persistence.models.report_branding import SINGLETON_BRANDING_ID
from backend.persistence.partitions import get_tenant_db
from backend.services import logo_upload_check as logo_check
from backend.services.audit_service import ActionType, AuditService, EntityType, Result

logger = logging.getLogger(__name__)


router = APIRouter(
    prefix="/report-branding",
    tags=["report-branding"],
    dependencies=[Depends(JWTBearer())],
)


# Hard cap so a malicious user can't fill the row with a 50 MB logo
# and DoS the renderer.  1 MB is plenty for a PDF header.
_MAX_LOGO_BYTES = 1 * 1024 * 1024
# Served back with these headers (28.5): never sniffed into another type, and
# a browser that opens the logo itself runs nothing in it (CSP sandbox).
_LOGO_HEADERS = {
    "Cache-Control": "no-cache",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
}


class BrandingUpdateRequest(BaseModel):
    company_name: Optional[str] = Field(None, max_length=255)
    header_text: Optional[str] = Field(None, max_length=500)


class BrandingResponse(BaseModel):
    company_name: Optional[str] = None
    header_text: Optional[str] = None
    has_logo: bool
    logo_mime_type: Optional[str] = None
    updated_at: Optional[str] = None


def _get_or_create_branding(db: Session) -> models.ReportBranding:
    """Return the singleton row, creating it on first read.

    The singleton id is fixed (``SINGLETON_BRANDING_ID``) so we never
    end up with two rows even under concurrent first-access.  The
    DB-side primary-key constraint enforces it."""
    row = (
        db.query(models.ReportBranding)
        .filter(models.ReportBranding.id == SINGLETON_BRANDING_ID)
        .first()
    )
    if row is None:
        row = models.ReportBranding(id=SINGLETON_BRANDING_ID)
        db.add(row)
        db.flush()
    return row


@router.get("", response_model=BrandingResponse)
def get_branding(db: Session = Depends(get_tenant_db)):
    """Return current branding (without logo bytes)."""
    row = _get_or_create_branding(db)
    return BrandingResponse(**row.to_dict())


_MANAGE = [role_required(SecurityRoles.MANAGE_REPORT_TEMPLATES)]  # 28.5


@router.put("", response_model=BrandingResponse, dependencies=_MANAGE)
def update_branding(
    request: BrandingUpdateRequest,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
):
    """Update company name / header text.  Logo is managed via the
    separate ``/logo`` endpoints because multipart bodies don't mix
    well with JSON request bodies."""
    # Authorization (user identity) is resolved on the MAIN engine by
    # require_authenticated_user; the branding data routes to the tenant
    # engine via ``db``.
    row = _get_or_create_branding(db)
    if request.company_name is not None:
        row.company_name = request.company_name.strip() or None
    if request.header_text is not None:
        row.header_text = request.header_text.strip() or None
    row.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
    row.updated_by = current_user.id
    db.commit()
    db.refresh(row)

    AuditService.log(
        db=db,
        action_type=ActionType.UPDATE,
        entity_type=EntityType.CONFIGURATION,
        entity_id=str(row.id),
        entity_name="report_branding",
        description=_("Updated report branding"),
        user_id=current_user.id,
        username=current_user.userid,
        result=Result.SUCCESS,
    )
    return BrandingResponse(**row.to_dict())


@router.post("/logo", response_model=BrandingResponse, dependencies=_MANAGE)
def upload_logo(
    file: UploadFile = File(...),
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
):
    """Upload (or replace) the org logo."""

    if not file:
        raise HTTPException(status_code=400, detail=_("No file provided"))

    # 28.5: exactly one of four types (a prefix match let a type carrying a
    # quote into the report HTML), and bytes that really are that type.
    mime = logo_check.normalized_type(file.content_type)
    if mime is None:
        raise HTTPException(
            status_code=400,
            detail=_("Unsupported logo format (allowed: PNG, JPEG, SVG, WEBP)"),
        )

    # a plain handler reads the spooled upload directly; one byte past the cap
    # is enough to refuse it
    contents = file.file.read(_MAX_LOGO_BYTES + 1)
    if not contents:
        raise HTTPException(status_code=400, detail=_("Empty file"))
    if len(contents) > _MAX_LOGO_BYTES:
        raise HTTPException(
            status_code=413,
            detail=_("Logo too large; max 1 MB"),
        )
    if logo_check.logo_problem(mime, contents):
        raise HTTPException(
            status_code=400,
            # also an SVG with scripts, event handlers or external links
            detail=_("Unsupported logo format (allowed: PNG, JPEG, SVG, WEBP)"),
        )

    row = _get_or_create_branding(db)
    row.logo_data = contents
    row.logo_mime_type = mime
    row.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
    row.updated_by = current_user.id
    db.commit()
    db.refresh(row)

    AuditService.log(
        db=db,
        action_type=ActionType.UPDATE,
        entity_type=EntityType.CONFIGURATION,
        entity_id=str(row.id),
        entity_name="report_branding_logo",
        description=_("Uploaded report branding logo (%(size)d bytes, %(mime)s)")
        % {"size": len(contents), "mime": mime},
        user_id=current_user.id,
        username=current_user.userid,
        result=Result.SUCCESS,
    )
    return BrandingResponse(**row.to_dict())


@router.get("/logo")
def get_logo(db: Session = Depends(get_tenant_db)):
    """Stream the logo bytes.  Used by the frontend preview AND by the
    Pro+ reporting engine to embed the logo in PDFs/HTML."""
    row = (
        db.query(models.ReportBranding)
        .filter(models.ReportBranding.id == SINGLETON_BRANDING_ID)
        .first()
    )
    if not row or not row.logo_data:
        raise HTTPException(status_code=404, detail=_("No logo configured"))
    # A type stored before 28.5 could be anything the client declared.
    media_type = logo_check.normalized_type(row.logo_mime_type)
    return Response(
        content=bytes(row.logo_data),
        media_type=media_type or "application/octet-stream",
        headers=dict(_LOGO_HEADERS),
    )


@router.delete("/logo", response_model=BrandingResponse, dependencies=_MANAGE)
def delete_logo(
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
):
    """Remove the configured logo."""
    row = _get_or_create_branding(db)
    row.logo_data = None
    row.logo_mime_type = None
    row.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
    row.updated_by = current_user.id
    db.commit()
    db.refresh(row)

    AuditService.log(
        db=db,
        action_type=ActionType.UPDATE,
        entity_type=EntityType.CONFIGURATION,
        entity_id=str(row.id),
        entity_name="report_branding_logo",
        description=_("Removed report branding logo"),
        user_id=current_user.id,
        username=current_user.userid,
        result=Result.SUCCESS,
    )
    return BrandingResponse(**row.to_dict())
