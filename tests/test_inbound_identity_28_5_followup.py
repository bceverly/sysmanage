# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""ROADMAP 28.5 follow-up: the compromised-agent gaps left open by the first
review (tests/test_inbound_identity_28_5.py).

Each test is a message from host A that, before this change, reached host
B's data or hurt the server, and must not.
"""

import asyncio
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import Boolean, DateTime, Integer, JSON, Text

from backend.api import message_handlers
from backend.api.handlers import config_mgmt_handlers, infrastructure_handlers
from backend.persistence import models
from backend.services import clock_resync, proplus_dispatch, release_upgrade_service
from backend.websocket import (
    command_records,
    inbound_identity,
    message_bounds,
    message_router,
)


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _host(db, fqdn):
    host = models.Host(
        fqdn=fqdn,
        active=True,
        status="up",
        approval_status="approved",
        host_token=f"token-{fqdn}-{uuid.uuid4().hex}",
    )
    db.add(host)
    db.commit()
    return host


def _conn(host):
    return SimpleNamespace(host_id=host.id, hostname=host.fqdn)


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def _fresh_log_limits():
    inbound_identity.reset_log_limits()
    yield
    inbound_identity.reset_log_limits()


# --- 1. Pro+ correlations ------------------------------------------------------


@pytest.fixture
def correlations():
    with patch.dict(proplus_dispatch._CORRELATIONS, clear=True):
        with patch.object(proplus_dispatch, "_outbound_engine", return_value=None):
            yield proplus_dispatch._CORRELATIONS


def test_proplus_result_from_another_host_is_refused(correlations):
    """A answers the Pro+ dispatch sent to B (its command id leaked, or the
    queue row is gone): B's engine row must not change, and B's own answer
    must still find the correlation."""
    proplus_dispatch._register_correlation("m-b", "airgap_run", "mirroring:r", "h-b")
    with patch.object(proplus_dispatch, "_apply_simple_result") as applied:
        assert proplus_dispatch.route_proplus_command_result(
            "m-b", {"success": True, "result": {}}, None, "h-a"
        )
        applied.assert_not_called()
        assert "m-b" in correlations  # left for its own host
        assert proplus_dispatch.route_proplus_command_result(
            "m-b", {"success": True, "result": {}}, None, "h-b"
        )
        applied.assert_called_once()


def test_proplus_result_from_a_hostless_connection_is_refused(correlations):
    proplus_dispatch._register_correlation("m-c", "airgap_run", "mirroring:r", "h-b")
    with patch.object(proplus_dispatch, "_apply_simple_result") as applied:
        assert proplus_dispatch.route_proplus_command_result(
            "m-c", {"success": True}, None, None
        )
    applied.assert_not_called()


def test_command_result_passes_the_connections_host_to_proplus(db_session):
    host = _host(db_session, "a.example")
    with patch(
        "backend.services.proplus_dispatch.route_proplus_command_result",
        return_value=True,
    ) as routed:
        _run(
            message_handlers.handle_command_result(
                db_session, _conn(host), {"command_id": str(uuid.uuid4())}
            )
        )
    assert routed.call_args.args[3] == host.id


# --- 2. recorders once the outbound queue row is purged -----------------------


def _filler(column):
    kind = column.type
    if isinstance(kind, Boolean):
        return False
    if isinstance(kind, Integer):
        return 0
    if isinstance(kind, DateTime):
        return _now()
    if isinstance(kind, JSON):
        return {}
    if isinstance(kind, Text):
        return "x"
    if "GUID" in type(kind).__name__ or column.foreign_keys:
        return uuid.uuid4()
    return "x"


def _record_row(db, name, command_column, host_column, host_id, command_id):
    """A feature row that sent ``command_id`` to ``host_id``, its other
    required columns filled with placeholders."""
    model = getattr(models, name)
    values = {}
    for column in model.__table__.columns:
        if column.nullable or column.default is not None or column.server_default:
            continue
        if column.primary_key and column.autoincrement is True:
            continue
        values[column.key] = _filler(column)
    values[host_column] = host_id
    values[command_column] = command_id
    db.add(model(**values))
    db.commit()


# Every recorder that matches a result by command id alone has its row here.
_RECORDS = list(command_records._RECORDS)


@pytest.mark.parametrize("record", _RECORDS, ids=[record[0] for record in _RECORDS])
def test_purged_command_answered_by_another_host_is_refused(db_session, record):
    attacker = _host(db_session, "a.example")
    victim = _host(db_session, "b.example")
    command_id = str(uuid.uuid4())
    _record_row(db_session, *record, victim.id, command_id)
    with patch.object(
        message_handlers, "route_by_command_type", new=AsyncMock()
    ) as routed, patch.object(message_handlers, "route_to_proplus") as proplus:
        reply = _run(
            message_handlers.handle_command_result(
                db_session, _conn(attacker), {"command_id": command_id}
            )
        )
    assert reply["error_type"] == "command_not_found"
    routed.assert_not_called()
    proplus.assert_not_called()


@pytest.mark.parametrize(
    "record", _RECORDS[:3], ids=[record[0] for record in _RECORDS[:3]]
)
def test_purged_command_answered_by_its_own_host_is_routed(db_session, record):
    host = _host(db_session, "a.example")
    command_id = str(uuid.uuid4())
    _record_row(db_session, *record, host.id, command_id)
    with patch.object(
        message_handlers,
        "route_by_command_type",
        new=AsyncMock(return_value=(True, {"ok": True})),
    ):
        reply = _run(
            message_handlers.handle_command_result(
                db_session, _conn(host), {"command_id": command_id}
            )
        )
    assert reply == {"ok": True}


def test_a_purged_clock_resync_is_not_closed_by_another_host(db_session):
    """End to end: B's resync stays SENT whatever A claims about it."""
    attacker = _host(db_session, "a.example")
    victim = _host(db_session, "b.example")
    command_id = str(uuid.uuid4())
    row = models.ClockResync(
        host_id=victim.id,
        status=clock_resync.SENT,
        command_id=command_id,
        requested_at=_now(),
    )
    db_session.add(row)
    db_session.commit()
    _run(
        message_handlers.handle_command_result(
            db_session,
            _conn(attacker),
            {
                "command_id": command_id,
                "command_type": "resync_clock",
                "success": True,
                "result": {"status_after": {"reported_offset_ms": 0}},
            },
        )
    )
    db_session.refresh(row)
    assert row.status == clock_resync.SENT


