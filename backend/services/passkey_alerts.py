# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
The alert raised when a passkey looks cloned.

A signature counter that did not move forward means a second copy of the
key signed in.  The passkey has already been disabled and the attempt
refused and audited (backend/api/passkey_login.py); this tells people: the
account's owner and every active administrator get an email, each in their
own language, and the server log carries a warning either way, so an
installation without email still has a trace outside the audit log.
"""

import logging
from typing import List, Optional

from sqlalchemy.orm import Session

from backend.i18n import _
from backend.persistence import models

logger = logging.getLogger(__name__)


def clone_message(
    userid: str, passkey_name: str, language: Optional[str] = None
) -> tuple:
    """The subject and body of the alert, in ``language``."""
    subject = _("SysManage security alert: a passkey was refused", language)
    body = _(
        "A sign-in to the account %(account)s used the passkey "
        '"%(passkey)s", but its signature counter went backwards. That '
        "happens when a copy of the key exists, so the sign-in was refused "
        "and the passkey has been disabled.\n\nIf you did not copy this key, "
        "treat the account as at risk: change its password, check its other "
        "passkeys and sign-in methods, and review the audit log.",
        language,
    ) % {"account": userid, "passkey": passkey_name}
    return subject, body


def _recipients(db: Session, user) -> List[tuple]:
    """(address, language) for the owner and every active administrator."""
    seen = set()
    out = []
    admins = (
        db.query(models.User)
        .filter(models.User.is_admin.is_(True), models.User.active.is_(True))
        .all()
    )
    for person in [user, *admins]:
        address = getattr(person, "userid", None)
        if not address or address in seen:
            continue
        seen.add(address)
        out.append((address, getattr(person, "preferred_language", None)))
    return out


def notify_clone(db: Session, user, passkey, email_send_fn=None) -> int:
    """Warn the owner and the administrators; returns how many were sent.

    Never raises: the refusal has already happened, and an alert that
    cannot be sent must not turn it into a server error.
    """
    logger.warning(
        "Passkey %s of user %s refused and disabled: its signature counter "
        "went backwards (a cloned key)",
        passkey.id,
        user.id,
    )
    try:
        if email_send_fn is None:
            from backend.services.email_service import (  # noqa: PLC0415  pylint: disable=import-outside-toplevel
                EmailService,
            )

            email_send_fn = EmailService().send_email
        sent = 0
        for address, language in _recipients(db, user):
            subject, body = clone_message(user.userid, passkey.name, language)
            if email_send_fn(to_addresses=[address], subject=subject, body=body):
                sent += 1
        return sent
    except Exception as exc:  # pylint: disable=broad-exception-caught
        logger.warning("Passkey clone alert email not sent: %s", exc)
        return 0
