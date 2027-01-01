# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A failed Ubuntu Pro attach (2026-12-28): on prod the automatic attach
failed on two hosts and nobody noticed for two days.  Now every attach
result is kept on the host, a failure is shown and retried once a day."""

import uuid
from datetime import datetime, timedelta
from unittest.mock import Mock

import pytest

from backend.api import message_handlers
from backend.api.handlers.os_hardware_handlers import handle_ubuntu_pro_update
from backend.api.host_utils import get_host_ubuntu_pro_info
from backend.persistence import models
from backend.services import ubuntu_pro_auto_attach as auto

HOST_ID = uuid.UUID("550e8400-e29b-41d4-a716-4466554400ac")
T0 = datetime(2026, 12, 28, 12, 0, 0)
ERROR = "Failed to attach Ubuntu Pro: Command timed out after 180 seconds"


@pytest.fixture
def host(session):
    row = models.Host(
        id=HOST_ID,
        fqdn="pro-fail.example.com",
        ipv4="192.168.1.79",
        active=True,
        platform="Ubuntu",
        platform_release="24.04",
        approval_status="approved",
    )
    session.add(row)
    session.add(
        models.UbuntuProSettings(
            organization_name="Example",
            master_key="C1234",
            auto_attach_enabled=True,
            created_at=T0,
            updated_at=T0,
        )
    )
    session.commit()
    return row


@pytest.fixture
def queued(monkeypatch):
    sent = []
    monkeypatch.setattr(auto.queue_ops, "enqueue_message", lambda **kw: sent.append(kw))
    return sent


@pytest.fixture
def clock(monkeypatch):
    now = {"t": T0}
    monkeypatch.setattr(auto, "_now", lambda: now["t"])
    return now


def _failed():
    return {
        "command_id": "c-1",
        "success": False,
        "result": {"output": "Command timed out after 180 seconds"},
        "error": ERROR,
        "command_type": "ubuntu_pro_attach",
    }


def _succeeded():
    return {
        "command_id": "c-2",
        "success": True,
        "result": {"output": "This machine is now attached"},
        "command_type": "ubuntu_pro_attach",
    }


def _accepted():
    return {
        "command_id": "c-3",
        "success": True,
        "result": {"accepted": True},
        "command_type": "ubuntu_pro_attach",
    }


def _report(attached):
    return {"os_info": {"ubuntu_pro": {"attached": attached, "services": []}}}


def _connection(host):
    connection = Mock()
    connection.host_id = host.id
    connection.hostname = host.fqdn
    return connection


# --- Recording -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_failed_attach_is_kept_on_the_host_via_the_result_route(
    session, host, clock
):
    await message_handlers.handle_command_result(session, _connection(host), _failed())
    session.refresh(host)
    assert host.ubuntu_pro_attach_failed_at == T0
    assert host.ubuntu_pro_attach_error == ERROR


def test_the_error_is_bounded_and_falls_back_to_the_output(session, host, clock):
    message = dict(_failed(), error="x" * 5000)
    assert auto.record_result(session, host.id, message)
    assert len(host.ubuntu_pro_attach_error) == auto.ERROR_MAX
    message = dict(_failed(), error=None)
    assert auto.record_result(session, host.id, message)
    assert host.ubuntu_pro_attach_error == "Command timed out after 180 seconds"
    assert auto.record_result(session, host.id, {"success": False})
    assert host.ubuntu_pro_attach_error is None
    assert host.ubuntu_pro_attach_failed_at == T0


def test_accepted_is_neither_a_success_nor_a_failure(session, host, clock):
    assert auto.record_result(session, host.id, _failed())
    assert not auto.record_result(session, host.id, _accepted())
    assert host.ubuntu_pro_attach_failed_at == T0  # still failed


def test_an_unknown_host_or_message_records_nothing(session, host):
    assert not auto.record_result(session, None, _failed())
    assert not auto.record_result(session, "no-such-host", _failed())
    assert not auto.record_result(session, host.id, None)


# --- Clearing ------------------------------------------------------------------


def test_a_successful_attach_clears_the_failure(session, host, clock):
    auto.record_result(session, host.id, _failed())
    assert auto.record_result(session, host.id, _succeeded())
    assert host.ubuntu_pro_attach_failed_at is None
    assert host.ubuntu_pro_attach_error is None


@pytest.mark.asyncio
async def test_a_report_that_says_attached_clears_the_failure(
    session, host, clock, queued
):
    auto.record_result(session, host.id, _failed())
    await handle_ubuntu_pro_update(session, Mock(), _report(True), host)
    assert host.ubuntu_pro_attach_failed_at is None
    assert host.ubuntu_pro_attach_error is None
    assert not queued


# --- Daily retry ---------------------------------------------------------------


async def _first_attach_fails(session, host, clock, queued):
    await handle_ubuntu_pro_update(session, Mock(), _report(False), host)
    assert len(queued) == 1
    auto.record_result(session, host.id, _failed())


@pytest.mark.asyncio
async def test_no_retry_23_hours_after_the_failure(session, host, clock, queued):
    await _first_attach_fails(session, host, clock, queued)
    clock["t"] = T0 + timedelta(hours=23)
    await handle_ubuntu_pro_update(session, Mock(), _report(False), host)
    assert len(queued) == 1


@pytest.mark.asyncio
async def test_one_retry_25_hours_after_the_failure_and_never_twice_a_day(
    session, host, clock, queued
):
    await _first_attach_fails(session, host, clock, queued)
    clock["t"] = T0 + timedelta(hours=25)
    await handle_ubuntu_pro_update(session, Mock(), _report(False), host)
    assert len(queued) == 2
    assert queued[1]["message_data"]["data"]["command_type"] == "ubuntu_pro_attach"
    assert host.ubuntu_pro_auto_attach_at == clock["t"]
    session.commit()
    retries = [a for a in session.query(models.AuditLog).all() if a.details]
    assert any(a.details.get("retry") is True for a in retries)
    assert all("C1234" not in str(a.details) for a in retries)

    # Reports keep coming the same day, before the retry's answer: no more.
    clock["t"] = T0 + timedelta(hours=30)
    await handle_ubuntu_pro_update(session, Mock(), _report(False), host)
    assert len(queued) == 2

    # The retry fails too: the next one waits a day from that failure.
    auto.record_result(session, host.id, _failed())
    clock["t"] = T0 + timedelta(hours=48)
    await handle_ubuntu_pro_update(session, Mock(), _report(False), host)
    assert len(queued) == 2
    clock["t"] = T0 + timedelta(hours=55)
    await handle_ubuntu_pro_update(session, Mock(), _report(False), host)
    assert len(queued) == 3


@pytest.mark.asyncio
async def test_a_host_detached_on_purpose_is_left_alone(session, host, clock, queued):
    await handle_ubuntu_pro_update(session, Mock(), _report(True), host)
    clock["t"] = T0 + timedelta(days=3)
    await handle_ubuntu_pro_update(session, Mock(), _report(False), host)
    assert not queued


@pytest.mark.asyncio
async def test_a_failed_manual_attach_waits_a_day_too(session, host, clock, queued):
    auto.record_result(session, host.id, _failed())  # Attach button, not us
    await handle_ubuntu_pro_update(session, Mock(), _report(False), host)
    assert not queued
    clock["t"] = T0 + timedelta(hours=25)
    await handle_ubuntu_pro_update(session, Mock(), _report(False), host)
    assert len(queued) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [("approval_status", "pending"),
                                         ("active", False)])  # fmt: skip
async def test_no_retry_for_a_host_not_approved_or_inactive(
    session, host, clock, queued, field, value
):
    await _first_attach_fails(session, host, clock, queued)
    setattr(host, field, value)
    clock["t"] = T0 + timedelta(hours=25)
    await handle_ubuntu_pro_update(session, Mock(), _report(False), host)
    assert len(queued) == 1


@pytest.mark.asyncio
async def test_no_retry_once_auto_attach_is_turned_off(session, host, clock, queued):
    await _first_attach_fails(session, host, clock, queued)
    session.query(models.UbuntuProSettings).first().auto_attach_enabled = False
    clock["t"] = T0 + timedelta(hours=25)
    await handle_ubuntu_pro_update(session, Mock(), _report(False), host)
    assert len(queued) == 1


# --- Shown -----------------------------------------------------------------------


def test_the_failure_is_in_the_hosts_ubuntu_pro_view(session, host, clock, monkeypatch):
    from backend.api import host_utils  # noqa: PLC0415

    auto.record_result(session, host.id, _failed())
    session.commit()
    monkeypatch.setattr(
        host_utils, "request_sessionmaker", lambda: (lambda: session_ctx(session))
    )
    view = get_host_ubuntu_pro_info(host.id)
    assert view["ubuntu_pro_attach_failed_at"] == "2026-12-28T12:00:00+00:00"
    assert view["ubuntu_pro_attach_error"] == ERROR


def test_failure_fields_are_empty_without_a_failure(host):
    assert auto.failure_fields(host) == {
        "ubuntu_pro_attach_failed_at": None,
        "ubuntu_pro_attach_error": None,
    }


class session_ctx:  # pylint: disable=invalid-name,too-few-public-methods
    """The test session as a context manager that does not close it."""

    def __init__(self, session):
        self.session = session

    def __enter__(self):
        return self.session

    def __exit__(self, *_exc):
        return False
