# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""MFA re-enrollment over HTTP: the request shapes the frontend sends.

A first ``enroll/start`` goes out with an empty JSON body (or none) and must
keep working without a password.  Replacing a confirmed enrollment needs
``{"password": ...}`` at start and complete; a wrong one is a 401 that counts
toward the account lockout, and the old factor stays until the new one is
confirmed.  (The route logic in depth: tests/test_auth_mfa_reenroll.py.)
"""

# pylint: disable=missing-function-docstring,redefined-outer-name

import uuid
from unittest.mock import patch

import pyotp
import pytest
from argon2 import PasswordHasher
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.api import auth_mfa as mfa
from backend.auth.auth_bearer import JWTBearer, get_current_user
from backend.persistence.db import get_db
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
USERID = "wire@example.invalid"
PASSWORD = "Correct-Horse-Battery-2"
NOW = 1_800_000_015.0
STEP = int(NOW // 30)


async def _any_token(_self, request: Request):  # pylint: disable=unused-argument
    """Stands in for JWTBearer.__call__; FastAPI reads its signature."""
    return "token"


@pytest.fixture
def wire(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'wire.db'}")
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
    with factory() as session:
        session.add(
            User(
                id=uuid.uuid4(),
                userid=USERID,
                active=True,
                hashed_password=PasswordHasher().hash(PASSWORD),
                is_locked=False,
                failed_login_attempts=0,
            )
        )
        session.commit()

    def _db():
        with factory() as session:
            yield session

    app = FastAPI()
    app.include_router(mfa.router)
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_user] = lambda: USERID
    test_config = {"security": {"jwt_secret": "test_jwt_secret_key_for_the_wire"}}
    with patch.object(JWTBearer, "__call__", _any_token), patch(
        "backend.config.config.get_config", return_value=test_config
    ), patch("backend.services.mfa_service.time.time", return_value=NOW), patch(
        f"{MOD}.AuditService.log"
    ), patch(
        f"{MOD}.login_security", LoginSecurityValidator()
    ), patch(
        "backend.security.login_security.get_max_failed_logins", return_value=5
    ):
        yield TestClient(app), factory
    engine.dispose()


def _code(secret, step=STEP):
    return pyotp.TOTP(secret).generate_otp(step)


def _row(factory):
    with factory() as session:
        user = session.query(User).filter(User.userid == USERID).one()
        enrollment = mfa_service.get_enrollment(session, user.id)
        session.expunge_all()
        return user, enrollment


def _enroll(client):
    """A confirmed enrollment the way the frontend makes one."""
    start = client.post("/api/auth/mfa/enroll/start", json={})
    assert start.status_code == 200
    secret = start.json()["secret"]
    done = client.post(
        "/api/auth/mfa/enroll/complete", json={"code": _code(secret, STEP - 1)}
    )
    assert done.status_code == 200
    return secret


def test_first_enrollment_needs_no_password_with_or_without_a_body(wire):
    client, factory = wire
    assert client.post("/api/auth/mfa/enroll/start").status_code == 200
    secret = _enroll(client)
    _, enrollment = _row(factory)
    assert enrollment.confirmed_at is not None
    assert mfa_service.decrypt_secret(enrollment.totp_secret_encrypted) == secret


def test_reenroll_without_or_with_a_wrong_password(wire):
    client, factory = wire
    old = _enroll(client)
    assert client.post("/api/auth/mfa/enroll/start", json={}).status_code == 401
    wrong = client.post("/api/auth/mfa/enroll/start", json={"password": "nope"})
    assert wrong.status_code == 401
    user, enrollment = _row(factory)
    assert user.failed_login_attempts == 1
    assert enrollment.pending_totp_secret_encrypted is None
    assert mfa_service.decrypt_secret(enrollment.totp_secret_encrypted) == old


def test_reenroll_with_the_right_password(wire):
    client, factory = wire
    old = _enroll(client)
    start = client.post("/api/auth/mfa/enroll/start", json={"password": PASSWORD})
    assert start.status_code == 200
    new = start.json()["secret"]
    _, enrollment = _row(factory)
    # Still the old factor until the new one is confirmed.
    assert mfa_service.decrypt_secret(enrollment.totp_secret_encrypted) == old
    no_password = client.post(
        "/api/auth/mfa/enroll/complete", json={"code": _code(new)}
    )
    assert no_password.status_code == 401
    done = client.post(
        "/api/auth/mfa/enroll/complete",
        json={"code": _code(new), "password": PASSWORD},
    )
    assert done.status_code == 200
    assert len(done.json()["backup_codes"]) == 10
    _, enrollment = _row(factory)
    assert mfa_service.decrypt_secret(enrollment.totp_secret_encrypted) == new
    assert enrollment.pending_totp_secret_encrypted is None
