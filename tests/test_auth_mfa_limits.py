# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Guess limits on the login second factor (POST /api/auth/mfa/verify).

Someone who has the password must not be able to brute-force the 6-digit
code.  So:

* a wrong code counts exactly like a wrong password: the per-IP counter
  (rate limit + block) and the per-account lockout in the database;
* a locked account or a blocked address is refused before any code is
  checked, with the same status codes as the password login;
* one pending token allows at most five code checks and mints one session;
* the emailed code (POST /api/auth/mfa/email/request) can be asked for at
  most three times per pending token and once a minute per token and per
  account, so the password alone cannot flood the user's inbox.

The real ``LoginSecurityValidator`` and the real pending-token guard are used;
only ``mfa_service`` (the code check itself) and the database are faked.
"""

# pylint: disable=missing-function-docstring,redefined-outer-name

import time
import uuid
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException, Response

from backend.api import auth_mfa as mfa
from backend.auth import auth_handler
from backend.security.login_security import LoginSecurityValidator
from backend.security.mfa_pending_guard import (
    EMAIL_COOLDOWN_SECONDS,
    MAX_ATTEMPTS,
    MAX_EMAIL_REQUESTS,
    mfa_pending_guard,
)

MOD = "backend.api.auth_mfa"
GOOD = "123456"
BAD = "000000"


class _Query:
    def __init__(self, row):
        self._row = row

    def filter(self, *_a, **_k):
        return self

    def first(self):
        return self._row


class _Session:
    def __init__(self, user):
        self.user = user
        self.commits = 0
        self.rollbacks = 0

    def query(self, _model):
        return _Query(self.user)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def add(self, _row):
        pass


def _user(userid="mfa-user@example.invalid"):
    return SimpleNamespace(
        id=uuid.uuid4(),
        userid=userid,
        active=True,
        is_locked=False,
        failed_login_attempts=0,
        locked_at=None,
        last_access=None,
    )


@pytest.fixture
def security():
    """A fresh validator (its per-IP state is in-process) with a lockout
    after 5 failed logins for 15 minutes."""
    validator = LoginSecurityValidator()
    with patch(f"{MOD}.login_security", validator), patch(
        "backend.security.login_security.get_max_failed_logins", return_value=5
    ), patch(
        "backend.security.login_security.get_account_lockout_duration",
        return_value=15,
    ):
        yield validator


@pytest.fixture(autouse=True)
def _isolated():
    """Fresh guard; the code check, audit, and token minting faked."""
    mfa_pending_guard.reset()
    with patch(
        f"{MOD}.mfa_service.verify_user_code",
        side_effect=lambda db, uid, code, **_kw: (
            code == GOOD,
            "totp" if code == GOOD else None,
        ),
    ), patch(
        f"{MOD}.passkey_policy.code_methods_allowed",
        return_value={"totp", "backup_code", "email_otp"},
    ), patch(
        f"{MOD}.AuditService.log"
    ), patch(
        f"{MOD}.sign_session", return_value=("jwt", "refresh")
    ), patch(
        "backend.api.auth._default_tenant_id_for_user", return_value=None
    ):
        yield
    mfa_pending_guard.reset()


def _token(user):
    return auth_handler.sign_mfa_pending_token(user.userid)


def _verify(db, token, code, ip="192.0.2.10"):
    request = SimpleNamespace(
        client=SimpleNamespace(host=ip), headers={"user-agent": "pytest"}
    )
    return mfa.mfa_verify(
        mfa.VerifyRequest(pending_token=token, code=code), Response(), request, db=db
    )


def _status(db, token, code, ip="192.0.2.10"):
    try:
        _verify(db, token, code, ip)
    except HTTPException as exc:
        return exc.status_code
    return 200


class TestPendingToken:
    def test_every_pending_token_has_its_own_jti(self):
        first = auth_handler.decode_mfa_pending_token(_token(_user()))
        second = auth_handler.decode_mfa_pending_token(_token(_user()))
        assert first["jti"] and second["jti"] and first["jti"] != second["jti"]

    def test_a_token_without_a_jti_is_refused(self, security):
        # Signed before this change (or forged without one): no way to
        # count its guesses, so it is treated as expired.
        user = _user()
        legacy = auth_handler.jwt.encode(
            {
                "user_id": user.userid,
                "expires": time.time() + 300,
                "mfa_pending": True,
            },
            auth_handler.JWT_SECRET,
            algorithm=auth_handler.JWT_ALGORITHM,
        )
        assert _status(_Session(user), legacy, GOOD) == 401

    def test_a_pending_token_dies_after_five_wrong_codes(self, security):
        user = _user()
        db = _Session(user)
        token = _token(user)
        with patch(
            "backend.security.login_security.get_max_failed_logins", return_value=100
        ):
            # Different addresses so the per-IP limit stays out of the way.
            statuses = [
                _status(db, token, BAD, ip=f"192.0.2.{i}") for i in range(MAX_ATTEMPTS)
            ]
            assert statuses == [401] * MAX_ATTEMPTS
            # Even the right code is refused now: log in again.
            assert _status(db, token, GOOD, ip="192.0.2.99") == 401
            assert user.failed_login_attempts == MAX_ATTEMPTS
            # A fresh login gets a fresh token that works.
            assert _status(db, _token(user), GOOD, ip="192.0.2.98") == 200

    def test_a_pending_token_cannot_be_used_again_after_success(self, security):
        user = _user()
        db = _Session(user)
        token = _token(user)
        assert _status(db, token, GOOD) == 200
        assert _status(db, token, GOOD) == 401

    def test_of_two_racing_correct_codes_only_one_logs_in(self, security):
        """Both reserved an attempt and both codes checked out (say a TOTP
        code and a backup code); the second may not mint a session."""
        user = _user()
        db = _Session(user)
        token = _token(user)
        jti = auth_handler.decode_mfa_pending_token(token)["jti"]
        assert mfa_pending_guard.mark_used(jti) is False  # unknown jti
        mfa_pending_guard.begin_attempt(jti, time.time() + 300)
        mfa_pending_guard.mark_used(jti)  # the other request won
        assert _status(db, token, GOOD) == 401


class TestCountsLikeAWrongPassword:
    def test_wrong_codes_lock_the_account_on_the_fifth(self, security):
        user = _user()
        db = _Session(user)
        # One login per guess, as an attacker with the password would do,
        # each from its own address.
        statuses = [
            _status(db, _token(user), BAD, ip=f"198.51.100.{i}") for i in range(5)
        ]
        assert statuses == [401, 401, 401, 401, 423]
        assert user.is_locked is True and user.locked_at is not None
        # Locked: even the right code is refused, with the password path's 423.
        assert _status(db, _token(user), GOOD, ip="198.51.100.50") == 423

    def test_the_lock_expires_and_a_right_code_then_resets_the_counter(self, security):
        user = _user()
        db = _Session(user)
        for i in range(5):
            _status(db, _token(user), BAD, ip=f"198.51.100.{i}")
        assert user.is_locked
        with patch(
            "backend.security.login_security.get_account_lockout_duration",
            return_value=0,
        ):
            assert _status(db, _token(user), GOOD, ip="198.51.100.60") == 200
        assert user.failed_login_attempts == 0 and user.is_locked is False
        assert user.last_access is not None

    def test_after_an_expired_lock_the_count_starts_again_and_relocks(self, security):
        user = _user()
        db = _Session(user)
        for i in range(5):
            _status(db, _token(user), BAD, ip=f"198.51.100.{i}")
        with patch(
            "backend.security.login_security.get_account_lockout_duration",
            return_value=0,
        ):
            statuses = [
                _status(db, _token(user), BAD, ip=f"198.51.100.{100 + i}")
                for i in range(5)
            ]
        # Before the fix the stale counter stayed above the limit with
        # is_locked set, so the account never locked again.
        assert statuses == [401, 401, 401, 401, 423]

    def test_wrong_codes_from_one_address_get_it_rate_limited(self, security):
        db_by_user = [_Session(_user(f"u{i}@example.invalid")) for i in range(6)]
        # Five wrong codes from one address, spread over accounts so no
        # account locks: the sixth request is refused before any check.
        for db in db_by_user[:5]:
            assert _status(db, _token(db.user), BAD, ip="203.0.113.7") == 401
        last = db_by_user[5]
        assert _status(last, _token(last.user), GOOD, ip="203.0.113.7") == 429
        # Another address is not affected.
        assert _status(last, _token(last.user), GOOD, ip="203.0.113.8") == 200

    def test_a_blocked_address_is_refused_with_429(self, security):
        user = _user()
        for _ in range(10):
            security.record_failed_login(user.userid, "203.0.113.9")
        assert security.is_ip_blocked("203.0.113.9")
        assert _status(_Session(user), _token(user), GOOD, ip="203.0.113.9") == 429

    def test_success_clears_the_address_counter(self, security):
        user = _user()
        db = _Session(user)
        assert _status(db, _token(user), BAD, ip="203.0.113.20") == 401
        assert "203.0.113.20" in security.failed_attempts
        assert _status(db, _token(user), GOOD, ip="203.0.113.20") == 200
        assert "203.0.113.20" not in security.failed_attempts

    def test_an_inactive_user_is_refused(self, security):
        user = _user()
        user.active = False
        assert _status(_Session(user), _token(user), GOOD) == 401


class TestRegenerateCountsTowardLockout:
    def test_a_wrong_code_on_regenerate_counts(self, security):
        user = _user()
        db = _Session(user)
        enrollment = SimpleNamespace(
            totp_secret_encrypted="x", backup_codes_hashed=["old"], enrolled_at=None
        )
        with patch(f"{MOD}.mfa_service.get_enrollment", return_value=enrollment), patch(
            f"{MOD}.mfa_service.get_settings",
            return_value=SimpleNamespace(backup_code_count=10),
        ), patch(f"{MOD}.mfa_service.verify_and_claim_totp", return_value=False):
            with pytest.raises(HTTPException) as exc:
                mfa.regenerate_backup_codes(
                    mfa.RegenerateRequest(code=BAD), db=db, current_user=user.userid
                )
        assert exc.value.status_code == 401
        assert user.failed_login_attempts == 1
        assert enrollment.backup_codes_hashed == ["old"]


def _email_status(db, token, ip="192.0.2.10"):
    request = SimpleNamespace(
        client=SimpleNamespace(host=ip), headers={"user-agent": "pytest"}
    )
    try:
        mfa.mfa_email_request(
            mfa.EmailRequestRequest(pending_token=token), request, db=db
        )
    except HTTPException as exc:
        return exc.status_code
    return 200


class _Clock:
    """Stands in for ``time.time`` in the guard so the minute can pass."""

    def __init__(self):
        self.now = time.time()

    def __call__(self):
        return self.now


@pytest.fixture
def sends():
    """The email send faked; yields the list of addresses mailed."""
    mailed = []

    def _send(_db, **kwargs):
        mailed.append(kwargs["user_email"])
        return True

    with patch(f"{MOD}.mfa_service.is_enrolled", return_value=True), patch(
        f"{MOD}.passkey_policy.has_second_factor", return_value=True
    ), patch(f"{MOD}.mfa_service.request_email_otp", side_effect=_send):
        yield mailed


@pytest.fixture
def clock():
    fake = _Clock()
    with patch("backend.security.mfa_pending_guard.time", SimpleNamespace(time=fake)):
        yield fake


class TestEmailCodeLimits:
    def test_a_second_request_within_the_minute_is_refused(
        self, security, sends, clock
    ):
        user = _user()
        db = _Session(user)
        token = _token(user)
        assert _email_status(db, token) == 200
        clock.now += EMAIL_COOLDOWN_SECONDS - 1
        assert _email_status(db, token) == 429
        clock.now += 1
        assert _email_status(db, token) == 200
        assert sends == [user.userid, user.userid]

    def test_at_most_three_codes_per_pending_token(self, security, sends, clock):
        user = _user()
        db = _Session(user)
        token = _token(user)
        for _ in range(MAX_EMAIL_REQUESTS):
            assert _email_status(db, token) == 200
            clock.now += EMAIL_COOLDOWN_SECONDS
        assert _email_status(db, token) == 429
        assert len(sends) == MAX_EMAIL_REQUESTS

    def test_logging_in_again_does_not_reset_the_wait(self, security, sends, clock):
        user = _user()
        db = _Session(user)
        assert _email_status(db, _token(user)) == 200
        assert _email_status(db, _token(user)) == 429
        clock.now += EMAIL_COOLDOWN_SECONDS
        assert _email_status(db, _token(user)) == 200

    def test_other_accounts_are_not_held_up(self, security, sends, clock):
        first, second = _user("a@example.invalid"), _user("b@example.invalid")
        assert _email_status(_Session(first), _token(first)) == 200
        assert _email_status(_Session(second), _token(second)) == 200

    def test_a_spent_token_cannot_ask_for_a_code(self, security, sends, clock):
        user = _user()
        db = _Session(user)
        token = _token(user)
        assert _status(db, token, GOOD) == 200
        assert _email_status(db, token) == 401
        assert not sends

    def test_a_token_out_of_guesses_cannot_ask_for_a_code(self, security, sends, clock):
        user = _user()
        db = _Session(user)
        token = _token(user)
        with patch(
            "backend.security.login_security.get_max_failed_logins", return_value=100
        ):
            for i in range(MAX_ATTEMPTS):
                _status(db, token, BAD, ip=f"192.0.2.{i}")
        assert _email_status(db, token, ip="192.0.2.99") == 401

    def test_a_locked_account_is_refused(self, security, sends, clock):
        user = _user()
        user.is_locked = True
        user.locked_at = None
        with patch.object(security, "is_user_account_locked", return_value=True):
            assert _email_status(_Session(user), _token(user)) == 423
        assert not sends

    def test_a_blocked_address_is_refused(self, security, sends, clock):
        user = _user()
        with patch.object(
            security, "validate_login_attempt", return_value=(False, "blocked")
        ):
            assert _email_status(_Session(user), _token(user)) == 429
        assert not sends
