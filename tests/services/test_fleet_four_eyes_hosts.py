# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Four-eyes for fleet-wide power (ROADMAP 28.5): the hosts grid's bulk
reboot, shutdown, agent update and OpenTelemetry deployment are ONE request
(backend/api/host_bulk_operations.py), so above the threshold they wait for a
second approver holding the action's own role; below it they go ahead, each
host checked as the per-host route checks it.  Another tenant's host (not in
this tenant's database) is skipped as not found."""

# pylint: disable=redefined-outer-name,unused-argument

import uuid
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from backend.api import backups_four_eyes as eyes_api
from backend.api import host_bulk_operations as bulk
from backend.persistence import models
from backend.security.roles import SecurityRoles
from backend.services import backup_four_eyes as four_eyes
from backend.services import fleet_four_eyes
from tests.services.test_fleet_four_eyes import (  # noqa: F401  pylint: disable=unused-import
    _hosts,
    _person,
    ops_engine,
    setting,
)
from tests.test_backups_api import _status

ROLES = (
    SecurityRoles.REBOOT_HOST,
    SecurityRoles.SHUTDOWN_HOST,
    SecurityRoles.UPDATE_AGENT,
    SecurityRoles.DEPLOY_OPENTELEMETRY,
)
ALICE = _person("alice@example.com", *ROLES)
BOB = _person("bob@example.com", *ROLES)
NOBODY = _person("eve@example.com")

ROUTES = (
    (bulk.reboot_hosts, "reboot_system", bulk.HOST_REBOOT),
    (bulk.shutdown_hosts, "shutdown_system", bulk.HOST_SHUTDOWN),
    (bulk.update_agents, "update_agent", bulk.AGENT_UPDATE),
)


@pytest.fixture
def queued():
    """Every command the bulk routes enqueue: (host_id, command_type)."""
    calls = []

    def fake(**kwargs):
        calls.append(
            (kwargs["host_id"], kwargs["message_data"]["data"]["command_type"])
        )
        return str(uuid.uuid4())

    with patch.object(bulk.queue_ops, "enqueue_message", side_effect=fake):
        yield calls


def _body(ids):
    return bulk.BulkHostsBody(host_ids=ids)


@pytest.mark.parametrize("route,command,kind", ROUTES)
def test_above_the_threshold_it_waits_then_runs_as_asked(
    session, ops_engine, setting, queued, route, command, kind
):
    ids = [str(h.id) for h in _hosts(session, 4)]
    held = route(_body(ids), session, ALICE)
    assert held["status"] == four_eyes.AWAITING and held["kind"] == kind
    assert held["hosts"] == 4 and queued == []
    out = eyes_api.approve_restore(held["request_id"], session, BOB)
    assert out["result"]["sent"] == 4
    assert sorted(queued) == sorted((i, command) for i in ids)


@pytest.mark.parametrize("route,command,_kind", ROUTES)
def test_at_or_below_the_threshold_it_goes_ahead(
    session, ops_engine, setting, queued, route, command, _kind
):
    ids = [str(h.id) for h in _hosts(session, 3)]
    out = route(_body(ids), session, ALICE)
    assert out == {"requested": 3, "sent": 3, "skipped": []}
    assert sorted(queued) == sorted((i, command) for i in ids)


@pytest.mark.parametrize("route,_command,_kind", ROUTES)
@pytest.mark.asyncio
async def test_without_the_role_it_is_refused_and_nothing_is_sent(
    session, ops_engine, setting, queued, route, _command, _kind
):
    ids = [str(h.id) for h in _hosts(session, 4)]
    assert await _status(lambda: route(_body(ids), session, NOBODY)) == 403
    assert queued == [] and session.query(models.BackupRestoreRequest).count() == 0


@pytest.mark.asyncio
async def test_the_approver_needs_the_actions_role(
    session, ops_engine, setting, queued
):
    rebooter = _person("r@example.com", SecurityRoles.SHUTDOWN_HOST)
    ids = [str(h.id) for h in _hosts(session, 4)]
    held = bulk.reboot_hosts(_body(ids), session, ALICE)
    assert (
        await _status(
            lambda: eyes_api.approve_restore(held["request_id"], session, rebooter)
        )
        == 403
    )
    assert queued == []


