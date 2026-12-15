# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Each user's UI language, remembered for mail sent outside their requests.

A request is answered in its own ``Accept-Language`` (see
backend/startup/language_middleware.py), but mail the server sends later
(backup notices, a reminder to another user) has no request to read.  So
the language a signed-in user's requests carry is stored on their ``user``
row (``preferred_language``), and every email the server writes for a
user is composed inside ``language_scope`` of that user's language.

Which language an email is written in, first that applies:

1. a language the request names explicitly (the MFA email code's body);
2. the current request's language, when the reader is the one asking
   (password reset, MFA email code);
3. the reader's stored preference;
4. the server's language.

Mail about someone else's account (an invitation, a new account's setup
link) uses the reader's stored preference before the request's language.
"""

import logging
import time
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from sqlalchemy import or_
from sqlalchemy.orm import Session, sessionmaker
from starlette.concurrency import run_in_threadpool

from backend.i18n import language_scope, request_language, supported_language
from backend.persistence import db as db_module
from backend.persistence import models

logger = logging.getLogger(__name__)

# userid -> (language, when) last stored for them by this process, so a
# signed-in request only touches the database when the language changed.
# An entry is trusted for _KNOWN_SECONDS only: another worker may have
# stored a different language since.  Bounded: cleared when it grows past
# _KNOWN_LIMIT (each entry is cheap to relearn: one UPDATE that matches
# nothing).
_KNOWN: Dict[str, Tuple[str, float]] = {}
_KNOWN_LIMIT = 10000
_KNOWN_SECONDS = 600.0


def _known(userid: str) -> Optional[str]:
    entry = _KNOWN.get(userid)
    if entry is None or time.monotonic() - entry[1] > _KNOWN_SECONDS:
        return None
    return entry[0]


def first_language(*candidates: Optional[str]) -> Optional[str]:
    """The first candidate that names a shipped locale, as its locale code;
    None (the server's language) when none does."""
    for candidate in candidates:
        language = supported_language(candidate)
        if language:
            return language
    return None


def remember(userid: str, language: str) -> bool:
    """Store ``language`` as ``userid``'s preference when it differs.

    Runs on the main engine, where user identities live (as in
    ``require_authenticated_user``).  True when a row changed.  Never
    raises: a failed write only means mail keeps the old language.
    """
    if not userid or not supported_language(language):
        return False
    session = sessionmaker(
        autocommit=False, autoflush=False, bind=db_module.get_engine()
    )()
    try:
        column = models.User.preferred_language
        changed = (
            session.query(models.User)
            .filter(models.User.userid == userid)
            .filter(or_(column.is_(None), column != language))
            .update({column: language}, synchronize_session=False)
        )
        session.commit()
    except Exception:  # pylint: disable=broad-except
        session.rollback()
        logger.warning("Could not store the UI language of %s", userid, exc_info=True)
        return False
    finally:
        session.close()
    if len(_KNOWN) >= _KNOWN_LIMIT:
        _KNOWN.clear()
    _KNOWN[userid] = (language, time.monotonic())
    return bool(changed)


async def remember_request_language(userid: Optional[str]) -> None:
    """After a signed-in request is authenticated: store the language it
    carries as the user's preference, when the request names a supported
    one and this process has not already stored it."""
    language = request_language()
    if not userid or not language or _known(userid) == language:
        return
    await run_in_threadpool(remember, userid, language)


def _stored(db: Session, emails: List[str]) -> Dict[str, Optional[str]]:
    try:
        rows = (
            db.query(models.User.userid, models.User.preferred_language)
            .filter(models.User.userid.in_(emails))
            .all()
        )
    except Exception:  # pylint: disable=broad-except
        logger.warning("Could not read users' UI languages", exc_info=True)
        return {}
    return {row[0]: supported_language(row[1]) for row in rows}


def stored_language(db: Session, email: Optional[str]) -> Optional[str]:
    """``email``'s stored UI language, or None (server language)."""
    if not email:
        return None
    return _stored(db, [email]).get(email)


def by_language(db: Session, emails: Iterable[str]) -> Dict[Optional[str], List[str]]:
    """Group recipients by their stored UI language (None: the server's)."""
    wanted = sorted({email for email in emails if email})
    stored = _stored(db, wanted) if wanted else {}
    groups: Dict[Optional[str], List[str]] = {}
    for email in wanted:
        groups.setdefault(stored.get(email), []).append(email)
    return groups


def send_in_their_languages(
    db: Session,
    recipients: Iterable[str],
    compose: Callable[[], Tuple[str, str]],
    send: Callable[[List[str], str, str], bool],
) -> bool:
    """Send one mail to ``recipients``, each in their own language.

    ``compose()`` returns ``(subject, body)`` and is called once per
    language, inside ``language_scope`` of it, so every ``_()`` it calls
    is in that language.  ``send(addresses, subject, body)`` delivers one
    group.  True when every group was sent.
    """
    groups = by_language(db, recipients)
    sent_all = bool(groups)
    for language, addresses in groups.items():
        with language_scope(language):
            subject, body = compose()
        sent_all = bool(send(addresses, subject, body)) and sent_all
    return sent_all
