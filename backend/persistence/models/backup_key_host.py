# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
A tenant's key host (ROADMAP 28.5, MULTITENANT_SAAS; decided 2026-12-27).

Tenant data, in the tenant's own database.  The tenant designates ONE of its
own hosts as its key host and installs its backup secret key there itself
(a local, root-only step; the key never passes through SysManage).  Restores,
browsing, full-read verification and restore drills of a repository
encrypted to the tenant's key then run their decrypting step on that host's
agent; the server only coordinates (services/backup_key_host).

* ``backup_key_host`` -- the tenant's current key host (one row) and what
  its agent last reported about the key installed there: whether it is
  there and safely owned, the PUBLIC key's fingerprint (compared with the
  tenant's key), and what its restate can do.  Never the key itself.
"""

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.persistence.db import Base
from backend.persistence.models.core import GUID


class BackupKeyHost(Base):  # type: ignore[valid-type,misc]
    """The host that holds the tenant's backup secret key."""

    __tablename__ = "backup_key_host"

    id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True, default=uuid.uuid4)
    host_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("host.id", ondelete="CASCADE"), nullable=False, index=True
    )
    set_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    set_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # The agent's last report (a ``kh_check`` run): installed, missing,
    # unsafe (wrong owner or mode) or unknown until one has come back.
    checked_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    key_state: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    key_id: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    key_kind: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    abilities: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
