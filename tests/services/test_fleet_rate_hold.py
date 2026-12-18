# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The rate-based hold (ROADMAP 28.5, Bryan 2026-12-18): with fleet four-eyes
on, a person or API key sending commands through per-host routes to more
distinct hosts in the window than the threshold is held for a second approver
-- the request that crosses it and the ones after -- not refused.  The count
is in the database; approving replays the request as the approver."""

# pylint: disable=redefined-outer-name,unused-argument

import uuid
from datetime import timedelta
from unittest.mock import patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from backend.api import backups_four_eyes as eyes_api
from backend.persistence import models
from backend.security.roles import SecurityRoles
from backend.services import backup_four_eyes as four_eyes
from backend.services import fleet_four_eyes, fleet_rate_hold
from backend.startup.fleet_rate_middleware import FleetRateMiddleware
from backend.websocket.messages import create_command_message
from backend.websocket.queue_enums import QueueDirection
from backend.websocket.queue_operations import QueueOperations
from tests.services.test_fleet_four_eyes import (  # noqa: F401  pylint: disable=unused-import
    _hosts,
    _person,
    ops_engine,
    setting,
)

USERS = {"Bearer alice": "alice@example.com", "Bearer bob": "bob@example.com"}


@pytest.fixture
def app(session):
    """A per-host reboot route and a read, behind the middleware."""
    api = FastAPI()
    api.add_middleware(FleetRateMiddleware)
    queue = QueueOperations()

    def send(host_id, command):
        queue.enqueue_message(
            message_type="command",
            message_data=create_command_message(command_type=command, parameters={}),
            direction=QueueDirection.OUTBOUND,
            host_id=host_id,
            db=session,
        )
        session.commit()

    @api.post("/api/v1/host/{host_id}/reboot")
    def reboot(host_id: str):
        fleet_rate_hold.note_role(SecurityRoles.REBOOT_HOST)  # the route's check
        try:
            send(host_id, "reboot_system")
        except Exception as exc:  # a route's broad except must not swallow it
            raise HTTPException(status_code=500, detail="swallowed") from exc
        return {"result": True}

    @api.post("/api/v1/host/{host_id}/refresh")
    def refresh(host_id: str):
        send(host_id, "get_system_info")
        return {"result": True}

    with patch(
        "backend.auth.auth_handler.decode_jwt",
        side_effect=lambda token: {"user_id": USERS.get(f"Bearer {token}")},
    ):
        yield api


def _post(client, path, who="alice"):
    return client.post(path, json={}, headers={"Authorization": f"Bearer {who}"})


def _reboot(client, host, who="alice"):
    return _post(client, f"/api/v1/host/{host.id}/reboot", who)


def test_the_request_past_the_threshold_waits_and_so_do_later_ones(
    session, ops_engine, setting, app
):
    hosts = _hosts(session, 5)
    client = TestClient(app)
    for host in hosts[:3]:  # threshold 3: up to three hosts go ahead
        assert _reboot(client, host).status_code == 200
    held = _reboot(client, hosts[3])
    assert held.status_code == 202
    assert held.headers[fleet_rate_hold.HELD_HEADER] == "1"
    body = held.json()
    assert body["status"] == four_eyes.AWAITING
    assert body["kind"] == fleet_rate_hold.HOST_COMMAND and body["hosts"] == 4
    assert _reboot(client, hosts[4]).status_code == 202  # later ones too
    # the same host again does not add to the count
    assert _reboot(client, hosts[0]).status_code == 200
    sent = session.query(models.MessageQueue).count()
    assert sent == 4  # three hosts, one of them twice; nothing for the held
    request = session.query(models.BackupRestoreRequest).first()
    assert request.requested_by == "alice@example.com"
    assert "reboot" in request.body and SecurityRoles.REBOOT_HOST.value in request.body


def test_each_person_has_their_own_count(session, ops_engine, setting, app):
    hosts = _hosts(session, 6)
    client = TestClient(app)
    for host in hosts[:3]:
        assert _reboot(client, host, "alice").status_code == 200
    for host in hosts[3:]:
        assert _reboot(client, host, "bob").status_code == 200


def test_reads_are_not_counted(session, ops_engine, setting, app):
    client = TestClient(app)
    for host in _hosts(session, 6):
        assert _post(client, f"/api/v1/host/{host.id}/refresh").status_code == 200
    assert session.query(models.FleetCommandLedger).count() == 0


def test_the_window_slides(session, ops_engine, setting, app):
    setting[fleet_four_eyes.WINDOW_SETTING] = 10
    hosts = _hosts(session, 4)
    old = fleet_rate_hold._now() - timedelta(minutes=11)
    for host in hosts[:3]:
        session.add(
            models.FleetCommandLedger(
                principal="user:alice@example.com", host_id=str(host.id), sent_at=old
            )
        )
    session.commit()
    assert _reboot(TestClient(app), hosts[3]).status_code == 200


def test_nothing_is_counted_with_four_eyes_off(session, ops_engine, setting, app):
    setting[fleet_four_eyes.SETTING] = False
    client = TestClient(app)
    for host in _hosts(session, 5):
        assert _reboot(client, host).status_code == 200
    assert session.query(models.FleetCommandLedger).count() == 0


def test_approving_replays_the_request_as_the_approver(
    session, ops_engine, setting, app
):
    hosts = _hosts(session, 4)
    client = TestClient(app)
    for host in hosts[:3]:
        _reboot(client, host)
    held = _reboot(client, hosts[3]).json()
    bob = _person("bob@example.com", SecurityRoles.REBOOT_HOST)
    ctx = fleet_rate_hold.RequestContext(
        method="POST", path="/x", query="", body=b"", authorization="Bearer bob"
    )
    token = fleet_rate_hold.bind(ctx)
    try:
        with patch.object(fleet_rate_hold, "_app", return_value=app):
            out = eyes_api.approve_restore(held["request_id"], session, bob)
    finally:
        fleet_rate_hold.unbind(token)
    assert out["result"]["status_code"] == 200
    queued = session.query(models.MessageQueue).filter(
        models.MessageQueue.host_id == hosts[3].id
    )
    assert queued.count() == 1  # replayed once, not held again


@pytest.mark.asyncio
async def test_the_approver_needs_the_roles_the_request_used(
    session, ops_engine, setting, app
):
    from tests.test_backups_api import (
        _status,
    )  # pylint: disable=import-outside-toplevel

    hosts = _hosts(session, 4)
    client = TestClient(app)
    for host in hosts[:3]:
        _reboot(client, host)
    held = _reboot(client, hosts[3]).json()
    carol = _person("carol@example.com", SecurityRoles.SHUTDOWN_HOST)
    assert (
        await _status(
            lambda: eyes_api.approve_restore(held["request_id"], session, carol)
        )
        == 403
    )
    view = eyes_api.get_four_eyes(session, carol)["requests"][0]
    assert view["kind"] == fleet_rate_hold.HOST_COMMAND and view["can_approve"] is False


def test_a_nonce_works_once():
    nonce = fleet_rate_hold.new_nonce()
    assert fleet_rate_hold.take_nonce(nonce) is True
    assert fleet_rate_hold.take_nonce(nonce) is False
    assert fleet_rate_hold.take_nonce("made-up") is False


def test_prune_forgets_old_rows(session):
    old = fleet_rate_hold._now() - timedelta(days=3)
    session.add(models.FleetCommandLedger(principal="user:a", host_id="h", sent_at=old))
    session.add(
        models.FleetCommandLedger(
            principal="user:a", host_id="h2", sent_at=fleet_rate_hold._now()
        )
    )
    session.commit()
    assert fleet_rate_hold.prune(session) == 1


@pytest.mark.parametrize(
    "command,read",
    [("get_system_info", True), ("collect_processes", True),
     ("reboot_system", False), ("install_package", False)],
)  # fmt: skip
def test_reads_are_told_apart(command, read):
    message = create_command_message(command_type=command, parameters={})
    assert fleet_rate_hold.is_read("command", message) is read


def test_the_window_is_a_setting_beside_the_threshold(setting):
    assert fleet_four_eyes.settings()["window"] == fleet_four_eyes.DEFAULT_WINDOW
    fleet_four_eyes.set_settings(True, 5, 30)
    assert fleet_four_eyes.settings() == {"enabled": True, "hosts": 5, "window": 30}
    fleet_four_eyes.set_settings(True, 5)  # an older page: the window stays
    assert fleet_four_eyes.window_minutes() == 30
    assert fleet_four_eyes.clamp_window(0) == 1
    assert fleet_four_eyes.clamp_window(99999) == fleet_four_eyes.MAX_WINDOW
    assert fleet_four_eyes.clamp_window("x") == fleet_four_eyes.DEFAULT_WINDOW


# --- a whole request aimed at many hosts (engines, federation) --------------


def _whole_app(session, hosts):
    api = FastAPI()
    api.add_middleware(FleetRateMiddleware)

    @api.post("/api/v1/engine/push")
    def push():
        session.add(models.FleetCommandLedger(principal="marker", host_id="x",
                                              sent_at=fleet_rate_hold._now()))  # fmt: skip
        fleet_rate_hold.hold_whole_request(hosts)  # before anything commits
        session.commit()
        return {"pushed": hosts}

    return api


def test_a_whole_request_over_the_threshold_is_held_before_it_commits(
    session, ops_engine, setting, app
):
    client = TestClient(_whole_app(session, 5))
    held = _post(client, "/api/v1/engine/push")
    assert held.status_code == 202
    assert held.json()["whole"] is True and held.json()["hosts"] == 5
    session.rollback()  # what the request's session does when it closes
    assert session.query(models.FleetCommandLedger).count() == 0


def test_a_whole_request_under_the_threshold_goes_ahead(
    session, ops_engine, setting, app
):
    client = TestClient(_whole_app(session, 3))
    assert _post(client, "/api/v1/engine/push").json() == {"pushed": 3}


def test_hold_whole_request_does_nothing_outside_a_request(ops_engine, setting):
    fleet_rate_hold.hold_whole_request(500)  # a tick, a worker: never held


def test_a_federation_dispatch_to_many_hosts_is_held(session, ops_engine, setting):
    from backend.services import (  # pylint: disable=import-outside-toplevel
        federation_dispatch_service as dispatch,
    )

    site = models.FederationSite(name="east", url="https://east.example.com",
                                 status="enrolled", host_count=40,
                                 last_metadata_at=fleet_rate_hold._now())  # fmt: skip
    session.add(site)
    session.commit()
    ctx = fleet_rate_hold.RequestContext(
        method="POST", path="/x", query="", body=b"{}", authorization="Bearer alice"
    )
    token = fleet_rate_hold.bind(ctx)
    try:
        with pytest.raises(fleet_rate_hold.RateHeld) as raised:
            dispatch.dispatch_command(session, command_type="reboot_system",
                                      target_site_id=site.id)  # fmt: skip
        assert raised.value.hosts == 40 and raised.value.whole
        two = [str(uuid.uuid4()), str(uuid.uuid4())]
        cmd = dispatch.dispatch_command(session, command_type="reboot_system",
                                        target_site_id=site.id,
                                        target_host_ids=two)  # fmt: skip
        assert cmd.id is not None
    finally:
        fleet_rate_hold.unbind(token)


def test_work_after_the_response_is_neither_held_nor_counted(
    session, ops_engine, setting
):
    from fastapi import BackgroundTasks  # pylint: disable=import-outside-toplevel

    hosts = _hosts(session, 5)
    api = FastAPI()
    api.add_middleware(FleetRateMiddleware)
    queue = QueueOperations()

    def later():
        for host in hosts:
            queue.enqueue_message(
                message_type="command",
                message_data=create_command_message(
                    command_type="reboot_system", parameters={}
                ),
                direction=QueueDirection.OUTBOUND,
                host_id=host.id,
                db=session,
            )
        session.commit()

    @api.post("/api/v1/later")
    def route(tasks: BackgroundTasks):
        tasks.add_task(later)
        return {"ok": True}

    with patch(
        "backend.auth.auth_handler.decode_jwt",
        side_effect=lambda token: {"user_id": USERS.get(f"Bearer {token}")},
    ):
        assert _post(TestClient(api), "/api/v1/later").status_code == 200
    assert session.query(models.MessageQueue).count() == 5
    assert session.query(models.FleetCommandLedger).count() == 0


def test_a_body_too_big_to_keep_is_refused_not_held(session, ops_engine, setting, app):
    hosts = _hosts(session, 4)
    client = TestClient(app)
    for host in hosts[:3]:
        _reboot(client, host)
    big = {"pad": "x" * (fleet_rate_hold.MAX_BODY + 10)}
    refused = client.post(
        f"/api/v1/host/{hosts[3].id}/reboot",
        json=big,
        headers={"Authorization": "Bearer alice"},
    )
    assert refused.status_code == 429
    assert session.query(models.BackupRestoreRequest).count() == 0


def test_an_api_key_is_counted_as_itself_never_by_its_secret():
    from backend.auth.api_key import (  # pylint: disable=import-outside-toplevel
        API_KEY_PREFIX,
    )

    secret = API_KEY_PREFIX + "s3cret-value"
    ctx = fleet_rate_hold.RequestContext(
        method="POST", path="/x", query="", body=b"", authorization=f"Bearer {secret}"
    )
    principal = fleet_rate_hold._principal(ctx)
    assert principal.startswith("key:") and "s3cret" not in principal
    other = fleet_rate_hold.RequestContext(
        method="POST", path="/x", query="", body=b"",
        authorization=f"Bearer {API_KEY_PREFIX}another",
    )  # fmt: skip
    assert fleet_rate_hold._principal(other) != principal
    with patch(
        "backend.auth.api_key.authenticate_api_key",
        return_value={"user_id": "robot@example.com"},
    ):
        assert fleet_rate_hold._requester(ctx).userid == "robot@example.com"
