# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Passkeys over HTTP, end to end, with a software authenticator.

Register from the Profile page, sign in with the passkey as the second
factor and (opted in) without a password, remove it, the admin policies,
and the refusals: a wrong origin, a missing user verification, a replayed
challenge and a cloned key (its counter went backwards).  The server checks
every answer with py_webauthn; tests/passkey_soft_authenticator.py plays
the browser and the authenticator.
"""

# pylint: disable=missing-function-docstring,redefined-outer-name

import uuid
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from argon2 import PasswordHasher
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.api import auth, auth_mfa, passkey_admin, passkey_login, passkeys
from backend.auth.auth_bearer import JWTBearer, get_current_user
from backend.persistence.db import get_db
from backend.persistence.models import (
    MfaEmailChallenge,
    MfaSettings,
    SINGLETON_MFA_SETTINGS_ID,
    User,
    UserMfaEnrollment,
    UserPasskey,
    UserPasskeyPreference,
    WebAuthnChallenge,
)
from backend.security.login_security import LoginSecurityValidator
from backend.startup.exception_handlers import register_exception_handlers
from backend.security.mfa_pending_guard import mfa_pending_guard
from tests.passkey_soft_authenticator import SoftAuthenticator

USERID = "keys@example.com"
PASSWORD = "Correct-Horse-Battery-9"
ORIGIN = "https://console.example.test"
EVIL = "https://console-example.test.evil.invalid"


async def _any_token(_self, request: Request):  # pylint: disable=unused-argument
    return "token"


@pytest.fixture
def wire(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'passkeys.db'}")
    User.metadata.create_all(
        engine,
        tables=[
            User.__table__,
            UserMfaEnrollment.__table__,
            MfaSettings.__table__,
            MfaEmailChallenge.__table__,
            UserPasskey.__table__,
            WebAuthnChallenge.__table__,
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
                is_admin=True,
                hashed_password=PasswordHasher().hash(PASSWORD),
                is_locked=False,
                failed_login_attempts=0,
                created_at=datetime(2026, 1, 1),
            )
        )
        session.add(MfaSettings(id=SINGLETON_MFA_SETTINGS_ID))
        session.commit()

    def _db():
        with factory() as session:
            yield session

    app = FastAPI()
    # The real handlers: they carry an exception's ``reason`` code.
    register_exception_handlers(app, [])
    app.include_router(auth.router, prefix="/api")
    for module in (auth_mfa, passkey_login, passkeys, passkey_admin):
        app.include_router(module.router)
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_user] = lambda: USERID
    test_config = {"security": {"jwt_secret": "test_jwt_secret_key_for_passkeys"}}
    validator = LoginSecurityValidator()
    alerts = []
    mfa_pending_guard.reset()
    with patch.object(JWTBearer, "__call__", _any_token), patch(
        "backend.config.config.get_config", return_value=test_config
    ), patch("backend.api.auth.db.get_engine", return_value=engine), patch(
        "backend.services.passkey_service._console_base_url", return_value=ORIGIN
    ), patch(
        "backend.api.auth_mfa.AuditService.log"
    ), patch(
        "backend.api.auth.AuditService.log"
    ), patch(
        "backend.api.auth.login_security", validator
    ), patch(
        "backend.api.auth_mfa.login_security", validator
    ), patch(
        "backend.api.passkeys.login_security", validator
    ), patch(
        "backend.api.passkey_login.login_security", validator
    ), patch(
        "backend.security.login_security.get_max_failed_logins", return_value=5
    ), patch(
        "backend.api.passkey_admin._user_has_role", return_value=True
    ), patch(
        "backend.api.passkey_login.passkey_alerts.notify_clone",
        side_effect=lambda db, user, passkey: alerts.append(passkey.name),
    ):
        yield TestClient(app), factory, alerts
    mfa_pending_guard.reset()
    engine.dispose()


def _register(client, name="Laptop", authenticator=None, proof=None):
    authenticator = authenticator or SoftAuthenticator(ORIGIN)
    start = client.post(
        "/api/auth/passkeys/register/options", json=proof or {"password": PASSWORD}
    )
    assert start.status_code == 200, start.text
    body = start.json()
    answer = authenticator.create(body["options"])
    done = client.post(
        "/api/auth/passkeys/register/verify",
        json={"challenge_id": body["challenge_id"], "credential": answer, "name": name},
    )
    return authenticator, done


def _login(client):
    return client.post("/api/login", json={"userid": USERID, "password": PASSWORD})


def _second_factor(client, authenticator, **kwargs):
    pending = _login(client).json()["pending_token"]
    options = client.post(
        "/api/auth/mfa/passkey/options", json={"pending_token": pending}
    )
    assert options.status_code == 200, options.text
    body = options.json()
    return client.post(
        "/api/auth/mfa/passkey/verify",
        json={
            "pending_token": pending,
            "challenge_id": body["challenge_id"],
            "credential": authenticator.get(body["options"], **kwargs),
        },
    )


def _passwordless(client, authenticator, **kwargs):
    options = client.post("/api/auth/passkey/login/options", json={})
    assert options.status_code == 200, options.text
    body = options.json()
    return client.post(
        "/api/auth/passkey/login/verify",
        json={
            "challenge_id": body["challenge_id"],
            "credential": authenticator.get(body["options"], **kwargs),
        },
    )


def _passkey_row(factory):
    with factory() as session:
        row = session.query(UserPasskey).one()
        session.expunge_all()
        return row


def _user(factory):
    with factory() as session:
        row = session.query(User).filter(User.userid == USERID).one()
        session.expunge_all()
        return row


# ---------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------


def test_register_lists_it_with_created_and_last_used(wire):
    client, factory, _ = wire
    _, done = _register(client, name="Work laptop")
    assert done.status_code == 200, done.text
    # The first second factor ends other sessions; this one continues.
    assert done.json()["Authorization"]
    listing = client.get("/api/auth/passkeys").json()
    assert [p["name"] for p in listing["passkeys"]] == ["Work laptop"]
    entry = listing["passkeys"][0]
    assert entry["created_at"] and entry["last_used_at"] is None
    assert entry["attestation_format"] == "none"
    assert entry["discoverable"] is True
    assert listing["environment"] == {
        "available": True,
        "problem": None,
        "rp_id": "console.example.test",
        "origin": ORIGIN,
    }
    row = _passkey_row(factory)
    assert row.transports == ["internal"]
    assert row.attestation_object is None  # "none": nothing to record


def test_registration_needs_the_password_or_another_factor(wire):
    client, factory, _ = wire
    assert (
        client.post("/api/auth/passkeys/register/options", json={}).status_code == 401
    )
    wrong = client.post(
        "/api/auth/passkeys/register/options", json={"password": "nope"}
    )
    assert wrong.status_code == 401
    assert _user(factory).failed_login_attempts == 1
    bad_code = client.post(
        "/api/auth/passkeys/register/options", json={"code": "123456"}
    )
    assert bad_code.status_code == 401
    assert _user(factory).failed_login_attempts == 2


def test_registration_options_name_the_relying_party_from_configuration(wire):
    client, _, _ = wire
    body = client.post(
        "/api/auth/passkeys/register/options", json={"password": PASSWORD}
    ).json()
    options = body["options"]
    assert options["rp"]["id"] == "console.example.test"
    assert options["authenticatorSelection"]["userVerification"] == "required"
    assert options["attestation"] == "none"
    assert options["extensions"] == {"credProps": True}
    # The user handle is the account's id, never its email.
    assert USERID not in options["user"]["id"]


def test_a_wrong_origin_is_refused_at_registration(wire):
    client, _, _ = wire
    start = client.post(
        "/api/auth/passkeys/register/options", json={"password": PASSWORD}
    ).json()
    answer = SoftAuthenticator(ORIGIN).create(start["options"], origin=EVIL)
    done = client.post(
        "/api/auth/passkeys/register/verify",
        json={"challenge_id": start["challenge_id"], "credential": answer, "name": "x"},
    )
    assert done.status_code == 400
    assert done.json()["reason"] == "invalid"
    assert client.get("/api/auth/passkeys").json()["passkeys"] == []


def test_registration_without_user_verification_is_refused(wire):
    client, _, _ = wire
    _, done = _register(client, authenticator=SoftAuthenticator(ORIGIN, False))
    assert done.status_code == 400


def test_a_registration_challenge_is_single_use(wire):
    client, _, _ = wire
    start = client.post(
        "/api/auth/passkeys/register/options", json={"password": PASSWORD}
    ).json()
    authenticator = SoftAuthenticator(ORIGIN)
    payload = {
        "challenge_id": start["challenge_id"],
        "credential": authenticator.create(start["options"]),
        "name": "One",
    }
    assert (
        client.post("/api/auth/passkeys/register/verify", json=payload).status_code
        == 200
    )
    again = client.post("/api/auth/passkeys/register/verify", json=payload)
    assert again.status_code == 400
    assert again.json()["reason"] == "challenge_expired"


def test_rename_and_names_are_cleaned(wire):
    client, _, _ = wire
    _register(client)
    passkey_id = client.get("/api/auth/passkeys").json()["passkeys"][0]["id"]
    renamed = client.put(f"/api/auth/passkeys/{passkey_id}", json={"name": " Phone\n"})
    assert renamed.json()["passkey"]["name"] == "Phone"
    blank = client.put(f"/api/auth/passkeys/{passkey_id}", json={"name": "\n"})
    assert blank.status_code == 400


# ---------------------------------------------------------------------
# Second factor
# ---------------------------------------------------------------------


def test_the_password_step_offers_the_passkey_first(wire):
    client, _, _ = wire
    _register(client)
    first = _login(client).json()
    assert first["mfa_required"] is True
    assert first["methods"][0] == "passkey"
    assert "email_otp" in first["methods"]


def test_second_factor_signs_in_and_updates_last_used(wire):
    client, factory, _ = wire
    authenticator, _ = _register(client)
    done = _second_factor(client, authenticator)
    assert done.status_code == 200, done.text
    assert done.json()["method"] == "passkey" and done.json()["Authorization"]
    assert "refresh_token" in done.headers.get("set-cookie", "")
    row = _passkey_row(factory)
    assert row.sign_count == 1 and row.last_used_at is not None


def test_a_wrong_origin_is_refused_and_counted(wire):
    client, factory, _ = wire
    authenticator, _ = _register(client)
    refused = _second_factor(client, authenticator, origin=EVIL)
    assert refused.status_code == 401
    assert refused.json()["reason"] == "passkey_invalid"
    assert _user(factory).failed_login_attempts == 1


def test_another_users_passkey_cannot_be_the_second_factor(wire):
    client, factory, _ = wire
    _register(client)
    stranger = SoftAuthenticator(ORIGIN)
    stranger.user_handle = b"x" * 16
    pending = _login(client).json()["pending_token"]
    body = client.post(
        "/api/auth/mfa/passkey/options", json={"pending_token": pending}
    ).json()
    refused = client.post(
        "/api/auth/mfa/passkey/verify",
        json={
            "pending_token": pending,
            "challenge_id": body["challenge_id"],
            "credential": stranger.get(body["options"]),
        },
    )
    assert refused.status_code == 401
    assert _user(factory).failed_login_attempts == 1


def test_a_cloned_key_is_refused_disabled_and_reported(wire):
    client, factory, alerts = wire
    authenticator, _ = _register(client, name="Desk key")
    assert _second_factor(client, authenticator).status_code == 200
    assert _second_factor(client, authenticator).status_code == 200
    # A copy made after the first use still says 1.
    refused = _second_factor(client, authenticator, counter=1)
    assert refused.status_code == 401
    assert refused.json()["reason"] == "passkey_cloned"
    assert alerts == ["Desk key"]
    row = _passkey_row(factory)
    assert row.disabled_at is not None and row.disabled_reason == "cloned"
    assert row.sign_count == 2
    # From then on the key is not offered, but the password alone still
    # does not sign in: the emailed code (or a backup code) is the way.
    pending = _login(client).json()
    assert pending["methods"] == ["backup_code", "email_otp"]


def test_a_pending_token_allows_one_session(wire):
    client, _, _ = wire
    authenticator, _ = _register(client)
    pending = _login(client).json()["pending_token"]

    def _try():
        body = client.post(
            "/api/auth/mfa/passkey/options", json={"pending_token": pending}
        ).json()
        return client.post(
            "/api/auth/mfa/passkey/verify",
            json={
                "pending_token": pending,
                "challenge_id": body["challenge_id"],
                "credential": authenticator.get(body["options"]),
            },
        )

    assert _try().status_code == 200
    assert _try().status_code == 401


# ---------------------------------------------------------------------
# Passwordless
# ---------------------------------------------------------------------


def test_passwordless_needs_the_opt_in(wire):
    client, _, _ = wire
    authenticator, _ = _register(client)
    refused = _passwordless(client, authenticator)
    assert refused.status_code == 403
    assert refused.json()["reason"] == "passwordless_not_enabled"
    on = client.put(
        "/api/auth/passkey-preferences", json={"passwordless_enabled": True}
    )
    assert on.status_code == 200 and on.json()["passwordless"]["enabled"] is True
    done = _passwordless(client, authenticator)
    assert done.status_code == 200, done.text
    assert done.json()["userid"] == USERID
    assert done.json()["method"] == "passkey_passwordless"


def test_passwordless_cannot_be_turned_on_without_a_passkey(wire):
    client, _, _ = wire
    refused = client.put(
        "/api/auth/passkey-preferences", json={"passwordless_enabled": True}
    )
    assert refused.status_code == 409


def test_passwordless_policy_forbidden_and_required(wire):
    client, _, _ = wire
    authenticator, _ = _register(client)
    client.put("/api/auth/passkey-preferences", json={"passwordless_enabled": True})
    client.put("/api/settings/passkeys", json={"passwordless_policy": "forbidden"})
    assert _passwordless(client, authenticator).status_code == 403
    assert (
        client.put(
            "/api/auth/passkey-preferences", json={"passwordless_enabled": True}
        ).status_code
        == 409
    )
    client.put("/api/settings/passkeys", json={"passwordless_policy": "required"})
    client.put("/api/auth/passkey-preferences", json={"passwordless_enabled": False})
    assert _passwordless(client, authenticator).status_code == 200


def test_passwordless_wrong_origin_and_unknown_key(wire):
    client, _, _ = wire
    authenticator, _ = _register(client)
    client.put("/api/auth/passkey-preferences", json={"passwordless_enabled": True})
    assert _passwordless(client, authenticator, origin=EVIL).status_code == 401
    assert _passwordless(client, SoftAuthenticator(ORIGIN)).status_code == 401


def test_passwordless_challenge_cannot_be_reused(wire):
    client, _, _ = wire
    authenticator, _ = _register(client)
    client.put("/api/auth/passkey-preferences", json={"passwordless_enabled": True})
    body = client.post("/api/auth/passkey/login/options", json={}).json()
    payload = {
        "challenge_id": body["challenge_id"],
        "credential": authenticator.get(body["options"]),
    }
    assert (
        client.post("/api/auth/passkey/login/verify", json=payload).status_code == 200
    )
    assert (
        client.post("/api/auth/passkey/login/verify", json=payload).status_code == 401
    )


# ---------------------------------------------------------------------
# Removal
# ---------------------------------------------------------------------


def test_removal_needs_the_password(wire):
    client, _, _ = wire
    _register(client)
    passkey_id = client.get("/api/auth/passkeys").json()["passkeys"][0]["id"]
    assert (
        client.post(f"/api/auth/passkeys/{passkey_id}/remove", json={}).status_code
        == 401
    )
    done = client.post(
        f"/api/auth/passkeys/{passkey_id}/remove", json={"password": PASSWORD}
    )
    assert done.status_code == 200 and done.json()["Authorization"]
    assert client.get("/api/auth/passkeys").json()["passkeys"] == []
    # Back to the password alone.
    assert "Authorization" in _login(client).json()


# ---------------------------------------------------------------------
# Admin policy
# ---------------------------------------------------------------------


def _require_passkeys(client, grace_days=0):
    changed = client.put(
        "/api/settings/passkeys",
        json={
            "phishing_resistant_scope": "admins",
            "phishing_resistant_grace_days": grace_days,
        },
    )
    assert changed.status_code == 200, changed.text
    return changed.json()


def test_phishing_resistant_policy_refuses_codes_and_passwords_alone(wire):
    client, factory, _ = wire
    settings = _require_passkeys(client, grace_days=7)
    assert settings["phishing_resistant_scope"] == "admins"
    assert settings["phishing_resistant_since"]
    # Inside the grace period the password still works.
    assert "Authorization" in _login(client).json()
    with factory() as session:
        row = session.query(MfaSettings).one()
        row.phishing_resistant_since = datetime.now() - timedelta(days=8)
        session.commit()
    refused = _login(client)
    assert refused.status_code == 403
    assert refused.json()["reason"] == "passkey_required"


def test_phishing_resistant_policy_offers_the_passkey_only(wire):
    client, _, _ = wire
    authenticator, _ = _register(client)
    _require_passkeys(client)
    first = _login(client).json()
    # The passkey, and a backup code as the only fallback (no emailed code).
    assert first["methods"] == ["passkey", "backup_code"]
    assert _second_factor(client, authenticator).status_code == 200
    # The last passkey cannot be removed while the policy needs it.
    passkey_id = client.get("/api/auth/passkeys").json()["passkeys"][0]["id"]
    refused = client.post(
        f"/api/auth/passkeys/{passkey_id}/remove", json={"password": PASSWORD}
    )
    assert refused.status_code == 409


def test_factor_report_and_reset(wire):
    client, factory, _ = wire
    _register(client)
    report = client.get("/api/settings/sign-in-factors").json()
    row = report["users"][0]
    assert row["userid"] == USERID and row["passkeys"] == 1
    assert row["authenticator_app"] is False and row["password"] is True
    reset = client.post(f"/api/settings/sign-in-factors/{row['user_id']}/reset")
    assert reset.json() == {"passkeys_removed": 1, "authenticator_removed": False}
    with factory() as session:
        assert session.query(UserPasskey).count() == 0
        assert session.query(UserPasskeyPreference).one().grace_from is not None


def test_bad_policy_values_are_refused(wire):
    client, _, _ = wire
    assert (
        client.put(
            "/api/settings/passkeys", json={"phishing_resistant_scope": "all"}
        ).status_code
        == 400
    )
    assert (
        client.put(
            "/api/settings/passkeys", json={"tenant_passwordless_policy": "required"}
        ).status_code
        == 400
    )


def test_an_ip_address_console_cannot_use_passkeys(wire):
    client, _, _ = wire
    with patch(
        "backend.services.passkey_service._console_base_url",
        return_value="https://192.0.2.10",
    ):
        refused = client.post(
            "/api/auth/passkeys/register/options", json={"password": PASSWORD}
        )
        assert refused.status_code == 409
        assert refused.json()["reason"] == "passkeys_unavailable"
        env = client.get("/api/auth/passkeys/environment").json()
        assert env["available"] is False and env["problem"] == "ip_address"


# ---------------------------------------------------------------------
# Backup codes with the first passkey (decisions of 2026-12-22)
# ---------------------------------------------------------------------


def test_the_first_passkey_comes_with_backup_codes_once(wire):
    client, _, _ = wire
    _, done = _register(client)
    codes = done.json()["backup_codes"]
    assert len(codes) == 10
    assert client.get("/api/auth/passkeys").json()["backup_codes_left"] == 10
    _, second = _register(client, name="Phone")
    assert second.status_code == 200 and "backup_codes" not in second.json()


def test_a_backup_code_is_the_fallback_under_the_policy_and_is_announced(wire):
    client, _, _ = wire
    _, done = _register(client)
    codes = done.json()["backup_codes"]
    _require_passkeys(client)
    pending = _login(client).json()
    assert pending["methods"] == ["passkey", "backup_code"]
    uses = []
    with patch(
        "backend.api.auth_mfa.passkey_backup_codes.note_use",
        side_effect=lambda db, user, action: uses.append((user.userid, action)),
    ):
        signed = client.post(
            "/api/auth/mfa/verify",
            json={"pending_token": pending["pending_token"], "code": codes[0]},
        )
    assert signed.status_code == 200, signed.text
    assert signed.json()["method"] == "backup_code"
    assert uses == [(USERID, "sign-in")]
    assert client.get("/api/auth/passkeys").json()["backup_codes_left"] == 9


def test_a_passkey_user_without_an_app_can_renew_the_codes(wire):
    client, _, _ = wire
    _, done = _register(client)
    old = done.json()["backup_codes"]
    renewed = client.post(
        "/api/auth/passkeys/backup-codes/regenerate", json={"code": old[0]}
    )
    assert renewed.status_code == 200, renewed.text
    new = renewed.json()["backup_codes"]
    assert len(new) == 10 and set(new).isdisjoint(old)
    # The old set no longer proves anything.
    stale = client.post(
        "/api/auth/passkeys/backup-codes/regenerate", json={"code": old[1]}
    )
    assert stale.status_code == 401


def test_renewing_needs_a_passkey_and_no_authenticator_app(wire):
    client, factory, _ = wire
    refused = client.post(
        "/api/auth/passkeys/backup-codes/regenerate", json={"password": PASSWORD}
    )
    assert refused.status_code == 409 and refused.json()["reason"] == "no_passkey"
    _register(client)
    with factory() as session:
        session.add(
            UserMfaEnrollment(
                user_id=_user(factory).id,
                totp_secret_encrypted="x",
                backup_codes_hashed=[],
            )
        )
        session.commit()
    refused = client.post(
        "/api/auth/passkeys/backup-codes/regenerate", json={"password": PASSWORD}
    )
    assert refused.json()["reason"] == "use_authenticator"


def test_the_reset_removes_the_passkey_backup_codes(wire):
    client, _, _ = wire
    _register(client)
    row = client.get("/api/settings/sign-in-factors").json()["users"][0]
    assert row["backup_codes_left"] == 10
    client.post(f"/api/settings/sign-in-factors/{row['user_id']}/reset")
    assert client.get("/api/auth/passkeys").json()["backup_codes_left"] == 0
