# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Which Macs have a volume owner password in OpenBAO (2026-12-20).

Apple Silicon Macs install macOS updates and upgrades only with a volume
owner's credentials.  The PASSWORD lives in OpenBAO only, under the tenant's
own path (services/volume_owner_credentials.py); this row keeps what the
page shows about it -- the account name, who set it and when, when it was
last sent -- and where OpenBAO holds it.  Tenant data, like hosts; one row
per host, removed with the host.
"""

from sqlalchemy import Column, DateTime, String

from backend.persistence.db import Base
from backend.persistence.models.core import GUID

__all__ = ["HostVolumeOwner"]


class HostVolumeOwner(Base):
    """A host's volume owner credential: everything but the password."""

    __tablename__ = "host_volume_owner"

    # A soft reference to host.id (no foreign key, like message_queue): the
    # host delete removes this row and the OpenBAO entry itself.
    host_id = Column(GUID(), primary_key=True)
    username = Column(String(255), nullable=False)
    vault_path = Column(String(500), nullable=False)
    set_at = Column(DateTime, nullable=False)
    set_by = Column(String(255), nullable=True)
    last_sent_at = Column(DateTime, nullable=True)
