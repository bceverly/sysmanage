# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Canary secrets through the real request paths (ROADMAP 28.5).

Each test hands a distinctive fake secret to a path that takes one -- a
sign-in, a password change, a password the policy refuses, the Ubuntu Pro
key -- and checks it is not in the response.  The same values are SEEDS of
scripts/scan_logs_for_secrets.py: `make scan-test-logs` runs the tests with
every log record captured and fails if any of them reached a log.
"""

import logging

import pytest

from backend.security.roles import SecurityRoles
from tests.test_sessions_28_5 import (  # pylint: disable=unused-import
    PASSWORD,
    _bearer,
    _user,
    real_client,
)
from backend.auth.auth_handler import sign_session

CANARY_PASSWORD = "canary-password-Q7v9w2x"
CANARY_PRO_KEY = "Ccanary9k2m4n6p8q0r2s4t6u8"


@pytest.fixture(autouse=True)
def _every_record(caplog):
    caplog.set_level(logging.DEBUG)


def _clean(response, caplog, *secrets):
    for secret in secrets:
        assert secret not in response.text
        assert secret not in caplog.text


def test_a_wrong_password_at_sign_in(real_client, db_session, caplog):
    _user(db_session)
    response = real_client.post(
        "/api/v1/login",
        json={"userid": "ops@example.com", "password": CANARY_PASSWORD},
    )
    assert response.status_code == 401
    _clean(response, caplog, CANARY_PASSWORD)


def test_a_password_change(real_client, db_session, caplog):
    _user(db_session)
    access, _ = sign_session("ops@example.com")
    response = real_client.put(
        "/api/v1/profile/password",
        headers=_bearer(access),
        json={
            "current_password": PASSWORD,
            "new_password": CANARY_PASSWORD + "-Aa1!",
            "confirm_password": CANARY_PASSWORD + "-Aa1!",
        },
    )
    assert response.status_code == 200
    _clean(response, caplog, CANARY_PASSWORD)


def test_a_refused_password_is_not_echoed(real_client, db_session, caplog):
    """A 422 used to carry each invalid field's input back to the client."""
    _user(db_session)
    access, _ = sign_session("ops@example.com")
    response = real_client.put(
        "/api/v1/profile/password",
        headers=_bearer(access),
        json={
            "current_password": PASSWORD,
            "new_password": "Qq1!",  # under the minimum length: 422
            "confirm_password": CANARY_PASSWORD,
        },
    )
    assert response.status_code == 422
    assert "Qq1!" not in response.text
    assert all("input" not in item for item in response.json()["detail"])
    _clean(response, caplog, CANARY_PASSWORD)


def test_the_ubuntu_pro_key(real_client, db_session, caplog):
    _user(
        db_session,
        roles=(SecurityRoles.CHANGE_UBUNTU_PRO_MASTER_KEY,),
    )
    access, _ = sign_session("ops@example.com")
    response = real_client.put(
        "/api/v1/ubuntu-pro/",
        headers=_bearer(access),
        json={"master_key": CANARY_PRO_KEY, "organization_name": "Acme"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["has_master_key"] is True
    again = real_client.get("/api/v1/ubuntu-pro/", headers=_bearer(access))
    _clean(response, caplog, CANARY_PRO_KEY)
    _clean(again, caplog, CANARY_PRO_KEY)