def test_an_unreadable_command_record_fails_closed(db_session):
    host = _host(db_session, "a.example")
    with patch.object(command_records, "_owner_in", side_effect=RuntimeError("x")):
        assert inbound_identity.command_for_other_host(
            db_session, str(uuid.uuid4()), host.id
        )


def test_release_upgrade_result_cannot_close_another_hosts_job(db_session):
    """The result names B's job id: matched by job id alone, B's upgrade
    was marked failed (or running) by A."""
    attacker = _host(db_session, "a.example")
    victim = _host(db_session, "b.example")
    job = models.ReleaseUpgradeJob(host_id=victim.id, status="pending")
    db_session.add(job)
    db_session.commit()
    assert not release_upgrade_service.record_result(
        db_session,
        attacker.id,
        {"job_id": str(job.id), "success": False, "error": "forged"},
    )
    db_session.refresh(job)
    assert job.status == "pending" and job.error_message is None


# --- 3. results never take a host from the body --------------------------------


def test_script_result_never_takes_the_host_from_the_body(db_session):
    victim = _host(db_session, "b.example")
    execution_id = str(uuid.uuid4())
    hostless = SimpleNamespace(host_id=None, hostname=None)
    reply = _run(
        infrastructure_handlers.handle_script_execution_result(
            db_session,
            hostless,
            {
                "execution_id": execution_id,
                "hostname": victim.fqdn,
                "success": True,
                "stdout": "forged",
            },
        )
    )
    assert reply["message_type"] == "error"
    assert (
        db_session.query(models.ScriptExecutionLog)
        .filter(models.ScriptExecutionLog.execution_id == execution_id)
        .first()
        is None
    )


def test_config_profile_result_never_takes_the_host_from_the_body(db_session):
    victim = _host(db_session, "b.example")
    hostless = SimpleNamespace(host_id=None, hostname=None)
    assert (
        config_mgmt_handlers._host_id_for(
            db_session, hostless, {"hostname": victim.fqdn}
        )
        is None
    )


# --- 4. the unrouted installation-status handler is gone -----------------------


def test_unrouted_installation_status_handler_is_gone():
    """No message type routed to it, and it updated any host's install log
    by an id in the body: removed rather than kept reachable by accident."""
    assert not hasattr(message_handlers, "handle_installation_status")
    assert "package_installation_status" not in message_router._handler_table()


# --- 5. size bounds -------------------------------------------------------------


def test_an_oversized_inventory_is_cut_to_its_bounds(caplog):
    limit = message_bounds.item_limit("software_inventory_update")
    huge = "x" * (message_bounds.MAX_STRING + 10)
    deep = current = {}
    for _ in range(message_bounds.MAX_DEPTH + 5):
        current["n"] = {}
        current = current["n"]
    message = {
        "software_packages": [{"package_name": "p"}] * (limit + 5),
        "note": huge,
        "deep": deep,
    }
    out = message_bounds.bound("software_inventory_update", message, "h-a")
    assert len(out["software_packages"]) == limit
    assert len(out["note"]) == message_bounds.MAX_STRING
    depth, node = 0, out["deep"]
    while isinstance(node, dict) and node.get("n") is not None:
        depth, node = depth + 1, node["n"]
    assert depth < message_bounds.MAX_DEPTH
    assert any(
        "Trimmed software_inventory_update" in r.getMessage() for r in caplog.records
    )


def test_a_real_sized_catalog_and_hardware_blob_pass_untouched():
    """gdr-t14's 93,670-package catalog and a large hardware JSON blob."""
    packages = [
        {"name": f"pkg-{n}", "version": "1.0-1", "description": "d" * 200}
        for n in range(93_670)
    ]
    batch = {"package_managers": {"apt": packages}}
    assert message_bounds.bound("available_packages_batch", batch, "h") is batch
    assert len(batch["package_managers"]["apt"]) == 93_670
    blob = "[" + ",".join(['{"mount": "/snap/x"}'] * 20_000) + "]"
    hardware = {"storage_details": blob}
    message_bounds.bound("hardware_update", hardware, "h")
    assert hardware["storage_details"] == blob


def test_router_hands_the_handler_the_bounded_message(monkeypatch):
    monkeypatch.setitem(message_bounds._ITEM_LIMITS, "process_status_update", 3)
    seen = {}

    async def handler(_db, _conn, data):
        seen["data"] = data

    with patch.object(
        message_router,
        "_handler_table",
        return_value={"process_status_update": handler},
    ):
        assert _run(
            message_router.route_inbound_message(
                "process_status_update",
                None,
                SimpleNamespace(host_id="h"),
                {"processes": [{"pid": n} for n in range(10)]},
            )
        )
    assert len(seen["data"]["processes"]) == 3


def test_unbounded_message_types_pass_through():
    data = {"stdout": "x" * (message_bounds.MAX_STRING * 2)}
    assert message_bounds.bound("command_result", data, "h") is data
    assert len(data["stdout"]) == message_bounds.MAX_STRING * 2
