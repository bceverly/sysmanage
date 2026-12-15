# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Brute-force limits around the login second factor.

* ``MfaPendingGuard``: five code checks per pending token, one success;
  at most three emailed codes per pending token, one a minute per token
  and per account.
* ``LoginSecurityValidator``: the lockout check works on the naive
  ``locked_at`` the database returns, an expired lockout restarts the count
  (so the account locks again), and the failed-login counter is one atomic
  UPDATE on a real database row.
* The password step of an MFA login no longer resets the counters: only a
  completed second factor does (tests/test_auth_mfa_limits.py).
"""

# pylint: disable=missing-function-docstring,redefined-outer-name

import time
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from argon2 import PasswordHasher
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.api import auth as auth_api
from backend.auth.auth_handler import decode_mfa_pending_token
from backend.persistence.models import User
from backend.security.login_security import LoginSecurityValidator
from backend.security import mfa_pending_guard as guard_module
from backend.security.mfa_pending_guard import (
    EMAIL_COOLDOWN_SECONDS,
    EMAIL_OK,
    EMAIL_SPENT,
    EMAIL_TOO_MANY,
    EMAIL_TOO_SOON,
    MAX_ATTEMPTS,
    MAX_EMAIL_REQUESTS,
    MfaPendingGuard,
)

LS = "backend.security.login_security"


class TestMfaPendingGuard:
    def test_five_attempts_then_dead(self):
        guard = MfaPendingGuard()
        expires = time.time() + 300
        assert [guard.begin_attempt("a", expires) for _ in range(MAX_ATTEMPTS)] == [
            True
        ] * MAX_ATTEMPTS
        assert guard.begin_attempt("a", expires) is False
        # Other tokens are independent.
        assert guard.begin_attempt("b", expires) is True

    def test_single_use(self):
        guard = MfaPendingGuard()
        expires = time.time() + 300
        assert guard.begin_attempt("a", expires) is True
        assert guard.mark_used("a") is True
        assert guard.mark_used("a") is False
        assert guard.begin_attempt("a", expires) is False

    def test_mark_used_needs_a_reserved_attempt(self):
        assert MfaPendingGuard().mark_used("never-seen") is False

    def test_expired_challenges_are_purged(self):
        guard = MfaPendingGuard()
        guard.begin_attempt("old", time.time() - 1)
        guard.begin_attempt("new", time.time() + 300)
        assert "old" not in guard._challenges  # pylint: disable=protected-access
        assert "new" in guard._challenges  # pylint: disable=protected-access


class _Clock:
    def __init__(self):
        self.now = time.time()

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    fake = _Clock()
    with patch.object(guard_module, "time", SimpleNamespace(time=fake)):
        yield fake


class TestEmailRequestLimits:
    def test_one_code_a_minute_per_token(self, clock):
        guard = MfaPendingGuard()
        expires = clock.now + 300
        assert guard.begin_email_request("a", "u", expires) == EMAIL_OK
        clock.now += EMAIL_COOLDOWN_SECONDS - 1
        assert guard.begin_email_request("a", "u", expires) == EMAIL_TOO_SOON
        clock.now += 1
        assert guard.begin_email_request("a", "u", expires) == EMAIL_OK

    def test_at_most_three_codes_per_token(self, clock):
        guard = MfaPendingGuard()
        expires = clock.now + 3600
        for _ in range(MAX_EMAIL_REQUESTS):
            assert guard.begin_email_request("a", "u", expires) == EMAIL_OK
            clock.now += EMAIL_COOLDOWN_SECONDS
        assert guard.begin_email_request("a", "u", expires) == EMAIL_TOO_MANY

    def test_the_wait_is_per_account_across_tokens(self, clock):
        guard = MfaPendingGuard()
        expires = clock.now + 300
        assert guard.begin_email_request("a", "u", expires) == EMAIL_OK
        assert guard.begin_email_request("b", "u", expires) == EMAIL_TOO_SOON
        assert guard.begin_email_request("c", "other", expires) == EMAIL_OK

    def test_a_spent_token_gets_no_code(self, clock):
        guard = MfaPendingGuard()
        expires = clock.now + 300
        guard.begin_attempt("a", expires)
        guard.mark_used("a")
        assert guard.begin_email_request("a", "u", expires) == EMAIL_SPENT
        for _ in range(MAX_ATTEMPTS):
            guard.begin_attempt("b", expires)
        assert guard.begin_email_request("b", "u", expires) == EMAIL_SPENT

    def test_a_code_does_not_use_up_a_guess(self, clock):
        guard = MfaPendingGuard()
        expires = clock.now + 300
        assert guard.begin_email_request("a", "u", expires) == EMAIL_OK
        assert [guard.begin_attempt("a", expires) for _ in range(MAX_ATTEMPTS)] == [
            True
        ] * MAX_ATTEMPTS

    def test_quiet_accounts_are_forgotten_and_reset_clears_all(self, clock):
        guard = MfaPendingGuard()
        guard.begin_email_request("a", "u", clock.now + 300)
        clock.now += EMAIL_COOLDOWN_SECONDS
        guard.begin_email_request("b", "v", clock.now + 300)
        assert "u" not in guard._last_email_by_user  # pylint: disable=protected-access
        guard.reset()
        assert not guard._last_email_by_user  # pylint: disable=protected-access


class TestLockoutExpiry:
    def _user(self, locked_minutes_ago, attempts=5):
        locked_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(
            minutes=locked_minutes_ago
        )
        return SimpleNamespace(
            userid="u@example.invalid",
            is_locked=True,
            locked_at=locked_at,  # naive, as the database returns it
            failed_login_attempts=attempts,
        )

    def test_a_naive_locked_at_is_compared_not_raised(self):
        with patch(f"{LS}.get_account_lockout_duration", return_value=15):
            assert LoginSecurityValidator().is_user_account_locked(self._user(5))
            assert not LoginSecurityValidator().is_user_account_locked(self._user(20))

    def test_an_expired_lock_restarts_the_count(self):
        user = self._user(20, attempts=7)
        session = MagicMock()
        with patch(f"{LS}.get_account_lockout_duration", return_value=15), patch(
            f"{LS}.get_max_failed_logins", return_value=5
        ):
            locked = LoginSecurityValidator().record_failed_login_for_user(
                user, session
            )
        assert locked is False
        assert user.failed_login_attempts == 1
        assert user.is_locked is False and user.locked_at is None


@pytest.fixture
def user_db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'users.db'}")
    User.metadata.create_all(engine, tables=[User.__table__])
    factory = sessionmaker(bind=engine, autoflush=False)
    with factory() as session:
        user = User(
            id=uuid.uuid4(),
            userid="atomic@example.invalid",
            active=True,
            hashed_password="x",
            is_locked=False,
            failed_login_attempts=0,
        )
        session.add(user)
        session.commit()
        user_id = user.id
    yield factory, user_id
    engine.dispose()


class TestAtomicFailedCount:
    def test_two_stale_copies_both_count(self, user_db):
        """Two requests load the user (count 0) before either writes.  With
        ``count += 1`` in Python the second write overwrote the first."""
        factory, user_id = user_db
        validator = LoginSecurityValidator()
        first, second = factory(), factory()
        try:
            user_a = first.get(User, user_id)
            user_b = second.get(User, user_id)
            with patch(f"{LS}.get_max_failed_logins", return_value=5):
                validator.record_failed_login_for_user(user_a, first)
                validator.record_failed_login_for_user(user_b, second)
            assert user_b.failed_login_attempts == 2
        finally:
            first.close()
            second.close()
        with factory() as session:
            assert session.get(User, user_id).failed_login_attempts == 2

    def test_the_limit_locks_the_row(self, user_db):
        factory, user_id = user_db
        validator = LoginSecurityValidator()
        with factory() as session, patch(f"{LS}.get_max_failed_logins", return_value=3):
            user = session.get(User, user_id)
            results = [
                validator.record_failed_login_for_user(user, session) for _ in range(3)
            ]
        assert results == [False, False, True]
        with factory() as session:
            row = session.get(User, user_id)
            assert row.is_locked and row.locked_at is not None
            assert row.failed_login_attempts == 3

    def test_an_expired_lock_is_reset_in_the_database(self, user_db):
        factory, user_id = user_db
        with factory() as session:
            row = session.get(User, user_id)
            row.is_locked = True
            row.failed_login_attempts = 9
            row.locked_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(
                hours=1
            )
            session.commit()
        with factory() as session, patch(
            f"{LS}.get_max_failed_logins", return_value=5
        ), patch(f"{LS}.get_account_lockout_duration", return_value=15):
            user = session.get(User, user_id)
            assert (
                LoginSecurityValidator().record_failed_login_for_user(user, session)
                is False
            )
        with factory() as session:
            row = session.get(User, user_id)
            assert row.failed_login_attempts == 1 and not row.is_locked


class TestPasswordStepKeepsCounters:
    def test_issuing_the_challenge_resets_nothing(self):
        """Resetting here let an attacker with the password guess codes
        forever by logging in again between guesses."""
        hasher = PasswordHasher()
        user = SimpleNamespace(
            id=uuid.uuid4(),
            userid="mfa@example.invalid",
            active=True,
            hashed_password=hasher.hash("Correct-Horse-1"),
            external_idp_provider_id=None,
            failed_login_attempts=3,
        )
        login_data = SimpleNamespace(userid=user.userid, password="Correct-Horse-1")
        security = MagicMock()
        security.is_user_account_locked.return_value = False
        with patch.object(auth_api, "login_security", security), patch.object(
            auth_api.mfa_service, "get_enrollment", return_value=object()
        ), patch.object(auth_api, "_log_login_attempt"):
            out = auth_api._authenticate_db_user(  # pylint: disable=protected-access
                user,
                login_data,
                MagicMock(),
                {},
                "192.0.2.1",
                "pytest",
                MagicMock(),
                3600,
                False,
            )
        assert out["mfa_required"] is True
        assert decode_mfa_pending_token(out["pending_token"])["jti"]
        security.reset_failed_login_attempts.assert_not_called()
        security.record_successful_login.assert_not_called()
        assert user.failed_login_attempts == 3
