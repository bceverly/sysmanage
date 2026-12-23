# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""passkey_backup_codes: the codes issued with a user's first passkey, where
they are kept, that they work at the code step, and the audit entry and
email when a user the phishing-resistant requirement covers uses one."""

# pylint: disable=missing-function-docstring,redefined-outer-name,unused-import

from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import polib
import pytest

from backend import i18n
from backend.services import mfa_service
from backend.services import passkey_backup_codes as pbc
from backend.services import passkey_policy as pp
from tests.test_passkey_policy import (  # noqa: F401  (the db fixture)
    _enroll,
    _passkey,
    _require,
    _user,
    db,
)


def test_first_passkey_without_an_app_gets_a_set_on_the_preference_row(db):
    user = _user(db)
    _passkey(db, user)
    codes = pbc.issue_if_none(db, user)
    db.commit()
    assert len(codes) == 10
    assert pbc.remaining(db, user.id) == 10
    row = pp.ensure_preference_row(db, user.id)
    assert len(row.backup_codes_hashed) == 10
    # Never twice while codes are left.
    assert pbc.issue_if_none(db, user) is None


def test_the_settings_count_is_used(db):
    user = _user(db)
    mfa_service.get_settings(db).backup_code_count = 4
    db.commit()
    assert len(pbc.issue_if_none(db, user)) == 4


def test_an_app_user_keeps_the_apps_codes(db):
    user = _user(db)
    _enroll(db, user)  # one code left
    assert pbc.issue_if_none(db, user) is None
    enrollment = mfa_service.get_enrollment(db, user.id)
    enrollment.backup_codes_hashed = []
    db.commit()
    # Used up: the new set goes beside the authenticator app.
    codes = pbc.issue_if_none(db, user)
    db.commit()
    assert len(mfa_service.get_enrollment(db, user.id).backup_codes_hashed) == 10
    assert pp.ensure_preference_row(db, user.id).backup_codes_hashed is None
    assert mfa_service.verify_user_code(db, user.id, codes[0])[1] == "backup_code"


def test_an_unconfirmed_app_is_not_where_codes_go(db):
    user = _user(db)
    _enroll(db, user)
    enrollment = mfa_service.get_enrollment(db, user.id)
    enrollment.backup_codes_hashed = []
    enrollment.confirmed_at = None
    db.commit()
    pbc.issue_if_none(db, user)
    db.commit()
    assert len(pp.ensure_preference_row(db, user.id).backup_codes_hashed) == 10


def test_a_passkey_code_works_once_at_the_code_step(db):
    user = _user(db)
    _passkey(db, user)
    codes = pbc.issue_if_none(db, user)
    db.commit()
    assert mfa_service.verify_user_code(
        db, user.id, codes[0].lower(), allowed={"backup_code"}
    ) == (True, "backup_code")
    db.commit()
    assert mfa_service.verify_user_code(
        db, user.id, codes[0], allowed={"backup_code"}
    ) == (False, None)
    assert pbc.remaining(db, user.id) == 9
    # Not a TOTP code, and nothing when backup codes are not allowed.
    assert mfa_service.verify_user_code(db, user.id, codes[1], allowed={"totp"}) == (
        False,
        None,
    )


def test_regenerate_replaces_the_set_and_clear_drops_it(db):
    user = _user(db)
    old = pbc.issue_if_none(db, user)
    new = pbc.regenerate(db, user)
    db.commit()
    assert set(old).isdisjoint(new)
    assert mfa_service.verify_user_code(db, user.id, old[0]) == (False, None)
    pbc.clear(db, user.id)
    db.commit()
    assert pbc.remaining(db, user.id) == 0
    pbc.clear(db, _user(db).id)  # no row: nothing to do


def test_covered_users_have_no_emailed_code_even_in_grace(db):
    user = _user(db)
    _enroll(db, user)
    _require(db, since=datetime.utcnow())
    settings = mfa_service.get_settings(db)
    assert pp.code_methods_allowed(db, settings, user) == {"totp", "backup_code"}
    assert "email_otp" in pp.code_methods_allowed(db, settings, _user(db, admin=False))


def test_a_use_by_a_covered_user_is_audited_and_emailed(db):
    owner = _user(db, admin=True)
    other_admin = _user(db, admin=True)
    _passkey(db, owner)
    pbc.issue_if_none(db, owner)
    db.commit()
    _require(db, scope="admins")
    sent = []
    with patch.object(pbc.AuditService, "log") as audit:
        count = pbc.note_use(
            db, owner, "sign-in", email_send_fn=lambda **kw: sent.append(kw) or True
        )
    assert count == 2
    assert [kw["to_addresses"] for kw in sent] == [[owner.userid], [other_admin.userid]]
    assert owner.userid in sent[0]["body"] and "10" in sent[0]["body"]
    details = audit.call_args.kwargs["details"]
    assert details == {"action": "sign-in", "backup_codes_left": 10}


def test_a_use_outside_the_requirement_is_not_announced(db):
    user = _user(db, admin=False)
    _require(db, scope="admins")
    with patch.object(pbc.AuditService, "log") as audit:
        assert pbc.note_use(db, user, "sign-in", email_send_fn=lambda **_kw: True) == 0
    audit.assert_not_called()


def test_the_alert_never_raises(db):
    def _boom(**_kw):
        raise OSError("smtp down")

    user = _user(db)
    _require(db, scope="everyone")
    with patch.object(pbc.AuditService, "log"):
        assert pbc.note_use(db, user, "sign-in", email_send_fn=_boom) == 0


@pytest.fixture
def compiled_catalogs(tmp_path, monkeypatch):
    """The .mo catalogs are build output (not in the repository): compile the
    shipped .po files into a temporary directory, as the other translation
    tests do, so this passes on a fresh checkout (CI), not only where a
    developer ran `make i18n-compile-backend`."""
    source = Path(i18n.__file__).resolve().parent / "locales"
    for po_path in source.glob("*/LC_MESSAGES/messages.po"):
        target = tmp_path / po_path.parent.relative_to(source)
        target.mkdir(parents=True)
        polib.pofile(str(po_path)).save_as_mofile(str(target / "messages.mo"))
    monkeypatch.setattr(i18n, "_locale_dir", lambda: str(tmp_path))
    monkeypatch.setattr(i18n, "TRANSLATIONS", {})


def test_the_message_is_translated_with_its_numbers(compiled_catalogs):
    subject, body = pbc.use_message("u@example.com", 3, "de")
    assert "Backup-Code" in subject
    assert "u@example.com" in body and "3" in body
