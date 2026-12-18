# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Four-eyes for fleet-wide power (ROADMAP 28.5): the hosts grid's approve,
delete and refresh are ONE request each (backend/api/host_bulk_admin.py).
Approve and delete wait for a second approver above the threshold; refresh
(the agent reports what it has) is never held."""

# pylint: disable=redefined-outer-name,unused-argument

import uuid
from unittest.mock import patch

import pytest

from backend.api import backups_four_eyes as eyes_api
from backend.api import host_bulk_admin as admin
from backend.api.host_bulk_operations import BulkHostsBody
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

ROLES = (SecurityRoles.APPROVE_HOST_REGISTRATION, SecurityRoles.DELETE_HOST)
ALICE = _person("alice@example.com", *ROLES)
BOB = _person("bob@example.com", *ROLES)
NOBODY = _person("eve@example.com")


def _body(ids):
    return BulkHostsBody(host_ids=ids)


def _pending(session, count):
    hosts = _hosts(session, count)
    for host in hosts:
        host.approval_status = "pending"
    session.commit()
    return hosts


@pytest.fixture
def approved():
    """Hosts the bulk approve ran the per-host approval for."""
    seen = []

    def fake(db, host, user):
        host.approval_status = "approved"
        seen.append((str(host.id), user.userid))

    with patch.object(admin, "approve_pending", side_effect=fake):
        yield seen


@pytest.fixture
def removed():
    seen = []

    def fake(db, host, userid, user_id):
        seen.append((str(host.id), userid))
        db.delete(host)
        db.commit()

    with patch.object(admin.host_removal, "remove_host", side_effect=fake):
        yield seen


@pytest.fixture
def queued():
    calls = []

    def fake(**kwargs):
        calls.append(
            (kwargs["host_id"], kwargs["message_data"]["data"]["command_type"])
        )

    with patch.object(admin.queue_ops, "enqueue_message", side_effect=fake):
        yield calls


def test_approving_many_pending_hosts_waits_then_runs_as_the_approver(
    session, ops_engine, setting, approved
):
    ids = [str(h.id) for h in _pending(session, 4)]
    held = admin.approve_hosts(_body(ids), session, ALICE)
    assert held["status"] == four_eyes.AWAITING
    assert held["kind"] == admin.HOST_APPROVE and approved == []
    out = eyes_api.approve_restore(held["request_id"], session, BOB)
    assert out["result"]["sent"] == 4
    assert sorted(approved) == sorted((i, BOB.userid) for i in ids)


def test_a_host_decided_since_is_skipped_when_approved(
    session, ops_engine, setting, approved
):
    hosts = _pending(session, 4)
    held = admin.approve_hosts(_body([str(h.id) for h in hosts]), session, ALICE)
    hosts[0].approval_status = "rejected"
    session.delete(hosts[1])
    session.commit()
    result = eyes_api.approve_restore(held["request_id"], session, BOB)["result"]
    assert result["sent"] == 2
    reasons = {s["host_id"]: s["reason"] for s in result["skipped"]}
    assert reasons[str(hosts[0].id)] == "Host is not in pending status"
    assert reasons[str(hosts[1].id)] == "Host not found"


def test_approving_a_few_goes_ahead_and_skips_hosts_not_pending(
    session, ops_engine, setting, approved
):
    pending = _pending(session, 2)
    already = _hosts(session, 1)[0]
    ids = [str(h.id) for h in pending] + [str(already.id)]
    out = admin.approve_hosts(_body(ids), session, ALICE)
    assert out["sent"] == 2 and len(approved) == 2
    assert out["skipped"][0]["host_id"] == str(already.id)


def test_deleting_many_hosts_waits_then_deletes(session, ops_engine, setting, removed):
    ids = [str(h.id) for h in _hosts(session, 5)]
    held = admin.delete_hosts(_body(ids), session, ALICE)
    assert held["status"] == four_eyes.AWAITING and held["hosts"] == 5
    assert removed == [] and session.query(models.Host).count() == 5
    out = eyes_api.approve_restore(held["request_id"], session, BOB)
    assert out["result"]["sent"] == 5 and session.query(models.Host).count() == 0
    assert {userid for _i, userid in removed} == {BOB.userid}


def test_deleting_a_few_goes_ahead(session, ops_engine, setting, removed):
    ids = [str(h.id) for h in _hosts(session, 2)]
    out = admin.delete_hosts(_body(ids), session, ALICE)
    assert out == {"requested": 2, "sent": 2, "skipped": []}


@pytest.mark.parametrize("route", [admin.approve_hosts, admin.delete_hosts])
@pytest.mark.asyncio
async def test_without_the_role_nothing_happens(
    session, ops_engine, setting, approved, removed, route
):
    ids = [str(h.id) for h in _pending(session, 4)]
    assert await _status(lambda: route(_body(ids), session, NOBODY)) == 403
    assert approved == [] and removed == []
    assert session.query(models.BackupRestoreRequest).count() == 0


@pytest.mark.asyncio
async def test_the_approver_needs_the_delete_role(
    session, ops_engine, setting, removed
):
    approver = _person("a@example.com", SecurityRoles.APPROVE_HOST_REGISTRATION)
    ids = [str(h.id) for h in _hosts(session, 4)]
    held = admin.delete_hosts(_body(ids), session, ALICE)
    assert (
        await _status(
            lambda: eyes_api.approve_restore(held["request_id"], session, approver)
        )
        == 403
    )
    assert removed == []


def test_refresh_is_never_held_and_sends_the_five_reads(
    session, ops_engine, setting, queued
):
    hosts = _hosts(session, 6)
    pending = _pending(session, 1)[0]
    ids = [str(h.id) for h in hosts] + [str(pending.id), str(uuid.uuid4())]
    out = admin.refresh_hosts(_body(ids), session, NOBODY)
    assert out["sent"] == 6 and len(out["skipped"]) == 2
    assert session.query(models.BackupRestoreRequest).count() == 0
    assert sorted(queued) == sorted(
        (str(h.id), c) for h in hosts for c in admin.REFRESH_COMMANDS
    )


def test_the_kinds_are_registered_with_the_per_host_roles():
    for kind, role in (
        (admin.HOST_APPROVE, SecurityRoles.APPROVE_HOST_REGISTRATION),
        (admin.HOST_DELETE, SecurityRoles.DELETE_HOST),
    ):
        assert kind in fleet_four_eyes.FLEET_KINDS and len(kind) <= 16
        assert four_eyes.KINDS[kind].role == role


def test_remove_host_deletes_keeps_the_backup_record_and_audits(session):
    from backend.services import host_removal  # pylint: disable=import-outside-toplevel

    host = _hosts(session, 1)[0]
    with patch.object(host_removal._backup_gone, "retain_host") as kept, patch(
        "backend.services.host_tenant_index.unbind_host"
    ) as unbound, patch.object(host_removal, "sessionmaker"), patch.object(
        host_removal.AuditService, "log_delete"
    ) as audited:
        host_removal.remove_host(session, host, "alice@example.com", None)
    assert session.query(models.Host).count() == 0
    kept.assert_called_once()
    unbound.assert_called_once_with(str(host.id))
    assert audited.call_args.kwargs["entity_name"] == host.fqdn
