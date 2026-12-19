# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Emailed link tokens are stored as a keyed digest (PBKDF2-HMAC-SHA256 with
a key derived from the JWT secret), and a link stored by 3.16.1.14 as a plain
SHA-256 still works until it expires (2026-12-18)."""

import hashlib
from datetime import datetime, timedelta, timezone

from backend.api import password_reset
from backend.persistence import models
from backend.security import link_tokens
from backend.services import invitation_service as svc


def _legacy(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def test_the_stored_form_is_keyed_and_deterministic():
    stored = link_tokens.digest("tok", secret="one")
    assert stored.startswith(link_tokens.PREFIX) and len(stored) == 67
    assert stored == link_tokens.digest("tok", secret="one")
    assert stored != link_tokens.digest("tok", secret="two")
    assert stored != link_tokens.digest("tok2", secret="one")
    assert _legacy("tok") not in stored


def test_both_stored_forms_are_digests():
    assert link_tokens.is_digest(link_tokens.digest("tok"))
    assert link_tokens.is_digest(_legacy("tok"))
    assert not link_tokens.is_digest("v2$short")
    assert not link_tokens.is_digest("a-clear-uuid-token")


def test_a_new_token_is_stored_keyed():
    plaintext, stored = link_tokens.new_token()
    assert stored == link_tokens.digest(plaintext) and plaintext not in stored
    assert link_tokens.lookup_forms(plaintext) == [stored, _legacy(plaintext)]


def test_a_legacy_invitation_link_still_works(db_session):
    inv = svc.create_invitation(db_session, email="old@example.com", invited_by="a")
    inv.token = _legacy("old-link")
    db_session.commit()
    assert svc.get_valid_invitation(db_session, "old-link").id == inv.id
    assert svc.get_valid_invitation(db_session, "other-link") is None


def test_a_keyed_invitation_link_works(db_session):
    inv = svc.create_invitation(db_session, email="new@example.com", invited_by="a")
    db_session.commit()
    assert svc.get_valid_invitation(db_session, inv.plain_token).id == inv.id


def test_a_legacy_reset_link_still_works(db_session):
    user = models.User(userid="r@example.com", active=True)
    db_session.add(user)
    db_session.flush()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    db_session.add(
        models.PasswordResetToken(
            user_id=user.id, token=_legacy("old-reset"), created_at=now,
            expires_at=now + timedelta(hours=1), used_at=None,
        )
    )  # fmt: skip
    db_session.commit()
    assert password_reset.get_valid_reset_token("old-reset", db_session) is not None
    assert password_reset.get_valid_reset_token("old-resex", db_session) is None
    fresh = password_reset.create_password_reset_token(user.id, db_session)
    row = password_reset.get_valid_reset_token(fresh, db_session)
    assert row is not None and row.token.startswith(link_tokens.PREFIX)
