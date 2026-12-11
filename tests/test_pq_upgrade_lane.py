# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The upgrade lane (28.23): with the post-quantum channel required, an agent
without it is sent only the agent update, and nothing it reports is stored."""

import asyncio
import json
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.websocket import pq_upgrade_lane as lane
from backend.websocket.connection_manager import connection_manager

NOW = datetime(2026, 12, 11, 12, 0, 0)


def _command(command_type):
    return json.dumps({"message_type": "command",
                       "data": {"command_type": command_type, "parameters": {}}})  # fmt: skip


def _queued(message_type, data):
    return SimpleNamespace(message_type=message_type, message_data=data,
                           scheduled_at=None)  # fmt: skip


@pytest.fixture(autouse=True)
def required():
    with patch("backend.websocket.pq_link.required", return_value=True) as flag:
        yield flag


def test_the_lane_is_a_connection_without_the_channel_while_it_is_required(required):
    plain = SimpleNamespace(agent_id="c1", pq_channel=False)
    assert lane.upgrade_only(plain)
    assert not lane.upgrade_only(SimpleNamespace(agent_id="c2", pq_channel=True))
    # Not an agent connection opened by pq_link: never in the lane.
    assert not lane.upgrade_only(SimpleNamespace(agent_id="c3"))
    required.return_value = False
    assert not lane.upgrade_only(plain)


def test_only_the_agent_update_goes_out():
    assert lane.outbound_allowed("command", _command("update_agent"))
    assert not lane.outbound_allowed("command", _command("execute_script"))
    assert not lane.outbound_allowed("command", _command("backup_run"))
    assert not lane.outbound_allowed("host_approved", "{}")
    assert not lane.outbound_allowed("command", "not json")


def test_reports_are_refused_but_identity_and_heartbeats_kept():
    connection = SimpleNamespace(agent_id="c1", pq_channel=False)
    confirmed = []

    async def confirm(_conn, message_id, status):
        confirmed.append((message_id, status))

    with patch.object(lane.delivery, "confirm", confirm):
        for kept in ("system_info", "heartbeat", "command_acknowledgment"):
            assert not asyncio.run(lane.refuse({"message_type": kept}, connection))
        assert asyncio.run(lane.refuse(
            {"message_type": "software_inventory_update", "message_id": "m1"},
            connection))  # fmt: skip
    assert confirmed == [("m1", lane.delivery.REJECTED)]


def test_a_connection_with_the_channel_is_untouched():
    connection = SimpleNamespace(agent_id="c1", pq_channel=True)
    assert not asyncio.run(
        lane.refuse({"message_type": "software_inventory_update"}, connection)
    )


def _connected(fqdn, in_lane):
    conn = SimpleNamespace(agent_id="a1", pq_channel=not in_lane)
    return (
        patch.dict(connection_manager.hostname_to_agent, {fqdn: "a1"}, clear=True),
        patch.dict(connection_manager.active_connections, {"a1": conn}, clear=True),
    )


def test_a_lane_host_gets_its_update_and_the_rest_waits():
    update = _queued("command", _command("update_agent"))
    script = _queued("command", _command("execute_script"))
    notice = _queued("host_approved", "{}")
    names, conns = _connected("Lane.Example", True)
    with names, conns:
        sent = lane.hold(
            SimpleNamespace(fqdn="lane.example"), [update, script, notice], NOW
        )
    assert sent == [update]
    assert update.scheduled_at is None
    assert script.scheduled_at > NOW and notice.scheduled_at > NOW


def test_a_host_with_the_channel_gets_everything():
    messages = [_queued("command", _command("execute_script"))]
    names, conns = _connected("ok.example", False)
    with names, conns:
        assert lane.hold(SimpleNamespace(fqdn="ok.example"), messages, NOW) == messages
    with patch.dict(connection_manager.active_connections, {}, clear=True):
        assert (
            lane.hold(SimpleNamespace(fqdn="gone.example"), messages, NOW) == messages
        )
