# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
A tenant's own backup key (ROADMAP 28.5, MULTITENANT_SAAS).

Tenant data, in the tenant's own database, beside its backup targets.  The
tenant gives SysManage only the PUBLIC half of a key it holds itself; new
repositories of the tenant's hosts are encrypted to it (restate
``--encrypt-to``), so the operator running the service cannot read them.
The secret half never reaches the server.

* ``backup_tenant_key`` -- one row per key the tenant has set.  The newest
  row with no ``retired_at`` is the one new repositories use; older rows say
  which key older snapshots need.  ``lost_key_ack_by`` is who confirmed the
  warning that a lost key means lost backups.  The optional escrow copy is
  the tenant's secret key SEALED (encrypted) to the operator's escrow public
  key, made by the tenant on its own machine: the server stores it but
  cannot open it; only the operator's offline escrow key can.
"""

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.persistence.db import Base
from backend.persistence.models.core import GUID


# Base is declarative_base(), a variable to mypy; the typed columns below
# (Mapped[...]) give the instance attributes their real types.
class BackupTenantKey(Base):  # type: ignore[valid-type,misc]
    """One public key the tenant gave for its backups."""

    __tablename__ = "backup_tenant_key"

    id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True, default=uuid.uuid4)
    public_key: Mapped[str] = mapped_column(Text, nullable=False)
    # 40 hex (OpenPGP) or the 16-hex id a restate post-quantum key names
    # itself by.
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    key_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    uid: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    saved_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    saved_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    lost_key_ack_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    retired_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    retired_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    escrow_sealed: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    escrow_recipient: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    escrow_saved_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    escrow_saved_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
