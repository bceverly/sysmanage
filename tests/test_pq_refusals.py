# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Refused classical agent connections are recorded and shown (28.18).

With "Refuse classical connections" on, nginx hands a classical agent request
to /api/agent/pq-refused; the server records who tried (a verified host, or a
claim with its address), answers 426, and the settings card and banner show
it until an admin clears it.
"""

# pylint: disable=protected-access,redefined-outer-name

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from backend.api import agent_pq_refused
from backend.api import post_quantum_settings as api
from backend.config import config
from backend.services import post_quantum, pq_refusals

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def flag_dir(tmp_path, monkeypatch):
    flag = tmp_path / "tls" / "post-quantum-required"
    flag.parent.mkdir()
    monkeypatch.setattr(post_quantum, "flag_path", lambda: str(flag))
    pq_refusals._last_write.clear()
    yield flag
    pq_refusals._last_write.clear()


@pytest.fixture
def client(flag_dir):
    app = FastAPI()
    app.include_router(agent_pq_refused.router, prefix="/api")
    with patch.object(
        agent_pq_refused,
        "verified_host_id",
        lambda host_id, token: host_id if token == "good" else None,
    ):
        yield TestClient(app)


# ------------------------------------------------------------------ the record


def test_a_verified_host_is_one_entry_however_often_it_tries(flag_dir):
    for minute in range(3):
        pq_refusals._last_write.clear()  # as if a minute passed each time
        pq_refusals.record(
            "10.0.0.5", "/ws", "h-1", "laptop", True, NOW + timedelta(minutes=minute)
        )
    (entry,) = pq_refusals.recent(NOW + timedelta(minutes=5))
    assert entry["host_id"] == "h-1" and entry["verified"] is True
    assert entry["count"] == 3
    assert entry["first_seen"] == NOW.isoformat()
    assert "key" not in entry
    assert (flag_dir.parent / pq_refusals.FILE_NAME).stat().st_size > 0


def test_an_unverified_claim_is_never_taken_as_the_hosts_identity(flag_dir):
    pq_refusals.record("203.0.113.9", "/api/agent/auth", "h-1", "laptop", False, NOW)
    (entry,) = pq_refusals.recent(NOW)
    assert entry["host_id"] is None and entry["verified"] is False
    assert entry["address"] == "203.0.113.9" and entry["name"] == "laptop"


def test_retries_within_a_minute_are_not_a_write_each(flag_dir):
    pq_refusals.record("10.0.0.5", "/ws", "h-1", "laptop", True, NOW)
    pq_refusals.record("10.0.0.5", "/ws", "h-1", "laptop", True, NOW)
    assert pq_refusals.recent(NOW)[0]["count"] == 1


def test_old_attempts_drop_out_and_the_list_is_capped(flag_dir):
    pq_refusals.record("10.0.0.1", "/ws", None, "old", False, NOW - timedelta(days=8))
    assert pq_refusals.recent(NOW) == []
    for n in range(pq_refusals.MAX_ENTRIES + 5):
        pq_refusals.record(f"10.1.{n // 250}.{n % 250}", "/ws", None, "x", False, NOW)
    assert len(pq_refusals.recent(NOW)) == pq_refusals.MAX_ENTRIES


def test_names_are_clipped_to_printable_text(flag_dir):
    pq_refusals.record("10.0.0.5", "/ws", None, "evil\x1b[31m" + "a" * 999, False, NOW)
    name = pq_refusals.recent(NOW)[0]["name"]
    assert "\x1b" not in name and len(name) == 255


def test_clear_forgets_everything(flag_dir):
    pq_refusals.record("10.0.0.5", "/ws", None, "x", False, NOW)
    pq_refusals.clear()
    pq_refusals.clear()  # nothing there: no error
    assert pq_refusals.recent(NOW) == []


# ---------------------------------------------------------------- the endpoint


def test_a_refused_agent_is_recorded_and_answered_426(client, flag_dir):
    flag_dir.write_text("on\n")
    response = client.get(
        "/api/agent/pq-refused?path=/api/agent/auth",
        headers={"x-host-id": "h-7", "x-host-token": "good", "x-agent-hostname": "lap"},
    )
    assert response.status_code == 426
    assert response.json()["detail"]["code"] == "pq_key_exchange_required"
    (entry,) = pq_refusals.recent()
    assert entry["host_id"] == "h-7" and entry["verified"] is True
    assert entry["name"] == "lap" and entry["path"] == "/api/agent/auth"


def test_registration_gives_its_name_in_the_body(client, flag_dir):
    flag_dir.write_text("on\n")
    client.post(
        "/api/agent/pq-refused?path=/api/host/register",
        content=json.dumps({"fqdn": "new.example", "hostname": "new"}),
    )
    (entry,) = pq_refusals.recent()
    assert entry["name"] == "new.example" and entry["verified"] is False


def test_an_oversized_body_is_not_read_and_gives_no_name(client, flag_dir):
    # 28.5: unauthenticated callers reach this route; the body is read no
    # further than MAX_BODY.
    flag_dir.write_text("on\n")
    huge = json.dumps({"fqdn": "big.example", "pad": "x" * (64 * 1024)})
    response = client.post(
        "/api/agent/pq-refused?path=/api/host/register", content=huge
    )
    assert response.status_code == 426
    (entry,) = pq_refusals.recent()
    assert entry["name"] is None


def test_a_wrong_token_is_only_a_claim(client, flag_dir):
    flag_dir.write_text("on\n")
    client.get(
        "/api/agent/pq-refused", headers={"x-host-id": "h-7", "x-host-token": "bad"}
    )
    assert pq_refusals.recent()[0]["host_id"] is None


def test_nothing_is_recorded_while_classical_is_allowed(client):
    assert client.get("/api/agent/pq-refused").status_code == 426
    assert pq_refusals.recent() == []


def test_a_recording_failure_still_refuses(client, flag_dir):
    flag_dir.write_text("on\n")
    with patch.object(pq_refusals, "_save", side_effect=OSError("read-only")):
        assert client.get("/api/agent/pq-refused").status_code == 426


# ------------------------------------------------------------ settings and UI


def test_only_an_administrator_clears_the_list(monkeypatch, flag_dir):
    monkeypatch.setattr(api, "_admin", lambda _user: False)
    with pytest.raises(HTTPException) as refused:
        api.clear_refused(user="viewer@x")
    assert refused.value.status_code == 403


def test_an_administrator_clears_the_list(monkeypatch, flag_dir):
    pq_refusals.record("10.0.0.5", "/ws", None, "x", False)
    monkeypatch.setattr(api, "_admin", lambda _user: True)
    monkeypatch.setattr(api, "_status", lambda _user: "status")
    assert api.clear_refused(user="admin@x") == "status"
    assert pq_refusals.recent() == []


@pytest.mark.parametrize(
    "security,shown",
    [({}, True), ({"post_quantum_banner": False}, False),
     ({"post_quantum_banner": True}, True)],
)  # fmt: skip
def test_the_banner_is_shown_unless_sysmanage_yaml_hides_it(security, shown):
    with patch.dict(config.config, {"security": security}):
        assert config.is_post_quantum_banner_shown() is shown
        assert post_quantum.banner_shown() is shown


def test_the_status_carries_the_banner_setting_and_the_refusals(monkeypatch, flag_dir):
    pq_refusals.record("10.0.0.5", "/ws", "h-1", "laptop", True)
    monkeypatch.setattr(post_quantum, "fleet", lambda: {"not_ready": []})
    monkeypatch.setattr(post_quantum, "server_nginx", lambda: None)
    monkeypatch.setattr(post_quantum, "server_fips", lambda: False)
    monkeypatch.setattr(post_quantum, "required", lambda: True)
    monkeypatch.setattr(post_quantum, "banner_shown", lambda: False)
    monkeypatch.setattr(post_quantum, "channel_summary", lambda: {})
    monkeypatch.setattr(post_quantum.settings_service, "get_setting", lambda _k: [])
    summary = post_quantum.summary()
    assert summary["banner"] is False
    assert summary["refused"][0]["host_id"] == "h-1"
    assert summary["server_fqdn"]
