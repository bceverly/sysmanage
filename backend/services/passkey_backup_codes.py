# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Backup codes for passkey users, and the alert when one is used.

A user's first passkey comes with a set of single-use backup codes, shown
once on the Profile page: without them a lost device would leave only the
administrator's reset.  A user with an authenticator app already has a set
(on ``user_mfa_enrollment``) and keeps it; only when that set is used up is
a new one issued there.  A user without an authenticator app keeps the
codes on ``user_passkey_preference``.

Under the phishing-resistant requirement a backup code is the only way
around the passkey, so every use by a user the requirement covers is
written to the audit log and emailed to the user and every active
administrator, each in their own language.
"""

import logging
from typing import List, Optional

from sqlalchemy.orm import Session

from backend.i18n import _
from backend.persistence import models
from backend.services import mfa_service, passkey_policy
from backend.services.audit_service import (
    ActionType,
    AuditService,
    EntityType,
    Result,
)
from backend.services.passkey_alerts import recipients

logger = logging.getLogger(__name__)


def _held_codes(row) -> int:
    codes = getattr(row, "backup_codes_hashed", None) or []
    return len(codes) if isinstance(codes, list) else 0


def _preference(db: Session, user_id):
    return (
        db.query(models.UserPasskeyPreference)
        .filter(models.UserPasskeyPreference.user_id == user_id)
        .first()
    )


def remaining(db: Session, user_id) -> int:
    """Unused backup codes, wherever the user's set is kept."""
    enrollment = mfa_service.get_enrollment(db, user_id)
    return _held_codes(enrollment) + _held_codes(_preference(db, user_id))


def _count(db: Session) -> int:
    count = getattr(mfa_service.get_settings(db), "backup_code_count", None)
    return 10 if count is None else max(1, int(count))


def _store(db: Session, user_id, plaintext: List[str]) -> None:
    """Keep the hashes beside the authenticator app, else on the passkey
    preference row; a new set replaces the old one."""
    hashed = mfa_service.hash_backup_codes(plaintext)
    enrollment = mfa_service.get_enrollment(db, user_id)
    # An authenticator app still being set up is not a home: its first
    # confirmed code issues a set of its own (which replaces this one).
    if enrollment is not None and enrollment.confirmed_at is not None:
        enrollment.backup_codes_hashed = hashed
        return
    row = passkey_policy.ensure_preference_row(db, user_id)
    row.backup_codes_hashed = hashed


def issue_if_none(db: Session, user) -> Optional[List[str]]:
    """At the user's first passkey: a set of codes, unless one is unused.

    Returns the plaintext codes (shown once; only hashes are kept) or None
    when the user still has codes.  The caller commits.
    """
    if remaining(db, user.id) > 0:
        return None
    plaintext = mfa_service.generate_backup_codes(_count(db))
    _store(db, user.id, plaintext)
    return plaintext


def regenerate(db: Session, user) -> List[str]:
    """A new set for a passkey user without an authenticator app (the old
    set stops working).  The caller checked the user's proof and commits."""
    plaintext = mfa_service.generate_backup_codes(_count(db))
    _store(db, user.id, plaintext)
    return plaintext


def clear(db: Session, user_id) -> None:
    """Drop the passkey-held set (an administrator's reset, or the user's
    authenticator app taking over with its own set)."""
    row = _preference(db, user_id)
    if row is not None:
        row.backup_codes_hashed = None


# ---------------------------------------------------------------------
# A backup code was used
# ---------------------------------------------------------------------


def use_message(userid: str, left: int, language: Optional[str] = None) -> tuple:
    """The subject and body of the alert, in ``language``."""
    subject = _("SysManage security alert: a backup code was used", language)
    body = _(
        "A backup code was used to confirm a sign-in or a security change "
        "for the account %(account)s instead of its passkey. Backup codes "
        "left: %(left)s.\n\nIf this was not the account's owner, treat the "
        "account as at risk: change its password, check its passkeys and "
        "review the audit log.",
        language,
    ) % {"account": userid, "left": left}
    return subject, body


def _send(db: Session, user, left: int, email_send_fn) -> int:
    if email_send_fn is None:
        from backend.services.email_service import (  # noqa: PLC0415  pylint: disable=import-outside-toplevel
            EmailService,
        )

        email_send_fn = EmailService().send_email
    sent = 0
    for address, language in recipients(db, user):
        subject, body = use_message(user.userid, left, language)
        if email_send_fn(to_addresses=[address], subject=subject, body=body):
            sent += 1
    return sent


def note_use(db: Session, user, action: str, email_send_fn=None) -> int:
    """Audit and announce a backup-code use by a user the phishing-resistant
    requirement covers; returns how many emails were sent (0 out of scope).

    ``action`` says what the code confirmed ("sign-in", "passkey
    registration", ...).  Never raises: the code has been accepted, and an
    alert that cannot be sent must not turn that into a server error.
    """
    try:
        if not passkey_policy.in_scope(mfa_service.get_settings(db), user):
            return 0
        left = remaining(db, user.id)
        AuditService.log(
            db=db,
            user_id=user.id,
            username=user.userid,
            action_type=ActionType.LOGIN,
            entity_type=EntityType.USER,
            entity_id=str(user.id),
            entity_name=user.userid,
            description="Backup code used under the phishing-resistant requirement",
            result=Result.SUCCESS,
            details={"action": action, "backup_codes_left": left},
        )
        logger.warning(
            "User %s used a backup code (%s) under the phishing-resistant "
            "requirement; %s left",
            user.id,
            action,
            left,
        )
        return _send(db, user, left, email_send_fn)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        logger.warning("Backup code alert not sent: %s", exc)
        return 0