def test_another_tenants_host_and_a_bad_id_are_skipped_as_not_found(
    session, ops_engine, setting, queued
):
    mine = [str(h.id) for h in _hosts(session, 2)]
    theirs = str(uuid.uuid4())  # a host in another tenant's database
    out = bulk.reboot_hosts(_body(mine + [theirs, "not-a-uuid"]), session, ALICE)
    assert out["sent"] == 2 and sorted(h for h, _c in queued) == sorted(mine)
    assert {s["host_id"] for s in out["skipped"]} == {theirs, "not-a-uuid"}
    assert {s["reason"] for s in out["skipped"]} == {"Host not found"}


def test_only_the_tenants_own_hosts_count_toward_the_threshold(
    session, ops_engine, setting, queued
):
    # Three real hosts and two unknown ids: aimed at three hosts, not held.
    mine = [str(h.id) for h in _hosts(session, 3)]
    padding = [str(uuid.uuid4()), str(uuid.uuid4())]
    out = bulk.shutdown_hosts(_body(mine + padding), session, ALICE)
    assert out["sent"] == 3 and len(out["skipped"]) == 2


def test_a_host_not_safe_to_reboot_is_skipped_with_the_reason(
    session, ops_engine, setting, queued
):
    hosts = _hosts(session, 2)
    safe, unsafe = hosts[0], hosts[1]
    unsafe.reboot_unsafe = True
    unsafe.reboot_unsafe_reason = "half-configured kernel"
    session.commit()
    out = bulk.reboot_hosts(_body([str(safe.id), str(unsafe.id)]), session, ALICE)
    assert out["sent"] == 1 and queued == [(str(safe.id), "reboot_system")]
    assert out["skipped"] == [
        {"host_id": str(unsafe.id), "fqdn": unsafe.fqdn,
         "reason": "half-configured kernel"}
    ]  # fmt: skip


def test_one_host_is_never_held(session, ops_engine, setting, queued):
    setting[fleet_four_eyes.HOSTS_SETTING] = 1
    host = _hosts(session, 1)[0]
    out = bulk.update_agents(_body([str(host.id), str(host.id)]), session, ALICE)
    assert out["sent"] == 1 and queued == [(str(host.id), "update_agent")]


def test_the_audit_entry_names_each_host(session, ops_engine, setting, queued):
    hosts = _hosts(session, 2)
    bulk.update_agents(_body([str(h.id) for h in hosts]), session, ALICE)
    rows = session.query(models.AuditLog).all()
    assert sorted(r.entity_id for r in rows) == sorted(str(h.id) for h in hosts)
    assert all(r.description.startswith("Requested agent update") for r in rows)


def test_opentelemetry_runs_each_host_through_the_per_host_checks(
    session, ops_engine, setting
):
    hosts = _hosts(session, 4)
    ids = [str(h.id) for h in hosts]
    deployed = []

    def deploy(host_id, _main, userid):
        if host_id == ids[0]:
            raise HTTPException(status_code=400, detail="not eligible")
        deployed.append((host_id, userid))

    with patch.object(bulk.otel, "deploy_opentelemetry", deploy):
        held = bulk.deploy_opentelemetry_hosts(_body(ids), session, ALICE)
        assert held["status"] == four_eyes.AWAITING and deployed == []
        out = eyes_api.approve_restore(held["request_id"], session, BOB)
    result = out["result"]
    assert result["sent"] == 3 and deployed == [(i, BOB.userid) for i in ids[1:]]
    assert result["skipped"][0]["reason"] == "not eligible"


def test_the_kinds_are_registered_with_the_per_host_roles():
    expected = {
        bulk.HOST_REBOOT: SecurityRoles.REBOOT_HOST,
        bulk.HOST_SHUTDOWN: SecurityRoles.SHUTDOWN_HOST,
        bulk.AGENT_UPDATE: SecurityRoles.UPDATE_AGENT,
        bulk.OTEL_DEPLOY: SecurityRoles.DEPLOY_OPENTELEMETRY,
    }
    for kind, role in expected.items():
        assert kind in fleet_four_eyes.FLEET_KINDS and len(kind) <= 16
        assert four_eyes.KINDS[kind].role == role
