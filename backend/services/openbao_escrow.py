# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Is OpenBAO's unseal material escrowed?  (ROADMAP 28.5, Bryan 2026-12-22.)

OpenBAO's ``init.json`` (the unseal or recovery key and the root token) is
deliberately left out of the server's own backup (``backup_server_paths``),
so a restore after a total loss needs the copy the operator saved somewhere
safe.  Production's init.json was rewritten on 2026-12-19 and nothing said
the saved copy might be stale.

The server never reads that file: it is root-only, and the server keeps no
copy of its content.  The root-side restart helper
(``installer/restart-helper``), which already runs as root on request or
every minute, writes ``openbao-unseal.sha256`` in the server's state
directory: the SHA-256 of init.json, nothing else.  The server reads that
fingerprint, asks the helper to refresh it (``openbao-fingerprint-request``,
for the path watchers) when it is older than ``REFRESH_SECONDS``, and
compares it with the fingerprint the operator last confirmed saving
(``ServerConfiguration.openbao_unseal_fingerprint``, with who and when).

``state`` is:

* ``ok``          the current material is the one confirmed saved;
* ``unconfirmed`` nobody has confirmed saving it;
* ``changed``     it differs from the one confirmed saved;
* ``unknown``     no fingerprint here: a source install (.vault_credentials),
                  the snap, the container or a platform whose helper does not
                  write one, or the helper has not run yet;
* ``not_applicable`` OpenBAO is not configured.

The OpenBAO card and the Backups page warn on ``unconfirmed`` and
``changed``; confirming records the current fingerprint (Start Vault or
Stop Vault) and is audited.  Only a short prefix of a fingerprint leaves the
server.
"""

import logging
import os
import re
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

from sqlalchemy.orm import Session

from backend.persistence import models
from backend.persistence.models.server_configuration import (
    SINGLETON_SERVER_CONFIG_ID,
)
from backend.services import openbao_health, server_restart

logger = logging.getLogger(__name__)

FINGERPRINT_NAME = "openbao-unseal.sha256"
REQUEST_NAME = "openbao-fingerprint-request"
# The cron watchers rewrite the fingerprint every minute; the path watchers
# only when asked.  Older than this, the server asks.
REFRESH_SECONDS = 10 * 60
SHOWN_PREFIX = 12
CONFIRM_AUDIT = "OpenBAO unseal material confirmed saved"

_HEX64 = re.compile(r"[0-9a-f]{64}\Z")


def _state_dir() -> str:
    return os.path.dirname(server_restart.request_path())


def _fingerprint_file() -> str:
    return os.path.join(_state_dir(), FINGERPRINT_NAME)


def read_fingerprint() -> Tuple[Optional[str], Optional[float]]:
    """The helper's fingerprint and when it was written; (None, None) when
    there is none (or it is not a well-formed SHA-256)."""
    path = _fingerprint_file()
    try:
        if os.path.islink(path):
            return None, None
        with open(path, "r", encoding="ascii") as handle:
            text = handle.read(200).strip().lower()
        written = os.stat(path).st_mtime
    except (OSError, UnicodeDecodeError):
        return None, None
    value = text.split()[0] if text else ""
    return (value, written) if _HEX64.match(value) else (None, None)


def request_refresh(now: Optional[float] = None) -> bool:
    """Ask the root helper to write the fingerprint again; True when a
    request was written.  Nothing in the file is read by the helper."""
    if not server_restart.helper_installed() or server_restart.in_container():
        return False
    target = os.path.join(_state_dir(), REQUEST_NAME)
    now = time.time() if now is None else now
    try:
        asked = os.lstat(target).st_mtime
    except OSError:
        asked = None  # no request waiting: write one below
    if asked is not None and now - asked < REFRESH_SECONDS:
        return False  # asked recently; the helper has not run yet
    try:
        with open(target, "w", encoding="ascii") as handle:
            handle.write(datetime.now(timezone.utc).isoformat() + "\n")
    except OSError as error:
        logger.debug("Could not ask for the OpenBAO fingerprint: %s", error)
        return False
    return True


def current_fingerprint(now: Optional[float] = None) -> Optional[str]:
    """The current material's fingerprint, asking for a fresh one when it is
    missing or old."""
    now = time.time() if now is None else now
    value, written = read_fingerprint()
    if value is None or written is None or now - written > REFRESH_SECONDS:
        request_refresh(now)
    return value


def _row(db: Session):
    return db.query(models.ServerConfiguration).first()


def _iso(when: Optional[datetime]) -> Optional[str]:
    return when.isoformat() + "Z" if when is not None else None


def _short(value: Optional[str]) -> Optional[str]:
    return value[:SHOWN_PREFIX] if value else None


def _state(current: Optional[str], confirmed: Optional[str]) -> str:
    if current is None:
        return "unknown"
    if not confirmed:
        return "unconfirmed"
    return "ok" if current == confirmed else "changed"


def status(db: Session, now: Optional[float] = None) -> Dict[str, Any]:
    """What the OpenBAO card and the Backups page show."""
    if not openbao_health.configured():
        return {"state": "not_applicable", "warn": False}
    current = current_fingerprint(now)
    row = _row(db)
    confirmed = getattr(row, "openbao_unseal_fingerprint", None)
    state = _state(current, confirmed)
    return {
        "state": state,
        "warn": state in ("unconfirmed", "changed"),
        "current": _short(current),
        "confirmed": _short(confirmed),
        "confirmed_at": _iso(getattr(row, "openbao_unseal_confirmed_at", None)),
        "confirmed_by": getattr(row, "openbao_unseal_confirmed_by", None),
        "helper": server_restart.helper_installed(),
    }


class FingerprintUnknown(RuntimeError):
    """There is no current fingerprint to confirm."""


def confirm(db: Session, user) -> Dict[str, Any]:
    """Record that ``user`` saved the CURRENT unseal material, and audit it.
    Raises ``FingerprintUnknown`` when there is no current fingerprint."""
    # pylint: disable=import-outside-toplevel
    from backend.services.audit_service import (  # noqa: PLC0415
        ActionType,
        AuditService,
        EntityType,
    )

    current, _written = read_fingerprint()
    if current is None:
        raise FingerprintUnknown()
    row = _row(db)
    if row is None:
        row = models.ServerConfiguration(id=SINGLETON_SERVER_CONFIG_ID)
        db.add(row)
    previous = row.openbao_unseal_fingerprint
    row.openbao_unseal_fingerprint = current
    row.openbao_unseal_confirmed_at = datetime.now(timezone.utc).replace(tzinfo=None)
    row.openbao_unseal_confirmed_by = user.userid
    db.flush()
    AuditService.log(
        db,
        ActionType.UPDATE,
        EntityType.SETTING,
        CONFIRM_AUDIT,
        user_id=user.id,
        username=user.userid,
        entity_name="openbao",
        details={
            "fingerprint_prefix": _short(current),
            "previous_prefix": _short(previous),
        },
        commit=False,
    )
    db.commit()
    return status(db)
