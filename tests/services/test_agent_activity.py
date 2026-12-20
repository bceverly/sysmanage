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


DEFERRED = {
    "kind": "reboot", "since": "2026-12-20T12:00:00Z",
    "deadline": "2026-12-21T00:00:00Z", "jobs": 1,
    "job": {"action": "verify", "started_at": "2026-12-20T11:04:00Z",
            "phase": "check", "paths": 10, "read_bytes": 47,
            "total_bytes": 100, "percent": 147, "extra": "x"},
}  # fmt: skip


def test_a_reboot_waiting_for_a_backup_job_is_kept_and_shown():
    """The agent holds a reboot while a backup job runs (2026-12-20); the
    host's page says so while the report is fresh."""
    host, now = _host(), datetime.utcnow()
    activity.note(host, dict(REPORT, reboot_deferred=DEFERRED), now)
    deferred = activity.reboot_deferred(host, now)
    assert deferred["kind"] == "reboot" and deferred["jobs"] == 1
    assert deferred["job"]["action"] == "verify"
    assert deferred["job"]["percent"] == 100  # clamped
    assert "extra" not in deferred["job"]
    assert activity.reboot_deferred(host, now + timedelta(minutes=10)) is None


def test_a_deferral_in_another_shape_is_dropped():
    host, now = _host(), datetime.utcnow()
    for junk in ({"kind": "shutdown"}, "reboot", {"kind": "reboot", "job": "x",
                                                   "jobs": True}):  # fmt: skip
        activity.note(host, dict(REPORT, reboot_deferred=junk), now)
        got = activity.reboot_deferred(host, now)
        assert got is None or (got["job"] is None and got["jobs"] == 0)
    activity.note(host, dict(REPORT, reboot_deferred={
        "kind": "os_upgrade", "job": {"read_bytes": -1, "percent": None}}), now)  # fmt: skip
    got = activity.reboot_deferred(host, now)
    assert got["job"]["read_bytes"] is None and got["since"] is None
