# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Warning before the cloud copy of a gone host's backups expires (ROADMAP
28.24).

The cloud copy's bucket deletes each stream by age (its lifecycle rule,
27.3), whatever happens on the storage host, and each stream's expiry is
recorded -- so the date a gone host's covered snapshots start to leave the
bucket is known (``backup_gone_offsite.coverage``'s ``until``).  Once it is
less than the admin's notice period away (default 30 days, a setting), the
backup managers are told once for that date: a warning in the log, an audit
entry and an e-mail, as the gone notice itself is.  It matters most after a
safe removal, when the cloud copy is the only copy left.  A later date (a
newer stream, a longer rule) is told again when it comes near.

Checked at most hourly per tenant (it reads every kept record's streams);
never raises.
"""

import logging
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from backend.i18n import _
from backend.persistence import models
from backend.persistence.tenant_context import get_active_tenant
from backend.services import backup_gone as gone
from backend.services import backup_gone_removal as removal
from backend.services import backup_jobs as jobs

logger = logging.getLogger(__name__)

EVERY_SECONDS = 3600
# Records whose cloud copy may still matter: on storage, or removed (the
# cloud copy is then all there is).
WATCHED = (gone.KEPT, gone.FAILED, gone.AWAITING, gone.CONFIRMING, gone.REMOVED)
_LAST: Dict[Optional[str], datetime] = {}


def _parse(value) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(str(value)).replace(tzinfo=None)
    except (TypeError, ValueError):
        return None


def due(
    db: Session, now: datetime, days: int
) -> List[Tuple[models.BackupGoneRepository, datetime, int]]:
    """``(row, keep-until, snapshots in the cloud copy)`` for each record
    whose cloud copy starts to expire within ``days`` and was not yet warned
    about for that date."""
    out = []
    horizon = now + timedelta(days=days)
    for row in db.query(models.BackupGoneRepository).filter(
        models.BackupGoneRepository.status.in_(WATCHED)
    ):
        found = removal.coverage_of(db, row)
        until = _parse(found.get("until"))
        if until is None or until <= now or until > horizon:
            continue
        if row.expiry_warned_until == until:
            continue
        in_cloud = sum(
            1 for s in found.get("snapshots") or [] if s.get("until") is not None
        )
        out.append((row, until, in_cloud))
    return out


def _body(found, days: int) -> str:
    lines = [
        _(
            "The off-site cloud copy of these backups of hosts that are gone "
            "will start to be deleted by the bucket's lifecycle rule within %d "
            "days. Restore what you need first, or extend the rule. Where the "
            "copy on the storage host was removed, the cloud copy is the only "
            "copy left."
        )
        % days,
        "",
    ]
    for row, until, count in found:
        lines.append(
            "- "
            + (row.fqdn or row.repo_dir)
            + ": "
            + _("%(count)d snapshots, from %(date)s")
            % {"count": count, "date": until.strftime("%Y-%m-%d")}
        )
    return "\n".join(lines)


def _announce(db: Session, found, days: int) -> None:
    logger.warning(
        "Cloud copy of the backups of %d hosts that are gone expires within %d days",
        len(found), days,
    )  # fmt: skip
    # pylint: disable=import-outside-toplevel
    from backend.services import backup_gone_notice  # noqa: PLC0415
    from backend.services.audit_service import (  # noqa: PLC0415
        ActionType,
        AuditService,
        EntityType,
    )

    AuditService.log(
        db=db,
        action_type=ActionType.UPDATE,
        entity_type=EntityType.BACKUP,
        description="Cloud copy of a gone host's backups expires soon",
        details={"repositories": [
            {"repository": r.repository_path, "host": r.fqdn,
             "until": u.isoformat(), "snapshots": n} for r, u, n in found
        ]},
        commit=False,
    )  # fmt: skip
    backup_gone_notice.mail(
        db, lambda: (_("Cloud copy of backups of hosts that are gone expires soon"),
                     _body(found, days)),
    )  # fmt: skip


def tick(db: Session, now: Optional[datetime] = None) -> int:
    """One pass, at most hourly per tenant: how many records were warned
    about.  Never raises."""
    now = now or jobs.now()
    tenant = get_active_tenant()
    last = _LAST.get(tenant)
    if last is not None and (now - last).total_seconds() < EVERY_SECONDS:
        return 0
    _LAST[tenant] = now
    try:
        days = gone.expiry_days(db)
        found = due(db, now, days)
        if not found:
            return 0
        _announce(db, found, days)
        for row, until, _count in found:
            row.expiry_warned_until = until
        db.flush()
        return len(found)
    except Exception:  # pylint: disable=broad-except
        logger.exception("Gone-host cloud copy expiry warning failed")
        return 0
