# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""TOTP replay protection (RFC 6238 section 5.2).

A TOTP code may be accepted once only: ``user_mfa_enrollment.last_totp_step``
remembers the time step of the last accepted code and is moved forward with a
conditional UPDATE, so neither a second request with the same code (one after
the other, or two racing with the same stale read) nor an older code after a
newer one gets in.  These run against a real SQLite file database so the
conditional UPDATE is the real thing, with two sessions for the race.
"""

# pylint: disable=missing-function-docstring,redefined-outer-name

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pyotp
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.persistence.models import (
    MfaEmailChallenge,
    MfaSettings,
    User,
    UserMfaEnrollment,
    UserPasskeyPreference,
)
from backend.services import mfa_service

SETTINGS = SimpleNamespace(totp_digits=6, totp_period_seconds=30)
NOW = 1_800_000_015.0  # middle of a 30-second step
STEP = int(NOW // 30)


@pytest.fixture(autouse=True)
def _mfa_test_config():
    """mfa_crypto derives its key from the config; no /etc/sysmanage.yaml here."""
    test_config = {"security": {"jwt_secret": "test_jwt_secret_key_for_replay_32b"}}
    with patch("backend.config.config.get_config", return_value=test_config):
        yield


@pytest.fixture
def db(tmp_path):
    """A file SQLite database with just the tables these tests touch."""
    engine = create_engine(f"sqlite:///{tmp_path / 'mfa.db'}")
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
    factory = sessionmaker(bind=engine, autoflush=False)
    yield SimpleNamespace(engine=engine, factory=factory)
    engine.dispose()


def _enroll(db, secret):
    """Insert a user + enrollment; return the enrollment id."""
    session = db.factory()
    try:
        user = User(
            id=uuid.uuid4(),
            userid=f"{uuid.uuid4().hex}@example.invalid",
            active=True,
            hashed_password="x",
            is_locked=False,
            failed_login_attempts=0,
        )
        session.add(user)
        session.flush()
        enrollment = UserMfaEnrollment(
            user_id=user.id,
            totp_secret_encrypted=mfa_service.encrypt_secret(secret),
            backup_codes_hashed=[],
            enrolled_at=datetime.now(timezone.utc).replace(tzinfo=None),
        )
        session.add(enrollment)
        session.commit()
        return enrollment.id
    finally:
        session.close()


def _code(secret, step):
    return pyotp.TOTP(secret).generate_otp(step)


def _verify(session, enrollment_id, code, now=NOW):
    enrollment = session.get(UserMfaEnrollment, enrollment_id)
    with patch("backend.services.mfa_service.time.time", return_value=now):
        return mfa_service.verify_and_claim_totp(session, enrollment, code, SETTINGS)


class TestMatchTotpStep:
    def test_the_current_code_matches_the_current_step(self):
        secret = pyotp.random_base32()
        assert (
            mfa_service.match_totp_step(secret, _code(secret, STEP), SETTINGS, NOW)
            == STEP
        )

    def test_one_step_either_side_is_accepted_for_clock_skew(self):
        secret = pyotp.random_base32()
        for step in (STEP - 1, STEP + 1):
            assert (
                mfa_service.match_totp_step(secret, _code(secret, step), SETTINGS, NOW)
                == step
            )

    def test_two_steps_away_is_refused(self):
        secret = pyotp.random_base32()
        for step in (STEP - 2, STEP + 2):
            code = _code(secret, step)
            # Skip the (one in a million) collision with a code in the window.
            window = {_code(secret, s) for s in range(STEP - 1, STEP + 2)}
            if code not in window:
                assert mfa_service.match_totp_step(secret, code, SETTINGS, NOW) is None

    @pytest.mark.parametrize("code", ["", "   ", "abcdef", None])
    def test_garbage_is_refused(self, code):
        assert mfa_service.match_totp_step("JBSWY3DPEHPK3PXP", code, SETTINGS) is None

    def test_it_agrees_with_pyotp_for_the_current_time(self):
        secret = pyotp.random_base32()
        totp = pyotp.TOTP(secret)
        assert mfa_service.verify_totp(secret, totp.now(), SETTINGS) is True


class TestReplay:
    def test_the_same_code_is_refused_the_second_time(self, db):
        secret = pyotp.random_base32()
        enrollment_id = _enroll(db, secret)
        code = _code(secret, STEP)
        with db.factory() as session:
            assert _verify(session, enrollment_id, code) is True
            session.commit()
        with db.factory() as session:
            assert _verify(session, enrollment_id, code) is False
            assert session.get(UserMfaEnrollment, enrollment_id).last_totp_step == STEP

    def test_the_same_code_is_refused_within_one_session_too(self, db):
        secret = pyotp.random_base32()
        enrollment_id = _enroll(db, secret)
        code = _code(secret, STEP)
        with db.factory() as session:
            assert _verify(session, enrollment_id, code) is True
            assert _verify(session, enrollment_id, code) is False

    def test_an_older_code_is_refused_after_a_newer_one(self, db):
        secret = pyotp.random_base32()
        enrollment_id = _enroll(db, secret)
        with db.factory() as session:
            assert _verify(session, enrollment_id, _code(secret, STEP + 1)) is True
            session.commit()
        with db.factory() as session:
            # Still inside the drift window, but older than the one used.
            assert _verify(session, enrollment_id, _code(secret, STEP)) is False

    def test_the_next_code_works_after_one_was_used(self, db):
        secret = pyotp.random_base32()
        enrollment_id = _enroll(db, secret)
        with db.factory() as session:
            assert _verify(session, enrollment_id, _code(secret, STEP)) is True
            session.commit()
        with db.factory() as session:
            later = NOW + 30
            assert (
                _verify(session, enrollment_id, _code(secret, STEP + 1), now=later)
                is True
            )
            session.commit()
            assert (
                session.get(UserMfaEnrollment, enrollment_id).last_totp_step == STEP + 1
            )

    def test_two_requests_with_the_same_stale_read_only_one_wins(self, db):
        """The race: both requests load the row before either writes, so
        both see last_totp_step NULL.  The conditional UPDATE decides."""
        secret = pyotp.random_base32()
        enrollment_id = _enroll(db, secret)
        code = _code(secret, STEP)
        first, second = db.factory(), db.factory()
        try:
            row_a = first.get(UserMfaEnrollment, enrollment_id)
            row_b = second.get(UserMfaEnrollment, enrollment_id)
            assert row_a.last_totp_step is None and row_b.last_totp_step is None
            with patch("backend.services.mfa_service.time.time", return_value=NOW):
                assert mfa_service.verify_and_claim_totp(first, row_a, code, SETTINGS)
                first.commit()
                # row_b still says NULL: only the database knows better.
                assert row_b.last_totp_step is None
                assert (
                    mfa_service.verify_and_claim_totp(second, row_b, code, SETTINGS)
                    is False
                )
        finally:
            first.close()
            second.close()

    def test_a_rolled_back_login_does_not_burn_the_code(self, db):
        secret = pyotp.random_base32()
        enrollment_id = _enroll(db, secret)
        code = _code(secret, STEP)
        with db.factory() as session:
            assert _verify(session, enrollment_id, code) is True
            session.rollback()
        with db.factory() as session:
            assert _verify(session, enrollment_id, code) is True

    def test_a_wrong_code_does_not_move_the_step(self, db):
        secret = pyotp.random_base32()
        enrollment_id = _enroll(db, secret)
        good = _code(secret, STEP)
        wrong = "000000" if good != "000000" else "111111"
        with db.factory() as session:
            assert _verify(session, enrollment_id, wrong) is False
            session.commit()
            assert session.get(UserMfaEnrollment, enrollment_id).last_totp_step is None


class TestVerifyUserCode:
    """The login path: TOTP once only; backup codes + email OTP unchanged."""

    def _user_id(self, db, enrollment_id):
        with db.factory() as session:
            return session.get(UserMfaEnrollment, enrollment_id).user_id

    def test_totp_is_accepted_once_then_refused(self, db):
        secret = pyotp.random_base32()
        enrollment_id = _enroll(db, secret)
        user_id = self._user_id(db, enrollment_id)
        code = pyotp.TOTP(secret).now()
        with db.factory() as session:
            assert mfa_service.verify_user_code(session, user_id, code) == (
                True,
                "totp",
            )
            session.commit()
        with db.factory() as session:
            assert mfa_service.verify_user_code(session, user_id, code) == (
                False,
                None,
            )

    def test_backup_codes_still_work_and_are_single_use(self, db):
        secret = pyotp.random_base32()
        enrollment_id = _enroll(db, secret)
        user_id = self._user_id(db, enrollment_id)
        codes = mfa_service.generate_backup_codes(2)
        with db.factory() as session:
            row = session.get(UserMfaEnrollment, enrollment_id)
            row.backup_codes_hashed = mfa_service.hash_backup_codes(codes)
            session.commit()
        with db.factory() as session:
            assert mfa_service.verify_user_code(session, user_id, codes[0]) == (
                True,
                "backup_code",
            )
            session.commit()
        with db.factory() as session:
            assert mfa_service.verify_user_code(session, user_id, codes[0]) == (
                False,
                None,
            )
            assert mfa_service.verify_user_code(session, user_id, codes[1]) == (
                True,
                "backup_code",
            )
