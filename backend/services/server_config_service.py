# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Read/write accessors for the ``server_configuration`` singleton.

Centralises DB access for server-instance-wide settings (currently
just the air-gap ``server_role``) so the config module, the API
handler, and any future caller share one code path -- and so a missing
row degrades gracefully to the default instead of raising.
"""

from __future__ import annotations

import logging
import time

from backend.i18n import _
from backend.persistence import db, models
from backend.persistence.models.server_configuration import (
    DEFAULT_FEDERATION_ROLE,
    DEFAULT_SERVER_ROLE,
    SINGLETON_SERVER_CONFIG_ID,
    VALID_FEDERATION_ROLES,
    VALID_SERVER_ROLES,
)

logger = logging.getLogger(__name__)

# Phase 22.2: the role is read for every inbound agent message (air-gap repoint
# check) -- a database round trip and an ORM load each time, about 7% of the
# inbound worker's CPU under a 1,000-agent fleet.  It changes perhaps once in
# an installation's life, so it is cached briefly; set_server_role clears it.
_ROLE_TTL_SECONDS = 30.0
_role_cache = {"value": None, "at": 0.0}


def clear_server_role_cache() -> None:
    """Forget the cached role (set_server_role does this; tests may too)."""
    _role_cache["value"] = None
    _role_cache["at"] = 0.0


def get_server_role() -> str:
    """Return the configured server role, or the default on any failure.

    Reads the singleton ``server_configuration`` row.  Falls back to
    ``DEFAULT_SERVER_ROLE`` ("standard") when the row is missing or the
    DB isn't reachable -- the role is non-critical metadata, so a lookup
    failure should degrade to "no air gap" rather than crash the caller.
    """
    now = time.monotonic()
    if _role_cache["value"] is not None and now - _role_cache["at"] < _ROLE_TTL_SECONDS:
        return _role_cache["value"]
    try:
        session_local = db.get_session_local()
        with session_local() as session:
            row = session.query(models.ServerConfiguration).first()
            role = (
                row.air_gap_role
                if row is not None and row.air_gap_role
                else DEFAULT_SERVER_ROLE
            )
    except Exception as exc:  # pylint: disable=broad-exception-caught
        logger.warning("Could not read air_gap_role from DB; defaulting: %s", exc)
        return DEFAULT_SERVER_ROLE  # not cached: try the database again next time
    _role_cache["value"], _role_cache["at"] = role, now
    return role


def set_server_role(role: str) -> str:
    """Persist the server role to the singleton row.

    Upserts the singleton (creating it with the sentinel id if a fresh
    DB somehow lacks it).  Raises ``ValueError`` on an invalid role so
    the API layer can turn it into a 400.  Returns the stored role.
    """
    if role not in VALID_SERVER_ROLES:
        raise ValueError(
            _("Invalid server role %(role)s; must be one of: %(allowed)s")
            % {"role": role, "allowed": ", ".join(VALID_SERVER_ROLES)}
        )
    session_local = db.get_session_local()
    with session_local() as session:
        row = session.query(models.ServerConfiguration).first()
        if row is None:
            row = models.ServerConfiguration(
                id=SINGLETON_SERVER_CONFIG_ID, air_gap_role=role
            )
            session.add(row)
        else:
            row.air_gap_role = role
        session.commit()
    clear_server_role_cache()
    return role


def get_federation_role() -> str:
    """Return the configured federation role, or the default on any failure.

    Separate axis from :func:`get_server_role` -- reads ``federation_role``
    from the same singleton row.  Falls back to ``DEFAULT_FEDERATION_ROLE``
    ("none") when the row is missing or the DB isn't reachable.
    """
    try:
        session_local = db.get_session_local()
        with session_local() as session:
            row = session.query(models.ServerConfiguration).first()
            if row is None or not row.federation_role:
                return DEFAULT_FEDERATION_ROLE
            return row.federation_role
    except Exception as exc:  # pylint: disable=broad-exception-caught
        logger.warning("Could not read federation_role from DB; defaulting: %s", exc)
        return DEFAULT_FEDERATION_ROLE


def set_federation_role(role: str) -> str:
    """Persist the federation role to the singleton row.

    Upserts the singleton (creating it with the sentinel id if a fresh DB
    lacks it).  Raises ``ValueError`` on an invalid role.  Returns the
    stored role.
    """
    if role not in VALID_FEDERATION_ROLES:
        raise ValueError(
            _("Invalid federation role %(role)s; must be one of: %(allowed)s")
            % {"role": role, "allowed": ", ".join(VALID_FEDERATION_ROLES)}
        )
    session_local = db.get_session_local()
    with session_local() as session:
        row = session.query(models.ServerConfiguration).first()
        if row is None:
            row = models.ServerConfiguration(
                id=SINGLETON_SERVER_CONFIG_ID, federation_role=role
            )
            session.add(row)
        else:
            row.federation_role = role
        session.commit()
    return role


def get_import_device():
    """Return the configured air-gap import block device, or None.

    The device node (e.g. ``/dev/sr0``) an Air-Gap Repository operator
    picked as the import drive.  None when unset or on any DB failure.
    """
    try:
        session_local = db.get_session_local()
        with session_local() as session:
            row = session.query(models.ServerConfiguration).first()
            return row.airgap_import_device if row else None
    except Exception as exc:  # pylint: disable=broad-exception-caught
        logger.warning("Could not read airgap_import_device from DB: %s", exc)
        return None


def set_import_device(device):
    """Persist the air-gap import block device (or None to clear)."""
    session_local = db.get_session_local()
    with session_local() as session:
        row = session.query(models.ServerConfiguration).first()
        if row is None:
            row = models.ServerConfiguration(
                id=SINGLETON_SERVER_CONFIG_ID,
                air_gap_role=DEFAULT_SERVER_ROLE,
                airgap_import_device=device,
            )
            session.add(row)
        else:
            row.airgap_import_device = device
        session.commit()
    return device
