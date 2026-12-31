# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A Mac's volume owner password, kept in OpenBAO (2026-12-20, Bryan).

An Apple Silicon Mac installs macOS updates and upgrades only with a volume
owner's credentials (``softwareupdate`` / ``startosinstall`` ``--user``
``--stdinpass``), even as root.  An operator holding "Manage Volume Owner
Passwords" types them once per Mac:

* the PASSWORD goes straight to OpenBAO under the tenant's own path
  (``<mount>/data/secrets/volume_owner/<tenant id or server>/<id>``, KV v2,
  the server's existing ``VaultService``), never into the database, a log or
  an answer of the API;
* the ``host_volume_owner`` row keeps the rest: the account name, who set it
  and when, when it was last sent, and the OpenBAO path;
* it is read back only when a command that needs it is queued
  (``volume_owner_dispatch``), encrypted to the Mac's own key;
* replacing it writes the new one and then deletes the old entry; removing it
  (the page's Remove, or deleting the host) deletes the entry and the row.

The cloud backup passwords (``cloud_backup_secrets``) are kept the same way.
"""

import logging
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from backend.i18n import _
from backend.persistence import models
from backend.services import openbao_health, tenant_secret_scope

logger = logging.getLogger(__name__)

SECRET_TYPE = "volume_owner"  # nosec B105  # the OpenBAO path segment
# A macOS short (account) name: what --user takes.  ASCII only: re.ASCII
# keeps \w to [A-Za-z0-9_] (without it \w takes any Unicode letter).
_USERNAME = re.compile(r"^\w[\w.-]{0,254}\Z", re.ASCII)
MAX_PASSWORD = 1024


class CredentialRefused(Exception):
    """A request refused; ``status`` is the HTTP status, the message is for
    the operator (never contains the password)."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _vault(vault=None):
    if vault is not None:
        return vault
    # pylint: disable-next=import-outside-toplevel
    from backend.services.vault_service import VaultService  # noqa: PLC0415

    return VaultService()


def _tenant_scope() -> str:
    """The OpenBAO subpath of the active tenant (``server`` outside one)."""
    # pylint: disable-next=import-outside-toplevel
    from backend.persistence.tenant_context import get_active_tenant  # noqa: PLC0415

    tenant = get_active_tenant()
    return str(tenant) if tenant else "server"


def check_username(username: Any) -> str:
    text = str(username or "").strip()
    if not _USERNAME.match(text):
        raise CredentialRefused(
            422,
            _(
                "Enter the account name of a volume owner on this Mac (letters, "
                "digits, dots, hyphens and underscores)"
            ),
        )
    return text


def check_password(password: Any) -> str:
    if not isinstance(password, str) or not password:
        raise CredentialRefused(422, _("Enter the volume owner's password"))
    if len(password) > MAX_PASSWORD or "\x00" in password or "\n" in password:
        raise CredentialRefused(
            422,
            _(
                "The password cannot be longer than 1024 characters or hold a line break"
            ),
        )
    return password


def row_for(db: Session, host_id: Any) -> Optional[models.HostVolumeOwner]:
    return (
        db.query(models.HostVolumeOwner)
        .filter(models.HostVolumeOwner.host_id == host_id)
        .first()
    )


def _iso(when) -> Optional[str]:  # a DateTime column value or None
    return when.replace(tzinfo=timezone.utc).isoformat() if when else None


def describe(row: Optional[models.HostVolumeOwner]) -> Dict[str, Any]:
    """What the API says about a host's credential: never the password nor
    where OpenBAO keeps it."""
    if row is None:
        return {"set": False}
    return {
        "set": True,
        "username": row.username,
        "set_at": _iso(row.set_at),
        "set_by": row.set_by,
        "last_sent_at": _iso(row.last_sent_at),
    }


def status(db: Session, host_id: Any) -> Dict[str, Any]:
    return describe(row_for(db, host_id))


def delete_entry(vault_path: Optional[str], vault=None) -> bool:
    """Delete an OpenBAO entry; a failure is logged (with the path, never
    the content), not raised."""
    if not vault_path:
        return True
    try:
        _vault(vault).delete_secret(vault_path)
        return True
    except Exception as error:  # pylint: disable=broad-exception-caught
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure -- args are a host id or vault path and an exception type name, never the password
        logger.warning(
            "Could not delete a volume owner password from OpenBAO (%s): %s",
            vault_path,
            type(error).__name__,
        )
        return False


def store(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    db: Session,
    host: Any,
    username: Any,
    password: Any,
    set_by: Optional[str],
    vault=None,
) -> Dict[str, Any]:
    """Keep ``host``'s volume owner credential (the caller commits ``db``
    and then deletes the returned ``replaced`` path)."""
    name = check_username(username)
    secret = check_password(password)
    try:
        stored = _vault(vault).store_secret(
            secret_name=f"volume-owner/{host.id}",
            secret_data=secret,
            secret_type=SECRET_TYPE,
            secret_subtype=_tenant_scope(),
        )
    except Exception as error:  # pylint: disable=broad-exception-caught
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure -- args are a host id or vault path and an exception type name, never the password
        logger.error(  # NOSONAR - no traceback: OpenBAO's error can carry the password
            "OpenBAO refused a volume owner password for host %s: %s",
            host.id,
            type(error).__name__,
        )
        raise CredentialRefused(
            503,
            openbao_health.explain(
                _("OpenBAO could not store the password; check that it is running")
            ),
        ) from error
    finally:
        del secret
    path = stored.get("vault_path") if isinstance(stored, dict) else None
    if not path:
        raise CredentialRefused(
            503, _("OpenBAO did not say where it stored the password")
        )
    row = row_for(db, host.id)
    replaced = row.vault_path if row is not None else None
    if row is None:
        row = models.HostVolumeOwner(host_id=host.id)
        db.add(row)
    row.username = name
    row.vault_path = path
    row.set_at = _utcnow()
    row.set_by = set_by
    row.last_sent_at = None
    db.flush()
    return {"row": row, "replaced": replaced}


def clear(db: Session, host_id: Any) -> Optional[str]:
    """Remove the row; the OpenBAO path to delete once ``db`` is committed,
    or None when nothing was set."""
    row = row_for(db, host_id)
    if row is None:
        return None
    path = row.vault_path
    db.delete(row)
    db.flush()
    return path


def sweep_orphans(db: Session) -> List[str]:
    """Remove the rows of hosts that no longer exist (deleted by a path other
    than ``host_removal.remove_host``, which clears its own row); the OpenBAO
    paths to delete once ``db`` is committed.  Never commits."""
    known = db.query(models.Host.id)
    rows = (
        db.query(models.HostVolumeOwner)
        .filter(~models.HostVolumeOwner.host_id.in_(known))
        .all()
    )
    paths = [row.vault_path for row in rows if row.vault_path]
    for row in rows:
        db.delete(row)
    if rows:
        db.flush()
    return paths


class CredentialUnavailable(Exception):
    """OpenBAO did not give the password back (``code`` says why)."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def read(row: models.HostVolumeOwner, vault=None) -> Tuple[str, str]:
    """``(username, password)`` from OpenBAO.  Only the dispatch calls this,
    and only to encrypt it to the host at once."""
    if tenant_secret_scope.is_foreign(row.vault_path):
        raise CredentialUnavailable("foreign_tenant")
    try:
        stored = _vault(vault).retrieve_secret(row.vault_path)
    except Exception as error:  # pylint: disable=broad-exception-caught
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure -- args are a host id or vault path and an exception type name, never the password
        logger.error(  # NOSONAR - no traceback: OpenBAO's error can carry the password
            "OpenBAO did not return the volume owner password of host %s: %s",
            row.host_id,
            type(error).__name__,
        )
        raise CredentialUnavailable("vault_unavailable") from error
    content = stored.get("content") if isinstance(stored, dict) else None
    if not isinstance(content, str) or not content:
        raise CredentialUnavailable("vault_empty")
    return row.username, content


REASON_NEEDS_VOLUME_OWNER = "needs_volume_owner"
REASON_AGENT_OUTDATED = "agent_outdated"
_APPLE_SILICON = ("arm64", "aarch64")


def _release_section(host: Any) -> Dict[str, Any]:
    # pylint: disable-next=import-outside-toplevel
    from backend.services.agent_capability_service import get_capability_report

    section = (get_capability_report(host) or {}).get("release_upgrade")
    return section if isinstance(section, dict) else {}


def applies_to(host: Any) -> bool:
    """A Mac that needs a volume owner's password: Apple Silicon, or one
    whose agent says so."""
    # pylint: disable-next=import-outside-toplevel
    from backend.services import os_family

    if os_family.os_family(host).family != os_family.MACOS:
        return False
    if str(getattr(host, "machine_architecture", "") or "").lower() in _APPLE_SILICON:
        return True
    return _release_section(host).get("reason") == REASON_NEEDS_VOLUME_OWNER


def key_problem(host: Any) -> Optional[str]:
    """Why the password could not be encrypted to ``host`` now, or None."""
    # pylint: disable-next=import-outside-toplevel
    from backend.security import volume_owner_crypto as crypto

    try:
        crypto.host_public_key(host)
    except crypto.NoHostKey as refused:
        return refused.code
    return None


def apply_to_eligibility(db: Session, host: Any, answer: Dict[str, Any]) -> None:
    """A release upgrade refused only for want of a volume owner's password
    becomes possible once one is set, the agent can take it and the host has
    a key to encrypt it to; otherwise the reason says which is missing."""
    if answer.get("reason") != REASON_NEEDS_VOLUME_OWNER:
        return
    row = row_for(db, host.id)
    answer["volume_owner"] = describe(row)
    if row is None:
        return
    if not answer.get("accepts_volume_owner"):
        answer.update(reason=REASON_AGENT_OUTDATED)
        return
    problem = key_problem(host)
    if problem:
        answer.update(reason=problem)
        return
    # pylint: disable-next=import-outside-toplevel
    from backend.services import release_upgrade_methods as methods

    answer.update(
        supported=True,
        eligible=True,
        reason=None,
        # As release_upgrade_service.eligibility says it for an eligible host.
        nothing_offered=answer.get("method") in methods.OFFER_LISTED
        and not answer.get("targets")
        and not answer.get("targets_unknown"),
    )
