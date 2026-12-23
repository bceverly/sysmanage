# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""passkey_policy and passkey_alerts: who the phishing-resistant requirement
covers and by when, the passwordless policy per tenant (strictest wins),
what the password sign-in's second step offers, the code methods a covered
user may still type, and the cloned-key alert."""

# pylint: disable=missing-function-docstring,redefined-outer-name

import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pyotp
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.persistence.models import (
    MfaEmailChallenge,
    MfaSettings,
    SINGLETON_MFA_SETTINGS_ID,
    User,
    UserMfaEnrollment,
    UserPasskey,
    UserPasskeyPreference,
)
from backend.services import mfa_service, passkey_alerts
from backend.services import passkey_policy as pp

NOW = datetime(2026, 12, 22, 12, 0, 0)


def _settings(**kw):
    base = {
        "phishing_resistant_scope": "off",
        "phishing_resistant_grace_days": 14,
        "phishing_resistant_since": None,
        "passwordless_policy": "allowed",
    }
    base.update(kw)
    return SimpleNamespace(**base)


def _person(admin=False, created=datetime(2026, 1, 1), userid="u@example.com"):
    return SimpleNamespace(
        id=uuid.uuid4(), is_admin=admin, created_at=created, userid=userid
    )


@pytest.mark.parametrize(
    "scope,admin,expected",
    [
        ("off", True, False),
        ("admins", True, True),
        ("admins", False, False),
        ("everyone", False, True),
        (None, True, False),
    ],
)
def test_scope(scope, admin, expected):
    assert (
        pp.in_scope(_settings(phishing_resistant_scope=scope), _person(admin))
        is expected
    )


def test_deadline_runs_from_the_latest_start():
    settings = _settings(
        phishing_resistant_scope="everyone",
        phishing_resistant_since=datetime(2026, 12, 1),
        phishing_resistant_grace_days=10,
    )
    assert pp.deadline(settings, _person()) == datetime(2026, 12, 11)
    # A newer account gets its own full grace period.
    assert pp.deadline(settings, _person(created=datetime(2026, 12, 5))) == datetime(
        2026, 12, 15
    )
    # An administrator's reset restarts it.
    assert pp.deadline(settings, _person(), datetime(2026, 12, 20)) == datetime(
        2026, 12, 30
    )
    assert pp.deadline(_settings(), _person()) is None
    zero = _settings(
        phishing_resistant_scope="everyone", phishing_resistant_grace_days=None
    )
    assert pp.deadline(zero, _person()) == datetime(2026, 1, 15)


def test_policy_for_user_takes_the_strictest_tenant():
    settings = _settings(passwordless_policy="allowed")
    with patch.object(pp, "_user_tenant_ids", return_value=[]):
        assert pp.policy_for_user(settings, "u") == "allowed"
    tenants = {"a": None, "b": "required", "c": "forbidden"}
    with patch.object(pp, "tenant_policy", side_effect=tenants.get):
        with patch.object(pp, "_user_tenant_ids", return_value=["a", "b"]):
            assert pp.policy_for_user(settings, "u") == "required"
        with patch.object(pp, "_user_tenant_ids", return_value=["a", "b", "c"]):
            assert pp.policy_for_user(settings, "u") == "forbidden"
        # A tenant without its own setting follows the server's.
        with patch.object(pp, "_user_tenant_ids", return_value=["a"]):
            assert pp.policy_for_user(
                _settings(passwordless_policy="forbidden"), "u"
            ) == ("forbidden")
    assert pp.policy_for_user(_settings(passwordless_policy="bogus"), "u") == "allowed"


def test_tenant_policy_ignores_unknown_values():
    with patch(
        "backend.config.settings_service.get_tenant_setting", return_value="Required"
    ):
        assert pp.tenant_policy("t") == "required"
    with patch("backend.config.settings_service.get_tenant_setting", return_value="x"):
        assert pp.tenant_policy("t") is None


def test_no_tenants_without_multitenancy():
    with patch("backend.config.config.is_multitenancy_enabled", return_value=False):
        assert pp._user_tenant_ids("u") == []  # pylint: disable=protected-access


# ---------------------------------------------------------------------
# With a database
# ---------------------------------------------------------------------


@pytest.fixture
def db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'pp.db'}")
    User.metadata.create_all(
        engine,
        tables=[
            User.__table__,
            UserMfaEnrollment.__table__,
            MfaSettings.__table__,
            MfaEmailChallenge.__table__,
            UserPasskey.__table__,
            UserPasskeyPreference.__table__,
        ],
    )
    session = sessionmaker(bind=engine, autoflush=False)()
    session.add(MfaSettings(id=SINGLETON_MFA_SETTINGS_ID))
    session.commit()
    with patch.object(pp, "_user_tenant_ids", return_value=[]):
        yield session
    session.close()
    engine.dispose()


def _user(db, admin=True):
    user = User(
        id=uuid.uuid4(),
        userid=f"{uuid.uuid4().hex[:8]}@example.com",
        active=True,
        is_admin=admin,
        created_at=datetime(2026, 1, 1),
    )
    db.add(user)
    db.commit()
    return user


def _passkey(db, user, disabled=False):
    db.add(
        UserPasskey(
            user_id=user.id,
            name="k",
            credential_id=uuid.uuid4().hex,
            public_key="pk",
            transports=[],
            created_at=NOW,
            disabled_at=NOW if disabled else None,
        )
    )
    db.commit()


def _enroll(db, user):
    secret = pyotp.random_base32()
    db.add(
        UserMfaEnrollment(
            user_id=user.id,
            totp_secret_encrypted=mfa_service.encrypt_secret(secret),
            backup_codes_hashed=mfa_service.hash_backup_codes(["AAAA-BBBB"]),
            confirmed_at=NOW,
        )
    )
    db.commit()
    return secret


def _require(db, scope="admins", since=None, grace=14):
    row = mfa_service.get_settings(db)
    row.phishing_resistant_scope = scope
    row.phishing_resistant_since = since or datetime.utcnow()
    row.phishing_resistant_grace_days = grace
    db.commit()


def test_gate_without_any_factor(db):
    assert pp.login_gate(db, _user(db)) == pp.LoginGate()


def test_gate_offers_passkey_first_then_the_codes(db):
    user = _user(db)
    _enroll(db, user)
    _passkey(db, user)
    gate = pp.login_gate(db, user)
    assert gate.mfa_required
    assert gate.methods == ["passkey", "totp", "backup_code", "email_otp"]


def test_gate_with_only_a_disabled_passkey_still_needs_a_second_step(db):
    user = _user(db)
    _passkey(db, user, disabled=True)
    assert pp.login_gate(db, user).methods == ["backup_code", "email_otp"]
    assert pp.has_second_factor(db, user.id) is True


def test_gate_under_the_requirement(db):
    user = _user(db)
    _enroll(db, user)
    _require(db, since=datetime.utcnow())
    # In grace: still the authenticator app, but never an emailed code.
    assert pp.login_gate(db, user).methods == ["totp", "backup_code"]
    _require(db, since=datetime.utcnow() - timedelta(days=30))
    assert pp.login_gate(db, user).refuse == pp.REFUSE_PASSKEY_REQUIRED
    _passkey(db, user)
    assert pp.login_gate(db, user).methods == ["passkey", "backup_code"]
    # Non-administrators are not covered by "admins".
    assert pp.login_gate(db, _user(db, admin=False)) == pp.LoginGate()


def test_restart_grace_after_a_reset(db):
    user = _user(db)
    _require(db, since=datetime.utcnow() - timedelta(days=30))
    assert pp.overdue(db, mfa_service.get_settings(db), user)
    pp.restart_grace(db, user.id)
    db.commit()
    assert not pp.overdue(db, mfa_service.get_settings(db), user)
    assert pp.preference(db, user.id) is False


def test_covered_users_with_a_passkey_type_backup_codes_only(db):
    user = _user(db)
    secret = _enroll(db, user)
    _passkey(db, user)
    _require(db)
    allowed = pp.code_methods_allowed(db, mfa_service.get_settings(db), user)
    assert allowed == {"backup_code"}
    totp = pyotp.TOTP(secret).now()
    assert mfa_service.verify_user_code(db, user.id, totp, allowed=allowed) == (
        False,
        None,
    )
    assert mfa_service.verify_user_code(db, user.id, "AAAA-BBBB", allowed=allowed) == (
        True,
        "backup_code",
    )


def test_email_code_without_an_authenticator_app(db):
    user = _user(db)
    _passkey(db, user)
    with patch.object(mfa_service, "generate_email_otp_code", return_value="123456"):
        mfa_service.request_email_otp(
            db, user.id, user.userid, email_send_fn=lambda **_kw: True
        )
    db.commit()
    assert mfa_service.verify_user_code(db, user.id, "123456", allowed=set()) == (
        False,
        None,
    )
    assert mfa_service.verify_user_code(db, user.id, "123456") == (True, "email_otp")


def test_passwordless_enabled(db):
    user = _user(db)
    settings = mfa_service.get_settings(db)
    assert pp.passwordless_enabled(db, settings, user) is False
    pp.set_preference(db, user.id, True)
    db.commit()
    assert pp.passwordless_enabled(db, settings, user) is True
    settings.passwordless_policy = "forbidden"
    assert pp.passwordless_enabled(db, settings, user) is False
    settings.passwordless_policy = "required"
    pp.set_preference(db, user.id, False)
    assert pp.passwordless_enabled(db, settings, user) is True


# ---------------------------------------------------------------------
# The cloned-key alert
# ---------------------------------------------------------------------


def test_clone_alert_goes_to_the_owner_and_each_admin_once(db):
    owner = _user(db, admin=False)
    admin = _user(db, admin=True)
    _user(db, admin=True).active = False
    db.commit()
    sent = []
    count = passkey_alerts.notify_clone(
        db,
        owner,
        SimpleNamespace(id="p", name="Desk key"),
        email_send_fn=lambda **kw: sent.append(kw) or True,
    )
    assert count == 2
    assert [kw["to_addresses"] for kw in sent] == [[owner.userid], [admin.userid]]
    assert "Desk key" in sent[0]["body"] and owner.userid in sent[0]["body"]


def test_clone_alert_never_raises(db):
    def _boom(**_kw):
        raise OSError("smtp down")

    owner = _user(db)
    assert (
        passkey_alerts.notify_clone(db, owner, SimpleNamespace(id="p", name="k"), _boom)
        == 0
    )
