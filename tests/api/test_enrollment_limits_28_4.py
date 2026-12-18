# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""ROADMAP 28.4, Bryan's decisions of 2026-12-18 on enrollment:

* an admin-made enrollment token with no lifetime given expires in 30 days;
  "never" is still possible, but only when asked for;
* credential-less registrations stop adding pending hosts once
  ``security.max_pending_registrations`` (default 500) hosts wait for
  approval: 429 and a log line.
"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

from backend.api import message_handlers_core, message_handlers_heartbeat
from backend.api.provisioning_bundle import _expires_at
from backend.persistence.models import Host
from backend.security import pending_cap
from backend.services import enrollment_service


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


# --- token lifetime ----------------------------------------------------------


@pytest.mark.parametrize("blank", [None, 0])
def test_a_token_with_no_lifetime_expires_in_30_days(blank):
    expires = enrollment_service.token_expiry(blank)
    assert timedelta(days=29, hours=23) < expires - _now() <= timedelta(days=30)


def test_never_is_explicit():
    assert enrollment_service.token_expiry(None, never_expires=True) is None
    assert enrollment_service.token_expiry(7, never_expires=True) is None


def test_a_given_lifetime_is_kept():
    assert enrollment_service.token_expiry(7) - _now() <= timedelta(days=7)


@pytest.mark.parametrize("days", [3651, -1])
def test_an_out_of_range_lifetime_is_refused(days):
    with pytest.raises(ValueError):
        enrollment_service.token_expiry(days)
    with pytest.raises(HTTPException) as refused:
        _expires_at(days)
    assert refused.value.status_code == 400


def test_the_provisioning_and_first_boot_helper_defaults_too():
    assert _expires_at(None) is not None
    assert _expires_at(None, True) is None


# --- pending-host cap --------------------------------------------------------


def _pending(session, count, prefix="p"):
    for number in range(count):
        session.add(
            Host(
                fqdn=f"{prefix}{number}.example.com",
                active=True,
                approval_status="pending",
                last_access=datetime.now(timezone.utc),
            )
        )
    session.commit()


def _register(client, name):
    return client.post(
        "/api/host/register",
        json={"active": True, "fqdn": name, "hostname": name.split(".")[0],
              "ipv4": "192.0.2.10"},  # fmt: skip
    )


@pytest.fixture(autouse=True)
def _fresh_log_window():
    pending_cap.reset_for_tests()
    yield
    pending_cap.reset_for_tests()


def test_registrations_past_the_cap_get_429(client, session):
    _pending(session, 3)
    with patch.object(pending_cap, "max_pending", return_value=3), patch.object(
        pending_cap.logger, "warning"
    ) as warned:
        refused = _register(client, "flood1.example.com")
        again = _register(client, "flood2.example.com")
    assert refused.status_code == 429 and again.status_code == 429
    assert refused.headers["Retry-After"] == str(pending_cap.RETRY_AFTER_SECONDS)
    assert session.query(Host).filter(Host.fqdn.like("flood%")).count() == 0
    warned.assert_called_once()  # logged once per window, not per attempt


def test_under_the_cap_a_registration_is_made(client, session):
    _pending(session, 2)
    with patch.object(pending_cap, "max_pending", return_value=3):
        made = _register(client, "fits.example.com")
    assert made.status_code == 200 and made.json()["id"]


def test_approved_hosts_do_not_count(client, session):
    _pending(session, 3)
    for host in session.query(Host).all():
        host.approval_status = "approved"
    session.commit()
    with patch.object(pending_cap, "max_pending", return_value=3):
        assert _register(client, "ok.example.com").status_code == 200


def test_zero_turns_the_cap_off(client, session):
    _pending(session, 3)
    with patch.object(pending_cap, "max_pending", return_value=0):
        assert _register(client, "nocap.example.com").status_code == 200


def test_an_existing_host_is_never_refused_by_the_cap(client, session):
    _pending(session, 3)
    with patch.object(pending_cap, "max_pending", return_value=3):
        reply = _register(client, "p0.example.com")
    assert reply.status_code == 200


@pytest.mark.parametrize(
    "raw, expected",
    [(None, 500), (25, 25), (0, 0), (-1, 500), ("9", 500), (True, 500)],
)
def test_the_setting(raw, expected):
    security = {} if raw is None else {"max_pending_registrations": raw}
    with patch("backend.config.config.get_config", return_value={"security": security}):
        assert pending_cap.max_pending() == expected


def test_system_info_for_a_new_host_is_refused_over_the_cap(session):
    _pending(session, 3)
    claim = SimpleNamespace(host=None)
    with patch.object(pending_cap, "max_pending", return_value=3):
        refusal = message_handlers_core._pending_cap_refusal(  # pylint: disable=protected-access
            session, claim, "new.example.com", None
        )
        known = message_handlers_core._pending_cap_refusal(  # pylint: disable=protected-access
            session, claim, "p1.example.com", None
        )
        child = message_handlers_core._pending_cap_refusal(  # pylint: disable=protected-access
            session, claim, "new.example.com", "auto-approve"
        )
    assert refusal["error_type"] == "too_many_pending_hosts"
    assert known is None and child is None


def test_a_heartbeat_does_not_create_a_host_over_the_cap():
    connection = SimpleNamespace(hostname="hb.example.com", ipv4="192.0.2.1",
                                 ipv6="::1", host_id=None)  # fmt: skip
    with patch(
        "backend.persistence.partitions.tenant_engine_for_host", return_value=None
    ), patch.object(pending_cap, "over_cap", return_value=True), patch.object(
        message_handlers_heartbeat, "_create_host_from_heartbeat"
    ) as create:
        made = message_handlers_heartbeat._handle_unknown_host(  # pylint: disable=protected-access
            MagicMock(), connection, {}
        )
    assert made == 0
    create.assert_not_called()
