# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Sessions and accounts (ROADMAP 28.5): token kinds, sign-out, revocation,
API key scopes and throttles, the recovery account, and the audit trail of
authenticated changes.

Every request here goes through the real ``JWTBearer`` (the shared ``client``
fixture patches it away), against a per-test in-memory database.
"""

import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient

from backend.auth import api_key as api_key_auth
from backend.auth import auth_handler, session_state
from backend.auth.auth_handler import (
    sign_jwt,
    sign_mfa_pending_token,
    sign_refresh_token,
    sign_session,
)
from backend.main import app
from backend.persistence import db as db_module
from backend.persistence.models import (
    ApiKey,
    AuditLog,
    SecurityRole,
    User,
    UserSecurityRole,
)
from backend.security import link_tokens
from backend.security.login_security import login_security
from backend.security.roles import SecurityRoles

HASHER = PasswordHasher()
PASSWORD = "Old-Password-123!"
ME = "/api/v1/user/permissions"


@pytest.fixture
def real_client(engine, db_session, mock_config):
    """A client whose requests are authenticated for real."""
    del mock_config

    def override_get_db():
        yield db_session

    @asynccontextmanager
    async def no_lifespan(_app):
        yield

    original = app.router.lifespan_context
    app.router.lifespan_context = no_lifespan
    app.dependency_overrides[db_module.get_db] = override_get_db
    # The login rate limiter is process-wide and every TestClient signs in
    # from "testclient": failed sign-ins of earlier tests in the same worker
    # turned a wrong password's 401 into a 429 (latest-deps canary 2026-12-28).
    _reset_login_limits()
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.pop(db_module.get_db, None)
        app.router.lifespan_context = original
        _reset_login_limits()


def _reset_login_limits():
    login_security.failed_attempts.clear()
    login_security.successful_logins.clear()
    login_security.blocked_ips.clear()


def _user(db_session, userid="ops@example.com", *, admin=False, roles=()):
    user = User(
        userid=userid,
        hashed_password=HASHER.hash(PASSWORD),
        active=True,
        is_admin=admin,
        is_locked=False,
        failed_login_attempts=0,
        # A second in the past: tokens minted right after must post-date it.
        created_at=datetime.now(timezone.utc).replace(tzinfo=None)
        - timedelta(seconds=5),
    )
    db_session.add(user)
    db_session.commit()
    for role in roles:
        row = db_session.query(SecurityRole).filter_by(name=role.value).first()
        if row is None:
            row = SecurityRole(id=uuid.uuid4(), name=role.value, group_id=uuid.uuid4())
            db_session.add(row)
            db_session.commit()
        db_session.add(UserSecurityRole(user_id=user.id, role_id=row.id))
    db_session.commit()
    db_session.refresh(user)
    return user


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


class TestTokenKinds:
    def test_an_access_token_works(self, real_client, db_session):
        _user(db_session)
        response = real_client.get(ME, headers=_bearer(sign_jwt("ops@example.com")))
        assert response.status_code == 200, response.text

    def test_a_refresh_token_is_not_an_access_token(self, real_client, db_session):
        _user(db_session)
        token = sign_refresh_token("ops@example.com")
        assert real_client.get(ME, headers=_bearer(token)).status_code == 401

    def test_an_access_token_is_not_a_refresh_token(self, real_client, db_session):
        _user(db_session)
        real_client.cookies.set("refresh_token", sign_jwt("ops@example.com"))
        assert real_client.post("/api/v1/refresh").status_code == 403

    def test_an_mfa_pending_token_is_not_an_access_token(self, real_client, db_session):
        _user(db_session)
        token = sign_mfa_pending_token("ops@example.com")
        assert real_client.get(ME, headers=_bearer(token)).status_code == 401

    def test_a_token_from_before_28_5_is_refused(self, real_client, db_session):
        """No ``typ``: an old access token and an old refresh token look the
        same, so neither is accepted (one sign-in after the upgrade)."""
        _user(db_session)
        legacy = jwt.encode(
            {"user_id": "ops@example.com", "expires": time.time() + 3600},
            auth_handler.JWT_SECRET,
            algorithm=auth_handler.JWT_ALGORITHM,
        )
        assert real_client.get(ME, headers=_bearer(legacy)).status_code == 401

    def test_a_session_shares_one_sign_in_id(self):
        access, refresh = sign_session("ops@example.com")
        decoded_access = auth_handler.decode_jwt(access)
        decoded_refresh = auth_handler.decode_jwt(refresh, kind="refresh")
        assert decoded_access["sid"] == decoded_refresh["sid"]
        assert decoded_access["typ"] == "access"
        assert decoded_refresh["typ"] == "refresh"


class TestSignOut:
    def test_logout_ends_the_access_and_refresh_tokens(self, real_client, db_session):
        _user(db_session)
        access, refresh = sign_session("ops@example.com")
        assert real_client.get(ME, headers=_bearer(access)).status_code == 200
        assert (
            real_client.post("/api/v1/logout", headers=_bearer(access)).status_code
            == 200
        )
        assert real_client.get(ME, headers=_bearer(access)).status_code == 401
        real_client.cookies.set("refresh_token", refresh)
        assert real_client.post("/api/v1/refresh").status_code == 403

    def test_logout_leaves_other_sign_ins_alone(self, real_client, db_session):
        _user(db_session)
        mine, _ = sign_session("ops@example.com")
        other, _ = sign_session("ops@example.com")
        real_client.post("/api/v1/logout", headers=_bearer(mine))
        assert real_client.get(ME, headers=_bearer(other)).status_code == 200

    def test_a_refresh_keeps_the_sign_in_id(self, real_client, db_session):
        _user(db_session)
        access, refresh = sign_session("ops@example.com")
        real_client.cookies.set("refresh_token", refresh)
        renewed = real_client.post("/api/v1/refresh").json()["Authorization"]
        assert (
            auth_handler.decode_jwt(renewed)["sid"]
            == auth_handler.decode_jwt(access)["sid"]
        )
        # ... so signing out ends the renewed token too
        real_client.post("/api/v1/logout", headers=_bearer(access))
        assert real_client.get(ME, headers=_bearer(renewed)).status_code == 401


class TestRevocation:
    def test_revoking_a_user_ends_every_token_issued_before(
        self, real_client, db_session
    ):
        user = _user(db_session)
        old = sign_jwt("ops@example.com")
        session_state.revoke_user_sessions(user)
        db_session.commit()
        assert real_client.get(ME, headers=_bearer(old)).status_code == 401
        time.sleep(0.01)
        fresh = sign_jwt("ops@example.com")
        assert real_client.get(ME, headers=_bearer(fresh)).status_code == 200

    def test_a_disabled_account_is_signed_out(self, real_client, db_session):
        user = _user(db_session)
        token = sign_jwt("ops@example.com")
        assert real_client.get(ME, headers=_bearer(token)).status_code == 200
        user.active = False
        db_session.commit()
        session_state.clear_cache()
        assert real_client.get(ME, headers=_bearer(token)).status_code == 401

    def test_a_failed_login_lockout_does_not_sign_anyone_out(
        self, real_client, db_session
    ):
        user = _user(db_session)
        token = sign_jwt("ops@example.com")
        user.is_locked = True
        user.locked_at = datetime.now(timezone.utc).replace(tzinfo=None)
        db_session.commit()
        session_state.clear_cache()
        assert real_client.get(ME, headers=_bearer(token)).status_code == 200

    def test_a_deleted_account_address_reused_does_not_inherit_tokens(
        self, real_client, db_session
    ):
        user = _user(db_session)
        token = sign_jwt("ops@example.com")
        db_session.delete(user)
        db_session.commit()
        session_state.clear_cache()
        assert real_client.get(ME, headers=_bearer(token)).status_code == 401
        newcomer = User(
            userid="ops@example.com",
            hashed_password=HASHER.hash(PASSWORD),
            active=True,
            is_admin=False,
            is_locked=False,
            failed_login_attempts=0,
            created_at=datetime.now(timezone.utc).replace(tzinfo=None)
            + timedelta(seconds=10),
        )
        db_session.add(newcomer)
        db_session.commit()
        session_state.clear_cache()
        assert real_client.get(ME, headers=_bearer(token)).status_code == 401

    def test_own_password_change_ends_other_sessions_and_keeps_this_one(
        self, real_client, db_session
    ):
        _user(db_session)
        mine, _ = sign_session("ops@example.com")
        elsewhere, _ = sign_session("ops@example.com")
        response = real_client.put(
            "/api/v1/profile/password",
            headers=_bearer(mine),
            json={
                "current_password": PASSWORD,
                "new_password": "New-Password-456!",
                "confirm_password": "New-Password-456!",
            },
        )
        assert response.status_code == 200, response.text
        renewed = response.json()["Authorization"]
        assert real_client.get(ME, headers=_bearer(elsewhere)).status_code == 401
        assert real_client.get(ME, headers=_bearer(mine)).status_code == 401
        assert real_client.get(ME, headers=_bearer(renewed)).status_code == 200
        # The response also set a new refresh cookie (Secure, so the test
        # client over http would not send it back by itself)
        cookie = response.cookies.get("refresh_token")
        assert cookie
        real_client.cookies.set("refresh_token", cookie)
        assert real_client.post("/api/v1/refresh").status_code == 200

    def test_a_wrong_current_password_counts_toward_lockout(
        self, real_client, db_session
    ):
        user = _user(db_session)
        token = sign_jwt("ops@example.com")
        response = real_client.put(
            "/api/v1/profile/password",
            headers=_bearer(token),
            json={
                "current_password": "wrong",
                "new_password": "New-Password-456!",
                "confirm_password": "New-Password-456!",
            },
        )
        assert response.status_code == 400
        db_session.refresh(user)
        assert user.failed_login_attempts == 1

    def test_a_password_reset_ends_every_session(self, real_client, db_session):
        from backend.api.password_reset import create_password_reset_token

        user = _user(db_session)
        token = sign_jwt("ops@example.com")
        link = create_password_reset_token(user.id, db_session)
        response = real_client.post(
            "/api/v1/reset-password",
            json={
                "token": link,
                "password": "Reset-Password-789!",
                "confirm_password": "Reset-Password-789!",
            },
        )
        assert response.status_code == 200, response.text
        assert real_client.get(ME, headers=_bearer(token)).status_code == 401

    def test_a_password_reset_does_not_lift_an_administrators_lock(
        self, real_client, db_session
    ):
        from backend.api.password_reset import create_password_reset_token

        user = _user(db_session)
        user.is_locked = True
        user.locked_by_admin = True
        db_session.commit()
        link = create_password_reset_token(user.id, db_session)
        response = real_client.post(
            "/api/v1/reset-password",
            json={
                "token": link,
                "password": "Reset-Password-789!",
                "confirm_password": "Reset-Password-789!",
            },
        )
        assert response.status_code == 200, response.text
        db_session.refresh(user)
        assert user.is_locked and user.locked_by_admin

    def test_a_removed_role_is_refused_on_the_next_request(
        self, real_client, db_session
    ):
        """Roles are read from the database on every request, so no
        revocation is needed for them to take effect."""
        user = _user(db_session, roles=[SecurityRoles.VIEW_AUDIT_LOG])
        token = sign_jwt("ops@example.com")
        url = "/api/v1/audit-log/chain/verify"
        assert real_client.get(url, headers=_bearer(token)).status_code == 200
        db_session.query(UserSecurityRole).filter_by(user_id=user.id).delete()
        db_session.commit()
        assert real_client.get(url, headers=_bearer(token)).status_code == 403


class TestRecoveryAccount:
    def test_its_session_works_while_it_is_configured(self, real_client, db_session):
        del db_session
        token = sign_jwt("admin@test.com")
        assert real_client.get(ME, headers=_bearer(token)).status_code == 200

    def test_removing_it_from_the_configuration_ends_its_sessions(
        self, real_client, db_session, mock_config
    ):
        del db_session
        token = sign_jwt("admin@test.com")
        saved = mock_config["security"].pop("admin_userid")
        try:
            session_state.clear_cache()
            assert real_client.get(ME, headers=_bearer(token)).status_code == 401
        finally:
            mock_config["security"]["admin_userid"] = saved

    def test_its_sign_out_is_audited(self, real_client, db_session):
        token = sign_jwt("admin@test.com")
        real_client.post("/api/v1/logout", headers=_bearer(token))
        entry = (
            db_session.query(AuditLog)
            .filter(AuditLog.action_type == "LOGOUT")
            .filter(AuditLog.username == "admin@test.com")
            .first()
        )
        assert entry is not None


class TestAdministratorAccounts:
    def test_edit_user_alone_cannot_set_an_administrators_password(
        self, real_client, db_session
    ):
        admin = _user(db_session, "boss@example.com", admin=True)
        _user(db_session, "editor@example.com", roles=[SecurityRoles.EDIT_USER])
        token = sign_jwt("editor@example.com")
        response = real_client.put(
            f"/api/v1/user/{admin.id}",
            headers=_bearer(token),
            json={
                "active": True,
                "userid": "boss@example.com",
                "password": "Taken-Over-123!",
            },
        )
        assert response.status_code == 403
        db_session.refresh(admin)
        assert HASHER.verify(admin.hashed_password, PASSWORD)

    def test_an_empty_password_keeps_the_current_one(self, real_client, db_session):
        target = _user(db_session, "plain@example.com")
        _user(db_session, "editor@example.com", roles=[SecurityRoles.EDIT_USER])
        token = sign_jwt("editor@example.com")
        response = real_client.put(
            f"/api/v1/user/{target.id}",
            headers=_bearer(token),
            json={"active": True, "userid": "plain@example.com", "password": ""},
        )
        assert response.status_code == 200, response.text
        db_session.refresh(target)
        assert HASHER.verify(target.hashed_password, PASSWORD)

    def test_deactivating_a_user_ends_their_sessions(self, real_client, db_session):
        target = _user(db_session, "leaver@example.com")
        _user(db_session, "editor@example.com", roles=[SecurityRoles.EDIT_USER])
        theirs = sign_jwt("leaver@example.com")
        response = real_client.put(
            f"/api/v1/user/{target.id}",
            headers=_bearer(sign_jwt("editor@example.com")),
            json={"active": False, "userid": "leaver@example.com"},
        )
        assert response.status_code == 200, response.text
        assert real_client.get(ME, headers=_bearer(theirs)).status_code == 401


def _key(db_session, user, scopes=None):
    full, key_hash, prefix = api_key_auth.generate_api_key()
    db_session.add(
        ApiKey(
            user_id=user.id,
            name="automation",
            key_prefix=prefix,
            key_hash=key_hash,
            scopes=scopes,
            is_active=True,
        )
    )
    db_session.commit()
    return full


class TestApiKeys:
    def test_a_read_only_key_reads_but_cannot_change_anything(
        self, real_client, db_session
    ):
        user = _user(db_session)
        key = _key(db_session, user, scopes="read")
        assert real_client.get(ME, headers=_bearer(key)).status_code == 200
        response = real_client.put(
            "/api/v1/profile", headers=_bearer(key), json={"first_name": "x"}
        )
        assert response.status_code == 403

    def test_a_full_key_can_change_things(self, real_client, db_session):
        user = _user(db_session)
        key = _key(db_session, user)
        response = real_client.put(
            "/api/v1/profile", headers=_bearer(key), json={"first_name": "x"}
        )
        assert response.status_code == 200, response.text

    def test_an_unknown_scope_is_refused_at_creation(self, real_client, db_session):
        _user(db_session)
        response = real_client.post(
            "/api/v1/api-keys",
            headers=_bearer(sign_jwt("ops@example.com")),
            json={"name": "x", "scopes": "admin"},
        )
        assert response.status_code == 422

    def test_a_past_expiry_is_refused_at_creation(self, real_client, db_session):
        _user(db_session)
        response = real_client.post(
            "/api/v1/api-keys",
            headers=_bearer(sign_jwt("ops@example.com")),
            json={"name": "x", "expires_at": "2020-01-01T00:00:00Z"},
        )
        assert response.status_code == 422

    def test_the_key_is_stored_only_as_a_hash(self, real_client, db_session):
        _user(db_session)
        response = real_client.post(
            "/api/v1/api-keys",
            headers=_bearer(sign_jwt("ops@example.com")),
            json={"name": "x", "scopes": "read"},
        )
        assert response.status_code == 201, response.text
        plaintext = response.json()["key"]
        row = db_session.query(ApiKey).one()
        assert row.key_hash == api_key_auth.hash_api_key(plaintext)
        assert plaintext not in (row.key_hash, row.key_prefix, row.name)
        assert row.scopes == "read"

    def test_too_many_wrong_keys_from_one_address_are_throttled(
        self, real_client, db_session
    ):
        del db_session
        for _ in range(api_key_auth.FAILED_KEY_LIMIT):
            wrong = real_client.get(ME, headers=_bearer("smk_" + "x" * 43))
            assert wrong.status_code == 401
        throttled = real_client.get(ME, headers=_bearer("smk_" + "y" * 43))
        assert throttled.status_code == 429
        assert throttled.headers.get("Retry-After")

    def test_an_api_key_cannot_switch_tenant_into_a_session(
        self, real_client, db_session
    ):
        user = _user(db_session)
        key = _key(db_session, user)
        response = real_client.post(
            "/api/v1/auth/switch-account", headers=_bearer(key), json={}
        )
        assert response.status_code == 403


class TestLinkTokenThrottles:
    def test_forgot_password_is_throttled_per_address_asked_about(self, real_client):
        for _ in range(link_tokens.FORGOT_PER_ACCOUNT.limit):
            ok = real_client.post(
                "/api/v1/forgot-password", json={"email": "victim@example.com"}
            )
            assert ok.status_code == 200
        refused = real_client.post(
            "/api/v1/forgot-password", json={"email": "victim@example.com"}
        )
        assert refused.status_code == 429

    def test_a_reset_link_is_stored_as_a_digest_and_one_at_a_time(self, db_session):
        from backend.api.password_reset import (
            create_password_reset_token,
            get_valid_reset_token,
        )

        user = _user(db_session)
        first = create_password_reset_token(user.id, db_session)
        second = create_password_reset_token(user.id, db_session)
        assert get_valid_reset_token(first, db_session) is None
        row = get_valid_reset_token(second, db_session)
        assert row is not None and row.token == link_tokens.digest(second)


class TestAuditTrail:
    def test_an_authenticated_change_is_audited_even_if_the_route_is_silent(
        self, real_client, db_session
    ):
        _user(db_session)
        token = sign_jwt("ops@example.com")
        response = real_client.post(
            "/api/v1/api-keys", headers=_bearer(token), json={"name": "ci"}
        )
        assert response.status_code == 201
        entry = (
            db_session.query(AuditLog)
            .filter(AuditLog.entity_type == "api_request")
            .filter(AuditLog.username == "ops@example.com")
            .one()
        )
        assert entry.entity_name == "/api/v1/api-keys"
        assert entry.result == "SUCCESS"
        assert entry.details["method"] == "POST"

    def test_a_refused_change_is_audited_as_a_failure(self, real_client, db_session):
        target = _user(db_session, "boss@example.com", admin=True)
        _user(db_session, "editor@example.com", roles=[SecurityRoles.EDIT_USER])
        real_client.delete(
            f"/api/v1/user/{target.id}",
            headers=_bearer(sign_jwt("editor@example.com")),
        )
        entry = (
            db_session.query(AuditLog)
            .filter(AuditLog.entity_type == "api_request")
            .filter(AuditLog.username == "editor@example.com")
            .one()
        )
        assert entry.result == "FAILURE"
        assert entry.entity_name == "/api/v1/user/{user_id}"

    def test_reads_and_anonymous_requests_are_not(self, real_client, db_session):
        _user(db_session)
        real_client.get(ME, headers=_bearer(sign_jwt("ops@example.com")))
        real_client.post("/api/v1/forgot-password", json={"email": "a@example.com"})
        assert (
            db_session.query(AuditLog)
            .filter(AuditLog.entity_type == "api_request")
            .count()
            == 0
        )

    def test_a_route_that_audits_itself_gets_no_second_entry(
        self, real_client, db_session
    ):
        """Deleting a user writes the route's own entry; the middleware then
        adds none (one row per change, not two)."""
        target = _user(db_session, "someone@example.com")
        _user(
            db_session,
            "boss@example.com",
            admin=True,
            roles=[SecurityRoles.DELETE_USER],
        )
        response = real_client.delete(
            f"/api/v1/user/{target.id}",
            headers=_bearer(sign_jwt("boss@example.com")),
        )
        assert response.status_code == 200, response.text
        rows = db_session.query(AuditLog).all()
        assert [
            row.entity_type for row in rows if row.entity_type == "api_request"
        ] == []
        assert any(row.action_type == "DELETE" for row in rows)
