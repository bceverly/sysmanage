# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""An update sent to its host shows what it waits behind: t14's updates sat
behind a malware scan and looked as if they had not taken (2026-11-30)."""

import json
import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace

from backend.api.updates import query_routes
from backend.services import agent_activity as activity

REPORT = {
    "running": {"command_type": "run_malware_scan", "command_id": "c1",
                "started_at": "2026-11-30T22:15:39+00:00"},
    "waiting": [{"command_type": "apply_updates", "command_id": "c2",
                 "queued_at": "2026-11-30T22:21:44+00:00"}],
}  # fmt: skip


def _host():
    return SimpleNamespace(id=uuid.uuid4(), agent_activity=None, agent_activity_at=None)


def test_the_heartbeat_report_is_stored_in_its_own_shape():
    host, now = _host(), datetime(2026, 11, 30, 22, 30)
    activity.note(host, dict(REPORT, extra="x"), now)
    stored = json.loads(host.agent_activity)
    assert stored["running"]["command_type"] == "run_malware_scan"
    assert stored["waiting"][0]["command_type"] == "apply_updates"
    assert "extra" not in stored and host.agent_activity_at == now


def test_an_older_agent_and_junk_change_nothing():
    host = _host()
    for raw in (None, "busy", ["x"]):
        activity.note(host, raw)
    assert host.agent_activity is None
    activity.note(host, {"running": {"command_type": 7}, "waiting": [{}, "x"]})
    assert json.loads(host.agent_activity) == {"running": None, "waiting": []}


def test_a_stale_report_says_nothing():
    host, now = _host(), datetime(2026, 11, 30, 22, 30)
    activity.note(host, REPORT, now)
    assert activity.waiting_for([host], now)[str(host.id)]["running"]
    later = activity.waiting_for([host], now + timedelta(minutes=10))[str(host.id)]
    assert later == {"running": None, "reported": False}


def test_an_update_in_flight_carries_what_its_host_is_busy_with():
    host, now = _host(), datetime.utcnow()
    activity.note(host, REPORT, now)
    busy = activity.waiting_for([host], now)
    sent = SimpleNamespace(host_id=host.id, status="updating")
    idle = SimpleNamespace(host_id=host.id, status="available")
    state = query_routes._state(sent, busy)  # pylint: disable=protected-access
    assert state["status"] == "updating"
    assert state["waiting"]["running"]["command_type"] == "run_malware_scan"
    assert query_routes._state(idle, busy) == {  # pylint: disable=protected-access
        "status": "available"
    }
