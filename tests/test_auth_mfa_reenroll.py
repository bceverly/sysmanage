# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Replacing a confirmed second factor needs the account password.

``enroll/start`` used to overwrite the TOTP secret and wipe the backup codes
with nothing but a session, so a stolen session could swap the user's
second factor for its own.  Now:

* a first enrollment (no row, or a row never confirmed with a code) is
  unchanged: no password;
* replacing a confirmed enrollment needs the current password at
  ``enroll/start`` and again at ``enroll/complete``;
* a wrong password counts like a wrong password at login: per IP and toward
  the account lockout;
* the new secret waits as pending: the old secret and backup codes keep
  working until a code from the new secret is confirmed.

Real SQLite database, real ``mfa_service`` (TOTP maths and at-rest
encryption), real argon2, real ``LoginSecurityValidator``; only the audit
log is faked.
"""

# pylint: disable=missing-function-docstring,redefined-outer-name

import uuid
from types import SimpleNamespace
from unittest.mock import patch

import pyotp
import pytest
from argon2 import PasswordHasher
from fastapi import HTTPException, Response
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.api import auth_mfa as mfa
from backend.persistence.models import (
    MfaEmailChallenge,
    MfaSettings,
    User,
    UserMfaEnrollment,
    UserPasskeyPreference,
)
from backend.security.login_security import LoginSecurityValidator
from backend.services import mfa_service

MOD = "backend.api.auth_mfa"
PASSWORD = "Correct-Horse-Battery-1"
NOW = 1_800_000_015.0  # middle of a 30-second step
STEP = int(NOW // 30)
IP = "192.0.2.44"


@pytest.fixture(autouse=True)
def _environment():
    """At-rest key from a test config, a fixed clock, no audit table."""
    test_config = {"security": {"jwt_secret": "test_jwt_secret_key_for_reenroll"}}
    with patch("backend.config.config.get_config", return_value=test_config), patch(
        "backend.services.mfa_service.time.time", return_value=NOW
    ), patch(f"{MOD}.AuditService.log") as audit:
        yield audit


@pytest.fixture
def security():
    """A fresh validator (per-IP state is in-process); lockout after 3."""
    validator = LoginSecurityValidator()
    with patch(f"{MOD}.login_security", validator), patch(
        "backend.security.login_security.get_max_failed_logins", return_value=3
    ), patch(
        "backend.security.login_security.get_account_lockout_duration",
        return_value=15,
    ):
        yield validator


@pytest.fixture
def db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'reenroll.db'}")
    User.metadata.create_all(
        engine,
        tables=[
            User.__table__,
            UserMfaEnrollment.__table__,
            MfaSettings.__table__,
            MfaEmailChallenge.__table__,
            UserPasskeyPreference.__table__,
        ],
    )
    session = sessionmaker(bind=engine, autoflush=False)()
    user = User(
        id=uuid.uuid4(),
        userid="reenroll@example.invalid",
        active=True,
        hashed_password=PasswordHasher().hash(PASSWORD),
        is_locked=False,
        failed_login_attempts=0,
    )
    session.add(user)
    session.commit()
    yield session
    session.close()
    engine.dispose()


def _request(ip=IP):
    return SimpleNamespace(
        client=SimpleNamespace(host=ip), headers={"user-agent": "pytest"}
    )


def _user(db):
    return db.query(User).one()


def _enrollment(db):
    return mfa_service.get_enrollment(db, _user(db).id)


def _code(secret, step=STEP):
    return pyotp.TOTP(secret).generate_otp(step)


def _start(db, password=None):
    body = mfa.EnrollStartRequest(password=password)
    return mfa.enroll_start(_request(), body, db=db, current_user=_user(db).userid)


def _complete(db, code, password=None):
    return mfa.enroll_complete(
        mfa.EnrollCompleteRequest(code=code, password=password),
        _request(),
        Response(),
        db=db,
        current_user=_user(db).userid,
    )


def _status(fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except HTTPException as exc:
        return exc.status_code
    return 200


@pytest.fixture
def enrolled(db, security):  # pylint: disable=unused-argument
    """A confirmed enrollment: start + complete with a first code a step
    ago, so the current step is still free for the next code."""
    secret = mfa.enroll_start(_request(), None, db=db, current_user=_user(db).userid)
    backup = _complete(db, _code(secret.secret, STEP - 1)).backup_codes
    return SimpleNamespace(secret=secret.secret, backup=backup)


class TestFirstEnrollmentUnchanged:
    def test_no_password_and_no_body_is_enough(self, db, security):
        out = mfa.enroll_start(_request(), None, db=db, current_user=_user(db).userid)
        row = _enrollment(db)
        assert row.confirmed_at is None and row.pending_totp_secret_encrypted is None
        assert mfa_service.decrypt_secret(row.totp_secret_encrypted) == out.secret
        done = _complete(db, _code(out.secret))
        assert len(done.backup_codes) == 10
        assert _enrollment(db).confirmed_at is not None
        assert _user(db).failed_login_attempts == 0
        assert not security.failed_attempts

    def test_an_abandoned_first_start_can_be_restarted_without_a_password(self, db):
        _start(db)
        second = _start(db)
        row = _enrollment(db)
        assert mfa_service.decrypt_secret(row.totp_secret_encrypted) == second.secret
        assert row.pending_totp_secret_encrypted is None


class TestReenrollNeedsThePassword:
    def test_without_a_password_it_is_refused_and_nothing_changes(self, db, enrolled):
        before = _enrollment(db).totp_secret_encrypted
        assert _status(_start, db) == 401
        row = _enrollment(db)
        assert row.totp_secret_encrypted == before
        assert row.pending_totp_secret_encrypted is None
        assert row.remaining_backup_codes() == len(enrolled.backup)
        # Nothing was guessed, so nothing counts.
        assert _user(db).failed_login_attempts == 0

    def test_a_wrong_password_is_refused_and_counts(self, db, enrolled, security):
        before = _enrollment(db).totp_secret_encrypted
        assert _status(_start, db, "wrong") == 401
        assert _user(db).failed_login_attempts == 1
        assert len(security.failed_attempts[IP]) == 1
        row = _enrollment(db)
        assert row.totp_secret_encrypted == before
        assert row.pending_totp_secret_encrypted is None
        assert row.remaining_backup_codes() == len(enrolled.backup)

    def test_wrong_passwords_lock_the_account(self, db, enrolled):
        assert [_status(_start, db, "wrong") for _ in range(3)] == [401, 401, 423]
        assert _user(db).is_locked
        # Locked: even the right password is refused now.
        assert _status(_start, db, PASSWORD) == 423
        assert _enrollment(db).pending_totp_secret_encrypted is None

    def test_a_wrong_password_at_complete_counts_too(self, db, enrolled):
        new = _start(db, PASSWORD)
        assert _status(_complete, db, _code(new.secret), "wrong") == 401
        assert _status(_complete, db, _code(new.secret)) == 401
        assert _user(db).failed_login_attempts == 1
        row = _enrollment(db)
        assert mfa_service.decrypt_secret(row.totp_secret_encrypted) == enrolled.secret

    def test_complete_with_nothing_pending_is_refused(self, db, enrolled):
        # Not a way to swap the backup codes with a live code.
        assert _status(_complete, db, _code(enrolled.secret), PASSWORD) == 400
        assert _enrollment(db).remaining_backup_codes() == len(enrolled.backup)


class TestOldFactorKeepsWorking:
    def test_until_the_new_one_is_confirmed(self, db, enrolled):
        new = _start(db, PASSWORD)
        row = _enrollment(db)
        assert mfa_service.decrypt_secret(row.pending_totp_secret_encrypted) == (
            new.secret
        )
        # The old authenticator and the old backup codes still log in...
        assert mfa_service.verify_user_code(
            db, row.user_id, _code(enrolled.secret)
        ) == (
            True,
            "totp",
        )
        assert mfa_service.verify_user_code(db, row.user_id, enrolled.backup[0]) == (
            True,
            "backup_code",
        )
        # ...and the new one does not, yet.
        assert mfa_service.verify_user_code(
            db, row.user_id, _code(new.secret, STEP + 1)
        ) == (False, None)
        db.commit()

        # A wrong code from the new secret changes nothing.
        assert _status(_complete, db, "000000", PASSWORD) == 400
        assert _enrollment(db).pending_totp_secret_encrypted is not None

        done = _complete(db, _code(new.secret), PASSWORD)
        row = _enrollment(db)
        assert mfa_service.decrypt_secret(row.totp_secret_encrypted) == new.secret
        assert row.pending_totp_secret_encrypted is None
        assert len(done.backup_codes) == 10
        # The old factor is gone, the confirming code cannot be replayed,
        # the next new code works.
        uid = row.user_id
        assert mfa_service.verify_user_code(db, uid, enrolled.backup[1]) == (
            False,
            None,
        )
        assert mfa_service.verify_user_code(
            db, uid, _code(enrolled.secret, STEP + 1)
        ) == (False, None)
        assert mfa_service.verify_user_code(db, uid, _code(new.secret)) == (
            False,
            None,
        )
        assert mfa_service.verify_user_code(db, uid, _code(new.secret, STEP + 1)) == (
            True,
            "totp",
        )

    def test_a_second_start_replaces_only_the_pending_secret(self, db, enrolled):
        first = _start(db, PASSWORD)
        second = _start(db, PASSWORD)
        row = _enrollment(db)
        assert mfa_service.decrypt_secret(row.totp_secret_encrypted) == enrolled.secret
        assert mfa_service.decrypt_secret(row.pending_totp_secret_encrypted) == (
            second.secret
        )
        assert _status(_complete, db, _code(first.secret), PASSWORD) == 400


class TestDisableCountsTowardLockout:
    def test_a_wrong_password_counts_and_keeps_the_enrollment(
        self, db, enrolled, security
    ):  # pylint: disable=unused-argument
        def disable(password):
            return mfa.mfa_disable(
                mfa.DisableRequest(password=password),
                _request(),
                Response(),
                db=db,
                current_user=_user(db).userid,
            )

        assert _status(disable, "wrong") == 401
        assert _user(db).failed_login_attempts == 1
        assert len(security.failed_attempts[IP]) == 1
        assert _enrollment(db) is not None
        assert _status(disable, PASSWORD) == 200
        assert _enrollment(db) is None
