# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Four-eyes for fleet-wide power (ROADMAP 28.5, Enterprise backup_ops_engine):
with the tenant's setting on, a command aimed at more hosts at once than its
threshold waits for a second person holding the command's role, and
approving it performs exactly what was asked."""

# pylint: disable=redefined-outer-name,unused-argument

import contextlib
import json
import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.api import backups_four_eyes as eyes_api
from backend.api import fleet as fleet_api
from backend.api.updates import execution_routes as updates_api
from backend.api.updates import os_upgrade_routes as os_api
from backend.api.updates.models import UpdateExecutionRequest, UpdateTarget
from backend.persistence import models
from backend.security.roles import SecurityRoles
from backend.services import backup_four_eyes as four_eyes
from backend.services import backup_jobs as jobs
from backend.services import fleet_four_eyes
from tests.test_backups_api import _status


def _person(userid, *roles):
    return SimpleNamespace(
        id=uuid.uuid4(), userid=userid, has_role=lambda r: r in roles
    )


RUNNER = SecurityRoles.RUN_SCRIPT
UPDATER = SecurityRoles.APPLY_SOFTWARE_UPDATE
ALICE = _person(
    "alice@example.com", RUNNER, UPDATER, SecurityRoles.APPLY_HOST_OS_UPGRADE
)
BOB = _person("bob@example.com", RUNNER, UPDATER, SecurityRoles.APPLY_HOST_OS_UPGRADE)
CAROL = _person("carol@example.com", SecurityRoles.RESTORE_FILES)  # not RUN_SCRIPT
ADMIN = _person("sec@example.com", SecurityRoles.EDIT_USER_SECURITY_ROLES)


@pytest.fixture
def ops_engine(monkeypatch):
    from tests._engine_loader import (  # pylint: disable=import-outside-toplevel
        require_engine,
    )

    eng = require_engine("backup_ops_engine")
    monkeypatch.setattr(four_eyes, "engine", lambda: eng)
    return eng


@pytest.fixture
def setting(monkeypatch):
    stored = {fleet_four_eyes.SETTING: True, fleet_four_eyes.HOSTS_SETTING: 3}
    monkeypatch.setattr(fleet_four_eyes, "_get", stored.get)
    monkeypatch.setattr(fleet_four_eyes, "_set", lambda k, v: stored.update({k: v}))
    return stored


@pytest.fixture
def queued():
    """Every command the fleet routes enqueue: (host_id, message)."""
    calls = []

    def fake(**kwargs):
        calls.append((kwargs["host_id"], kwargs["message_data"]))
        return str(uuid.uuid4())

    with patch.object(fleet_api.queue_ops, "enqueue_message", side_effect=fake):
        yield calls


@pytest.fixture
def audited():
    entries = []
    real = fleet_four_eyes.AuditService.log

    def spy(*args, **kwargs):
        entries.append(kwargs)
        return real(*args, **kwargs)

    with patch.object(fleet_four_eyes.AuditService, "log", side_effect=spy):
        yield entries


def _hosts(session, count, platform="Linux"):
    rows = []
    for i in range(count):
        host = models.Host(
            id=uuid.uuid4(),
            fqdn=f"h{i}-{uuid.uuid4().hex[:6]}.example.com",
            active=True,
            approval_status="approved",
            platform=platform,
        )
        session.add(host)
        rows.append(host)
    session.commit()
    return rows


def _shell(command="uptime"):
    return fleet_api.ShellCommandRequest(command=command)


def _request(session, held):
    return session.get(models.BackupRestoreRequest, uuid.UUID(held["request_id"]))


# --- when it holds ------------------------------------------------------------


def test_a_command_above_the_threshold_waits(session, ops_engine, setting, queued):
    _hosts(session, 4)
    held = fleet_api.broadcast_shell_command(_shell(), session, None, ALICE)
    assert held["status"] == four_eyes.AWAITING
    assert held["kind"] == fleet_four_eyes.FLEET_SHELL and held["hosts"] == 4
    assert queued == []  # nothing reached any host
    request = _request(session, held)
    assert request.host_id is None and request.status == "pending"
    assert request.requested_by == ALICE.userid


def test_at_or_below_the_threshold_it_goes_ahead(session, ops_engine, setting, queued):
    _hosts(session, 3)  # threshold 3: at it, not above
    out = fleet_api.broadcast_shell_command(_shell(), session, None, ALICE)
    assert out["status"] == "broadcast" and out["sent_to"] == 3
    assert len(queued) == 3


def test_one_host_is_never_held(session, ops_engine, setting, queued):
    setting[fleet_four_eyes.HOSTS_SETTING] = 1
    _hosts(session, 1)
    out = fleet_api.broadcast_shell_command(_shell(), session, None, ALICE)
    assert out["sent_to"] == 1
    assert not fleet_four_eyes.needs_approval(ops_engine, 1)


def test_with_the_setting_off_nothing_waits(session, ops_engine, setting, queued):
    setting[fleet_four_eyes.SETTING] = False
    _hosts(session, 6)
    out = fleet_api.broadcast_shell_command(_shell(), session, None, ALICE)
    assert out["sent_to"] == 6


def test_without_the_engine_nothing_waits(session, monkeypatch, setting, queued):
    monkeypatch.setattr(four_eyes, "engine", lambda: None)
    _hosts(session, 6)
    out = fleet_api.broadcast_shell_command(_shell(), session, None, ALICE)
    assert out["sent_to"] == 6


def test_the_engine_decides(ops_engine):
    assert ops_engine.fleet_needs_approval(True, 11, 10) is True
    assert ops_engine.fleet_needs_approval(True, 10, 10) is False
    assert ops_engine.fleet_needs_approval(False, 500, 10) is False


def test_the_setting_is_off_with_ten_hosts_until_changed(monkeypatch):
    stored = {}
    monkeypatch.setattr(four_eyes, "_tenant", lambda: None)
    monkeypatch.setattr(fleet_four_eyes.settings_service, "get_setting", stored.get)
    monkeypatch.setattr(
        fleet_four_eyes.settings_service,
        "set_setting",
        lambda k, v: stored.update({k: v}),
    )
    assert fleet_four_eyes.settings() == {"enabled": False, "hosts": 10, "window": 10}
    fleet_four_eyes.set_settings(True, 0)  # clamped: one host is never held
    assert fleet_four_eyes.settings() == {"enabled": True, "hosts": 1, "window": 10}


# --- approving ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_requester_cannot_approve_and_others_need_the_role(
    session, ops_engine, setting, queued
):
    _hosts(session, 4)
    rid = fleet_api.broadcast_shell_command(_shell(), session, None, ALICE)[
        "request_id"
    ]
    assert await _status(lambda: eyes_api.approve_restore(rid, session, ALICE)) == 403
    assert await _status(lambda: eyes_api.approve_restore(rid, session, CAROL)) == 403
    assert queued == []
    eyes_api.approve_restore(rid, session, BOB)
    assert await _status(lambda: eyes_api.approve_restore(rid, session, BOB)) == 409


def test_approval_sends_exactly_what_was_asked(
    session, ops_engine, setting, queued, audited
):
    asked = {str(h.id) for h in _hosts(session, 4)}
    held = fleet_api.broadcast_shell_command(
        _shell("systemctl restart nginx"), session, None, ALICE
    )
    _hosts(session, 2)  # hosts added after the request are not in it
    out = eyes_api.approve_restore(held["request_id"], session, BOB)

    assert out["status"] == "approved" and out["result"]["sent_to"] == 4
    assert {host_id for host_id, _m in queued} == asked
    params = queued[0][1]["data"]["parameters"]
    assert params["command"] == "systemctl restart nginx"
    request = _request(session, held)
    assert request.status == "approved" and request.decided_by == BOB.userid
    assert request.run_id is None
    texts = [e["description"] for e in audited]
    assert "Fleet-wide command requested; waits for a second approver" in texts
    approved = [e for e in audited if e["description"].endswith("approved and sent")]
    assert approved[0]["details"]["requested_by"] == ALICE.userid
    assert approved[0]["username"] == BOB.userid


def test_a_deleted_host_is_skipped_on_approval(session, ops_engine, setting, queued):
    hosts = _hosts(session, 5)
    held = fleet_api.broadcast_command(
        fleet_api.CommandRequest(command_type="get_system_info"), session, None, ALICE
    )
    session.delete(hosts[0])
    session.commit()
    out = eyes_api.approve_restore(held["request_id"], session, BOB)
    assert out["result"]["sent_to"] == 4
    assert str(hosts[0].id) not in {host_id for host_id, _m in queued}


@pytest.mark.asyncio
async def test_a_platform_command_waits_and_404s_without_hosts(
    session, ops_engine, setting, queued
):
    _hosts(session, 4, platform="FreeBSD")
    body = fleet_api.CommandRequest(command_type="get_system_info")
    held = fleet_api.send_command_to_platform("FreeBSD", body, session, None, ALICE)
    assert held["status"] == four_eyes.AWAITING
    stored = json.loads(_request(session, held).body)["request"]
    assert stored["platform"] == "FreeBSD" and len(stored["host_ids"]) == 4
    out = eyes_api.approve_restore(held["request_id"], session, BOB)
    assert out["result"]["platform"] == "FreeBSD" and len(queued) == 4
    assert (
        await _status(
            lambda: fleet_api.send_command_to_platform(
                "Plan9", body, session, None, ALICE
            )
        )
        == 404
    )


@pytest.mark.asyncio
async def test_an_old_request_expires(session, ops_engine, setting, queued):
    _hosts(session, 4)
    held = fleet_api.broadcast_shell_command(_shell(), session, None, ALICE)
    request = _request(session, held)
    request.requested_at = jobs.now() - timedelta(
        hours=ops_engine.REQUEST_TTL_HOURS + 1
    )
    session.commit()
    assert (
        await _status(
            lambda: eyes_api.approve_restore(held["request_id"], session, BOB)
        )
        == 409
    )
    assert queued == []
    listed = eyes_api.get_four_eyes(session, BOB)["requests"]
    assert listed[0]["status"] == "expired" and listed[0]["fleet"] is True


@pytest.mark.asyncio
async def test_reject_and_withdraw_are_audited(
    session, ops_engine, setting, queued, audited
):
    _hosts(session, 4)
    first = fleet_api.broadcast_shell_command(_shell(), session, None, ALICE)
    second = fleet_api.broadcast_shell_command(_shell(), session, None, ALICE)
    reason = eyes_api.RejectBody(reason="not today")
    assert (
        await _status(
            lambda: eyes_api.reject_restore(first["request_id"], reason, session, CAROL)
        )
        == 403
    )
    with patch.object(eyes_api, "_audit") as audit:
        eyes_api.reject_restore(first["request_id"], reason, session, BOB)
        eyes_api.withdraw_restore(second["request_id"], session, ALICE)
    texts = [call.args[5] for call in audit.call_args_list]
    assert texts == [
        "Fleet-wide command request rejected",
        "Fleet-wide command request withdrawn",
    ]
    assert audit.call_args_list[0].args[6]["kind"] == fleet_four_eyes.FLEET_SHELL
    assert queued == []


def test_the_card_says_who_may_approve(session, ops_engine, setting, queued):
    _hosts(session, 4)
    fleet_api.broadcast_shell_command(_shell(), session, None, ALICE)
    view = eyes_api.get_four_eyes(session, CAROL)
    row = view["requests"][0]
    assert row["fleet"] is True and row["can_approve"] is False
    assert row["name"] == "uptime" and row["hosts"] == 4
    assert row["host_id"] is None
    assert view["fleet"]["enabled"] is True and view["fleet"]["hosts"] == 3
    assert eyes_api.get_four_eyes(session, BOB)["requests"][0]["can_approve"] is True


@pytest.mark.asyncio
async def test_the_fleet_setting_needs_the_security_role(session, ops_engine, setting):
    body = eyes_api.FleetFourEyesBody(enabled=True, hosts=25)
    assert (
        await _status(lambda: eyes_api.put_fleet_four_eyes(body, session, ALICE)) == 403
    )
    with patch.object(eyes_api, "_audit") as audit:
        assert eyes_api.put_fleet_four_eyes(body, session, ADMIN) == {
            "enabled": True,
            "hosts": 25,
            "window": 10,
        }
    assert audit.call_args.args[6]["after"] == {
        "enabled": True,
        "hosts": 25,
        "window": 10,
    }


# --- updates and OS upgrades ---------------------------------------------------


def _bound(session):
    @contextlib.contextmanager
    def factory():
        yield session

    return patch.object(updates_api, "request_sessionmaker", lambda: factory)


def _pending(session, host, name, manager="apt"):
    session.add(
        models.PackageUpdate(
            host_id=host.id,
            package_name=name,
            current_version="1.0",
            available_version="1.1",
            package_manager=manager,
            update_type="security",
            discovered_at=datetime(2026, 12, 1),
            created_at=datetime(2026, 12, 1),
            updated_at=datetime(2026, 12, 1),
        )
    )


def test_a_bulk_update_waits_and_approval_runs_the_same_targets(
    session, ops_engine, setting
):
    hosts = _hosts(session, 4)
    for host in hosts:
        _pending(session, host, "nginx")
        _pending(session, host, "curl")
    session.commit()
    targets = [UpdateTarget(host_id=str(hosts[0].id), package_names=["curl"])] + [
        UpdateTarget(host_id=str(h.id), package_names=["nginx"]) for h in hosts[1:]
    ]
    request = UpdateExecutionRequest(targets=targets)
    sent = []
    with _bound(session), patch.object(
        updates_api, "load_user_on_main", lambda _u: ALICE
    ), patch.object(
        updates_api.queue_ops,
        "enqueue_message",
        side_effect=lambda **k: sent.append(k),
    ):
        held = updates_api.execute_updates(request, None, ALICE.userid)
        assert held["status"] == four_eyes.AWAITING and held["hosts"] == 4
        assert sent == []
        out = eyes_api.approve_restore(held["request_id"], session, BOB)
    by_host = {
        str(k["host_id"]): [
            p["package_name"]
            for p in k["message_data"]["data"]["parameters"]["packages"]
        ]
        for k in sent
    }
    assert by_host[str(hosts[0].id)] == ["curl"]  # each host its own packages
    assert all(by_host[str(h.id)] == ["nginx"] for h in hosts[1:])
    assert len(out["result"]["results"]) == 4


def test_a_small_update_goes_ahead(session, ops_engine, setting):
    hosts = _hosts(session, 2)
    for host in hosts:
        _pending(session, host, "nginx")
    session.commit()
    sent = []
    with _bound(session), patch.object(
        updates_api, "load_user_on_main", lambda _u: ALICE
    ), patch.object(
        updates_api.queue_ops,
        "enqueue_message",
        side_effect=lambda **k: sent.append(k),
    ):
        out = updates_api.execute_updates(
            UpdateExecutionRequest(
                host_ids=[str(h.id) for h in hosts], package_names=["nginx"]
            ),
            None,
            ALICE.userid,
        )
    assert [r["success"] for r in out["results"]] == [True, True]
    assert len(sent) == 2


@pytest.mark.asyncio
async def test_an_os_upgrade_waits_and_needs_its_own_role(session, ops_engine, setting):
    hosts = _hosts(session, 4)
    request = UpdateExecutionRequest(
        targets=[
            UpdateTarget(host_id=str(h.id), package_managers=["ubuntu-release"])
            for h in hosts
        ]
    )

    @contextlib.contextmanager
    def factory():
        yield session

    with patch.object(os_api, "request_sessionmaker", lambda: factory), patch.object(
        os_api, "load_user_on_main", lambda _u: ALICE
    ):
        held = os_api.execute_os_upgrades(request, None, ALICE.userid)
    assert held["kind"] == fleet_four_eyes.OS_UPGRADE and held["hosts"] == 4
    updater_only = _person("dave@example.com", UPDATER)
    assert (
        await _status(
            lambda: eyes_api.approve_restore(held["request_id"], session, updater_only)
        )
        == 403
    )
