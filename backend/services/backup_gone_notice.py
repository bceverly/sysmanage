# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Telling someone about backups of hosts that are gone (ROADMAP 28.24).

Each scheduler pass (the leader's backup tick), the way a quota change is
announced (27.4): a warning in the log, an audit entry, and an e-mail to the
backup managers when e-mail is set up (``backup_gone_expiry`` warns the same
way ahead of a gone host's cloud copy expiring) -- once per repository whose host (or
policy) went, and once per host that has been silent for longer than the
threshold with backups still on storage (again only after it was seen and
went silent once more).  The Backups page lists them all, and its Overview
counts them.  Never raises: a notice is not worth a failed pass.
"""

import logging
from datetime import datetime
from typing import Callable, List, Optional, Tuple

from sqlalchemy.orm import Session

from backend.i18n import _
from backend.persistence import models
from backend.persistence.tenant_context import get_active_tenant
from backend.services import backup_gone as gone
from backend.services import backup_gone_runs as runs
from backend.services import backup_jobs as jobs
from backend.services import user_language

logger = logging.getLogger(__name__)


def _new_gone(db: Session) -> List[models.BackupGoneRepository]:
    rows = (
        db.query(models.BackupGoneRepository)
        .filter(
            models.BackupGoneRepository.notified_at.is_(None),
            models.BackupGoneRepository.status == gone.KEPT,
            models.BackupGoneRepository.reason.in_(
                (gone.DELETED, gone.POLICY, gone.FOUND)
            ),
        )
        .all()
    )
    return [r for r in rows if not gone.reclaimed(db, r)]


def _new_silent(db: Session, now: datetime):
    silent = gone.silent_hosts(db, now)
    quiet_ids = {str(policy.id) for policy, _host in silent}
    # Seen again: told again the next time it goes quiet.
    for policy in db.query(models.BackupPolicy).filter(
        models.BackupPolicy.silent_notified_at.isnot(None)
    ):
        if str(policy.id) not in quiet_ids:
            policy.silent_notified_at = None
    return [(p, h) for p, h in silent if p.silent_notified_at is None]


def _line(name: Optional[str], why: str) -> str:
    return f"- {name or '?'}: {why}"


def _body(rows, silent, days: int) -> str:
    lines = [
        _(
            "These backups are still on storage, but no host that SysManage "
            "manages owns them. Open Backups, Storage, Backups of hosts that "
            "are gone, to remove them safely or keep them."
        ),
        "",
    ]
    for row in rows:
        why = (
            _("found on storage, owned by no host")
            if row.reason == gone.FOUND
            else _("host deleted")
        )
        lines.append(_line(row.fqdn or row.repo_dir, why))
    for _policy, host in silent:
        lines.append(_line(host.fqdn, _("not seen for more than %d days") % days))
    return "\n".join(lines)


def _announce(db: Session, rows, silent, days: int) -> None:
    logger.warning(
        "Backups of hosts that are gone: %d repositories left by deleted hosts "
        "or found on storage, %d hosts silent for more than %d days",
        len(rows), len(silent), days,
    )  # fmt: skip
    # pylint: disable=import-outside-toplevel
    from backend.services.audit_service import (  # noqa: PLC0415
        ActionType,
        AuditService,
        EntityType,
    )

    AuditService.log(
        db=db,
        action_type=ActionType.UPDATE,
        entity_type=EntityType.BACKUP,
        description="Backups of hosts that are gone found",
        details={"repositories": [r.repository_path for r in rows],
                 "silent_hosts": [h.fqdn for _p, h in silent]},  # fmt: skip
        commit=False,
    )
    mail(
        db,
        lambda: (_("Backups of hosts that are gone"), _body(rows, silent, days)),
    )


def mail(db: Session, compose: Callable[[], Tuple[str, str]]) -> None:
    """To the backup managers, when e-mail is set up; never raises.

    ``compose()`` gives ``(subject, body)``; it is called once per language
    the managers use, so each reads the mail in their own."""
    try:
        # pylint: disable=import-outside-toplevel
        from backend.services.backup_escrow import (  # noqa: PLC0415
            _backup_managers,  # pylint: disable=protected-access
        )
        from backend.services.email_service import email_service  # noqa: PLC0415

        if not email_service.is_enabled():
            return
        tenant_id = get_active_tenant()
        user_language.send_in_their_languages(
            db,
            _backup_managers(db),
            compose,
            lambda to, subject, body: email_service.send_email(
                to, subject, body, tenant_id=tenant_id
            ),
        )
    except Exception:  # pylint: disable=broad-except
        logger.exception("Gone-host backup e-mail not sent")


def tick(db: Session, now: Optional[datetime] = None) -> int:
    """One pass: new notices sent, stalled jobs failed.  How many hosts or
    repositories were announced.  Never raises."""
    now = now or jobs.now()
    try:
        runs.fail_silent(db, now)
        # pylint: disable=import-outside-toplevel
        from backend.services import backup_gone_expiry  # noqa: PLC0415

        backup_gone_expiry.tick(db, now)
        rows = _new_gone(db)
        silent = _new_silent(db, now)
        if not rows and not silent:
            return 0
        _announce(db, rows, silent, gone.threshold_days(db))
        for row in rows:
            row.notified_at = now
        for policy, _host in silent:
            policy.silent_notified_at = now
        db.flush()
        return len(rows) + len(silent)
    except Exception:  # pylint: disable=broad-except
        logger.exception("Gone-host backup notice failed")
        return 0
