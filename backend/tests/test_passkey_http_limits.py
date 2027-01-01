# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Passkeys over HTTP: attempt limits, refusals and the admin edges.

The companion of test_passkey_http.py (same wiring, same software
authenticator): repeated bad passkey answers lock the account like bad
passwords do, a locked or deactivated account cannot sign in with its
passkey, a disabled (cloned) key is refused everywhere, the passwordless
path spots a clone too, and the policy endpoints refuse non-admins, bad
user ids and keep the grace period honest when the scope changes.
"""

# pylint: disable=missing-function-docstring,redefined-outer-name,unused-import

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from backend.persistence.models import MfaSettings, User
from backend.security.mfa_pending_guard import mfa_pending_guard
from backend.tests.test_passkey_http import (  # noqa: F401  (the fixture)
    EVIL,
    _login,
    _passkey_row,
    _passwordless,
    _register,
    _second_factor,
    _user,
    wire,
)


def _set_user(factory, **values):
    with factory() as session:
        row = session.query(User).one()
        for key, value in values.items():
            setattr(row, key, value)
        session.commit()


def _opt_in(client):
    on = client.put(
        "/api/auth/passkey-preferences", json={"passwordless_enabled": True}
    )
    assert on.status_code == 200, on.text


# ---------------------------------------------------------------------
# Attempt limits and account state
# ---------------------------------------------------------------------


def test_repeated_bad_passkey_answers_lock_the_account(wire):
    client, factory, _ = wire
    authenticator, _ = _register(client)
    codes = [
        _second_factor(client, authenticator, origin=EVIL).status_code for _ in range(5)
    ]
    # Four plain refusals, then the fifth failure locks (max 5, patched).
    assert codes[:4] == [401, 401, 401, 401]
    assert codes[4] == 423
    assert _user(factory).is_locked is True
    # Locked (and by now IP rate limited): the password step is refused.
    assert _login(client).status_code in (401, 423, 429)


def test_passwordless_failures_count_against_the_account(wire):
    client, factory, _ = wire
    authenticator, _ = _register(client)
    _opt_in(client)
    assert _passwordless(client, authenticator, origin=EVIL).status_code == 401
    assert _user(factory).failed_login_attempts == 1
    # A good sign-in afterwards clears the count.
    assert _passwordless(client, authenticator).status_code == 200
    assert _user(factory).failed_login_attempts == 0


def test_a_locked_account_cannot_sign_in_passwordless(wire):
    client, factory, _ = wire
    authenticator, _ = _register(client)
    _opt_in(client)
    # locked_at is stored naive UTC.
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    _set_user(factory, is_locked=True, locked_at=now)
    refused = _passwordless(client, authenticator)
    assert refused.status_code == 423
    assert "Authorization" not in refused.json()


def test_a_deactivated_account_cannot_sign_in_passwordless(wire):
    client, factory, _ = wire
    authenticator, _ = _register(client)
    _opt_in(client)
    _set_user(factory, active=False)
    refused = _passwordless(client, authenticator)
    assert refused.status_code == 401
    assert refused.json()["reason"] == "passkey_invalid"


def test_second_factor_options_need_a_live_pending_token(wire):
    client, _, _ = wire
    _register(client)
    refused = client.post(
        "/api/auth/mfa/passkey/options", json={"pending_token": "not-a-token"}
    )
    assert refused.status_code in (400, 401)
    assert "options" not in refused.json()


def test_second_factor_options_without_a_passkey(wire):
    client, factory, _ = wire
    _register(client)
    pending = _login(client).json()["pending_token"]
    # The passkey is removed by an admin reset between the two steps.
    user_id = str(_user(factory).id)
    client.post(f"/api/settings/sign-in-factors/{user_id}/reset")
    refused = client.post(
        "/api/auth/mfa/passkey/options", json={"pending_token": pending}
    )
    assert refused.status_code in (400, 401)


def test_a_pending_token_has_a_bounded_number_of_tries(wire):
    client, _, _ = wire
    authenticator, _ = _register(client)
    pending = _login(client).json()["pending_token"]

    def _try(origin):
        body = client.post(
            "/api/auth/mfa/passkey/options", json={"pending_token": pending}
        ).json()
        return client.post(
            "/api/auth/mfa/passkey/verify",
            json={
                "pending_token": pending,
                "challenge_id": body["challenge_id"],
                "credential": authenticator.get(body["options"], origin=origin),
            },
        )

    with patch.object(mfa_pending_guard, "max_attempts", 2):
        assert _try(EVIL).json()["reason"] == "passkey_invalid"
        assert _try(EVIL).json()["reason"] == "passkey_invalid"
        # Out of tries: even the right answer needs a fresh password step.
        spent = _try(None)
        assert spent.status_code == 401
        assert spent.json()["reason"] == "mfa_challenge_expired"


# ---------------------------------------------------------------------
# Cloned keys
# ---------------------------------------------------------------------


def test_passwordless_spots_a_clone_and_the_key_stays_disabled(wire):
    client, factory, alerts = wire
    authenticator, _ = _register(client, name="Pocket key")
    _opt_in(client)
    assert _passwordless(client, authenticator).status_code == 200
    assert _passwordless(client, authenticator).status_code == 200
    cloned = _passwordless(client, authenticator, counter=1)
    assert cloned.status_code == 401
    assert cloned.json()["reason"] == "passkey_cloned"
    assert alerts == ["Pocket key"]
    assert _passkey_row(factory).disabled_reason == "cloned"
    # The genuine key (counter moving on) is refused too: disabled is final
    # until the owner registers it again.  A disabled key no longer names
    # its account, so that failure counts per IP, not against the user.
    assert _passwordless(client, authenticator).status_code == 401
    assert _user(factory).failed_login_attempts == 1


def test_a_disabled_key_is_listed_as_disabled(wire):
    client, _, _ = wire
    authenticator, _ = _register(client)
    _second_factor(client, authenticator)
    _second_factor(client, authenticator)
    _second_factor(client, authenticator, counter=1)
    entry = client.get("/api/auth/passkeys").json()["passkeys"][0]
    flagged = {key: value for key, value in entry.items() if "disabled" in key}
    assert flagged and any(flagged.values())


# ---------------------------------------------------------------------
# Admin policy edges
# ---------------------------------------------------------------------


def test_policy_and_reset_need_an_admin(wire):
    client, factory, _ = wire
    _register(client)
    user_id = str(_user(factory).id)
    with patch("backend.api.passkey_admin._user_has_role", return_value=False):
        assert (
            client.put(
                "/api/settings/passkeys", json={"passwordless_policy": "forbidden"}
            ).status_code
            == 403
        )
        assert (
            client.post(f"/api/settings/sign-in-factors/{user_id}/reset").status_code
            == 403
        )
        # Anyone signed in can read the policy (the Profile page explains it).
        assert client.get("/api/settings/passkeys").status_code == 200
    assert client.get("/api/auth/passkeys").json()["passkeys"]


def test_reset_of_an_unknown_user(wire):
    client, _, _ = wire
    assert (
        client.post("/api/settings/sign-in-factors/not-a-uuid/reset").status_code == 404
    )
    assert (
        client.post(
            "/api/settings/sign-in-factors/00000000-0000-0000-0000-000000000000/reset"
        ).status_code
        == 404
    )


def _since(factory):
    with factory() as session:
        return session.query(MfaSettings).one().phishing_resistant_since


def _scope(client, scope):
    changed = client.put(
        "/api/settings/passkeys", json={"phishing_resistant_scope": scope}
    )
    assert changed.status_code == 200, changed.text


def test_widening_restarts_the_grace_period_and_narrowing_does_not(wire):
    client, factory, _ = wire
    _scope(client, "admins")
    first = _since(factory)
    assert first is not None
    with factory() as session:
        session.query(MfaSettings).one().phishing_resistant_since = first - timedelta(
            days=3
        )
        session.commit()
    backdated = _since(factory)
    _scope(client, "everyone")
    widened = _since(factory)
    assert widened > backdated
    _scope(client, "admins")
    assert _since(factory) == widened
    _scope(client, "off")
    assert _since(factory) is None


def test_the_tenant_policy_without_multitenancy_is_refused(wire):
    client, _, _ = wire
    body = client.get("/api/settings/passkeys").json()
    assert body["tenant_id"] is None
    assert body["tenant_passwordless_policy"] is None
    assert (
        client.put(
            "/api/settings/passkeys", json={"tenant_passwordless_policy": "inherit"}
        ).status_code
        == 400
    )
