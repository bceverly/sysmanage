# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Decisions of 2026-12-18 (ROADMAP 28.5, "Sessions and accounts"):

* an API key lives at most a year: none given means exactly a year, longer
  is refused, and the response says whether the upgrade set the date;
* a lockout from failed sign-ins does not stop the account's API keys, an
  administrator's lock does -- and that lock no longer runs out by itself
  or ends with a password reset.
"""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

from backend.api.api_keys import key_expiry
from backend.auth import api_key as api_key_auth
from backend.persistence.models import ApiKey, User
from backend.security.login_security import LoginSecurityValidator

NOW = datetime(2026, 12, 18, 12, 0, 0)


class TestKeyExpiry:
    def test_no_expiry_means_exactly_a_year(self):
        assert key_expiry(None, now=NOW) == NOW + timedelta(days=365)

    def test_an_expiry_within_a_year_is_kept(self):
        wanted = NOW + timedelta(days=30)
        assert key_expiry(wanted, now=NOW) == wanted

    def test_an_aware_expiry_is_stored_as_naive_utc(self):
        wanted = datetime(2027, 1, 1, 12, tzinfo=timezone(timedelta(hours=2)))
        assert key_expiry(wanted, now=NOW) == datetime(2027, 1, 1, 10)

    def test_a_year_and_a_few_hours_is_clamped_to_a_year(self):
        wanted = NOW + timedelta(days=365, hours=3)
        assert key_expiry(wanted, now=NOW) == NOW + timedelta(days=365)

    def test_more_than_a_year_is_refused(self):
        with pytest.raises(HTTPException) as caught:
            key_expiry(NOW + timedelta(days=400), now=NOW)
        assert caught.value.status_code == 422
        assert "one year" in caught.value.detail

    def test_the_past_is_refused(self):
        with pytest.raises(HTTPException) as caught:
            key_expiry(NOW - timedelta(minutes=1), now=NOW)
        assert caught.value.status_code == 422


class TestKeyCreation:
    def test_a_new_key_without_expiry_gets_a_year(self, client):
        response = client.post("/api/v1/api-keys", json={"name": "ci"})
        assert response.status_code == 201, response.text
        body = response.json()
        expires = datetime.fromisoformat(body["expires_at"])
        delta = expires - datetime.now(timezone.utc).replace(tzinfo=None)
        assert timedelta(days=364) < delta <= timedelta(days=365)
        assert body["expiry_backfilled"] is False

    def test_a_key_for_two_years_is_refused(self, client):
        far = (datetime.now(timezone.utc) + timedelta(days=730)).isoformat()
        response = client.post(
            "/api/v1/api-keys", json={"name": "ci", "expires_at": far}
        )
        assert response.status_code == 422

    def test_the_upgrade_flag_is_listed(self, client, db_session):
        client.post("/api/v1/api-keys", json={"name": "old"})
        row = db_session.query(ApiKey).one()
        row.expiry_backfilled = True
        db_session.commit()
        listed = client.get("/api/v1/api-keys").json()
        assert listed[0]["expiry_backfilled"] is True


def _user(db_session, **values):
    user = User(
        userid="locked@example.com",
        hashed_password="x",
        active=True,
        is_admin=False,
        **values,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


class TestLocks:
    def test_the_owner_rule(self):
        def owner(**values):
            base = {"active": True, "is_locked": False, "locked_by_admin": False}
            base.update(values)
            return type("U", (), base)()

        assert api_key_auth.owner_may_use_keys(owner()) is True
        assert api_key_auth.owner_may_use_keys(owner(is_locked=True)) is True
        assert (
            api_key_auth.owner_may_use_keys(owner(is_locked=True, locked_by_admin=True))
            is False
        )
        assert api_key_auth.owner_may_use_keys(owner(active=False)) is False

    def test_a_manual_lock_is_an_administrators_lock(self, db_session):
        user = _user(db_session)
        LoginSecurityValidator().lock_user_account(user, db_session)
        assert user.is_locked and user.locked_by_admin

    def test_a_lockout_from_failed_sign_ins_is_not(self, db_session):
        user = _user(db_session, failed_login_attempts=0)
        validator = LoginSecurityValidator()
        for _ in range(10):
            validator.record_failed_login_for_user(user, db_session)
        assert user.is_locked and not user.locked_by_admin

    def test_an_administrators_lock_does_not_run_out(self, db_session):
        long_ago = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=9)
        user = _user(
            db_session, is_locked=True, locked_by_admin=True, locked_at=long_ago
        )
        assert LoginSecurityValidator().is_user_account_locked(user) is True
        user.locked_by_admin = False
        assert LoginSecurityValidator().is_user_account_locked(user) is False

    def test_unlock_clears_it(self, db_session):
        user = _user(db_session)
        validator = LoginSecurityValidator()
        validator.lock_user_account(user, db_session)
        validator.unlock_user_account(user, db_session)
        assert not user.is_locked and not user.locked_by_admin


class TestOidcNeedsHttps:
    """ROADMAP 28.5 (decision 2026-12-18): an OIDC issuer (and discovery URL)
    must be https; refused at configuration time with a clear error."""

    @staticmethod
    def _check(**fields):
        from backend.api import external_idp  # noqa: PLC0415
        from backend.persistence import models  # noqa: PLC0415

        row = models.ExternalIdpProvider(name="p", enabled=True, **fields)
        external_idp._require_https_oidc(row)  # pylint: disable=protected-access

    def test_an_https_issuer_is_accepted(self):
        self._check(type="oidc", oidc_issuer_url="https://login.example.com")

    @pytest.mark.parametrize(
        "fields",
        [
            {"oidc_issuer_url": "http://login.example.com"},
            {"oidc_issuer_url": "  HTTP://login.example.com"},
            {
                "oidc_issuer_url": "https://login.example.com",
                "oidc_discovery_url": "http://login.example.com/.well-known/x",
            },
        ],
    )
    def test_plain_http_is_refused(self, fields):
        with pytest.raises(HTTPException) as caught:
            self._check(type="oidc", **fields)
        assert caught.value.status_code == 400
        assert "https://" in caught.value.detail

    def test_other_provider_types_are_not_checked(self):
        self._check(type="ldap", oidc_issuer_url="http://ignored")

    def test_a_provider_saved_with_http_cannot_start_a_sign_in(self, monkeypatch):
        from unittest.mock import MagicMock  # noqa: PLC0415

        from backend.api import external_idp  # noqa: PLC0415
        from backend.persistence import models  # noqa: PLC0415

        engine = MagicMock()
        row = models.ExternalIdpProvider(
            name="old", enabled=True, type="oidc", oidc_issuer_url="http://idp"
        )
        monkeypatch.setattr(external_idp, "_check_idp_module", lambda: engine)
        monkeypatch.setattr(external_idp, "_get_provider_or_404", lambda db, pid: row)
        with pytest.raises(HTTPException) as caught:
            external_idp.oidc_start("p", db=MagicMock())
        assert caught.value.status_code == 400
        engine.build_oidc_authorization_url.assert_not_called()
