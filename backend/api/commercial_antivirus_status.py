# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
This module houses the API routes for commercial antivirus status management in SysManage.

A host can run several commercial products (2026-12-02): ``.../commercial-
antivirus-products`` lists them all in the agent's order, and the older
``.../commercial-antivirus-status`` still answers with the first.

SIGNATURE AGE (2026-12-20)
--------------------------
Microsoft Defender's signature (security intelligence) updates are no
longer listed as pending Windows updates: Windows installs them itself,
several a day.  Each product's answer carries instead how old its
signatures are (``signature_age_days``, from ``signature_last_updated``)
and ``signature_stale`` when that is more than ``SIGNATURE_MAX_AGE_DAYS``
(3) days -- the same rule, and the same constant, as the Malware page's
"ClamAV signatures were stale when the host was scanned" blind spot
(``malware_signature_db.MAX_AGE_DAYS``).  Always on: no setting.
"""

import logging
import uuid
from datetime import datetime, timezone
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, validator
from sqlalchemy.orm import Session

from backend.auth.auth_bearer import JWTBearer
from backend.i18n import _
from backend.persistence import models
from backend.persistence.partitions import get_tenant_db
from backend.services.malware_signature_db import MAX_AGE_DAYS
from backend.utils.verbosity_logger import sanitize_log

logger = logging.getLogger(__name__)

router = APIRouter()

# Signatures older than this many days are flagged as stale on the host's
# antivirus details (shared with the Malware page's ClamAV blind spot).
SIGNATURE_MAX_AGE_DAYS = MAX_AGE_DAYS
_SECONDS_PER_DAY = 86400


class CommercialAntivirusStatusResponse(BaseModel):
    """Response model for commercial antivirus status."""

    id: str
    host_id: str
    product_name: Optional[str] = None
    product_version: Optional[str] = None
    service_enabled: Optional[bool] = None
    antispyware_enabled: Optional[bool] = None
    antivirus_enabled: Optional[bool] = None
    realtime_protection_enabled: Optional[bool] = None
    full_scan_age: Optional[int] = None
    quick_scan_age: Optional[int] = None
    full_scan_end_time: Optional[datetime] = None
    quick_scan_end_time: Optional[datetime] = None
    signature_last_updated: Optional[datetime] = None
    signature_version: Optional[str] = None
    engine_version: Optional[str] = None
    signature_age_days: Optional[float] = None
    signature_stale: bool = False
    signature_max_age_days: int = SIGNATURE_MAX_AGE_DAYS
    tamper_protection_enabled: Optional[bool] = None
    vendor: Optional[str] = None
    position: int = 0
    on_demand_scan: Optional[bool] = None
    mode: Optional[str] = None
    created_at: datetime
    last_updated: datetime

    @validator("id", "host_id", pre=True)
    def convert_uuid_to_string(cls, value):  # pylint: disable=no-self-argument
        """Convert UUID objects to strings."""
        if isinstance(value, uuid.UUID):
            return str(value)
        return value

    class Config:
        from_attributes = True


def _age_seconds(
    updated: Optional[datetime], now: Optional[datetime] = None
) -> Optional[float]:
    if updated is None:
        return None
    if updated.tzinfo is not None:
        updated = updated.astimezone(timezone.utc).replace(tzinfo=None)
    current = now or datetime.now(timezone.utc).replace(tzinfo=None)
    return max((current - updated).total_seconds(), 0.0)


def signature_age_days(
    updated: Optional[datetime], now: Optional[datetime] = None
) -> Optional[float]:
    """Days since the signatures were updated (naive UTC, as stored), to
    one decimal; None when unknown.  A time ahead of the clock is 0."""
    seconds = _age_seconds(updated, now)
    return None if seconds is None else round(seconds / _SECONDS_PER_DAY, 1)


def signature_stale(
    updated: Optional[datetime], now: Optional[datetime] = None
) -> bool:
    """Are the signatures more than SIGNATURE_MAX_AGE_DAYS old?  False when
    unknown (an older agent, or a product that does not say)."""
    seconds = _age_seconds(updated, now)
    return seconds is not None and seconds > SIGNATURE_MAX_AGE_DAYS * _SECONDS_PER_DAY


def with_signature_age(
    row, now: Optional[datetime] = None
) -> CommercialAntivirusStatusResponse:
    """One product's answer, with its signature age and staleness."""
    out = CommercialAntivirusStatusResponse.model_validate(row)
    out.signature_age_days = signature_age_days(out.signature_last_updated, now)
    out.signature_stale = signature_stale(out.signature_last_updated, now)
    return out


def _host_uuid(db: Session, host_id: str) -> uuid.UUID:
    """The host's id, or the 400 / 404 its caller answers with."""
    try:
        host_uuid = uuid.UUID(host_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=_("Invalid host ID format")) from e
    if not db.query(models.Host).filter(models.Host.id == host_uuid).first():
        raise HTTPException(status_code=404, detail=_("Host not found"))
    return host_uuid


@router.get(
    "/hosts/{host_id}/commercial-antivirus-products",
    response_model=List[CommercialAntivirusStatusResponse],
)
def get_commercial_antivirus_products(
    host_id: str,
    db: Session = Depends(get_tenant_db),
    dependencies=Depends(JWTBearer()),
):
    """Every commercial antivirus product the host reported, first the one
    protecting it."""
    host_uuid = _host_uuid(db, host_id)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    return [
        with_signature_age(row, now)
        for row in db.query(models.CommercialAntivirusStatus)
        .filter(models.CommercialAntivirusStatus.host_id == host_uuid)
        .order_by(models.CommercialAntivirusStatus.position)
        .all()
    ]


@router.get(
    "/hosts/{host_id}/commercial-antivirus-status",
    response_model=Optional[CommercialAntivirusStatusResponse],
)
def get_commercial_antivirus_status(
    host_id: str,
    db: Session = Depends(get_tenant_db),
    dependencies=Depends(JWTBearer()),
):
    """Get commercial antivirus status for a specific host."""
    try:
        # Convert host_id to UUID
        try:
            host_uuid = uuid.UUID(host_id)
        except ValueError as e:
            raise HTTPException(
                status_code=400,
                detail=_("Invalid host ID format"),
            ) from e

        # Check if host exists
        host = db.query(models.Host).filter(models.Host.id == host_uuid).first()
        if not host:
            raise HTTPException(
                status_code=404,
                detail=_("Host not found"),
            )

        # Get commercial antivirus status
        status = (
            db.query(models.CommercialAntivirusStatus)
            .filter(models.CommercialAntivirusStatus.host_id == host_uuid)
            .order_by(models.CommercialAntivirusStatus.position)
            .first()
        )

        if not status:
            return None

        return with_signature_age(status)

    except HTTPException:
        raise
    except Exception as e:
        logger.exception(
            "Error getting commercial antivirus status for host %s: %s",
            sanitize_log(host_id),
            e,
        )
        raise HTTPException(
            status_code=500,
            detail=_("Failed to retrieve commercial antivirus status"),
        ) from e
