# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Four-eyes for fleet-wide power (ROADMAP 28.5): a fleet job launched at
more hosts than the threshold, and an update profile run now on them, wait
for a second approver, and approving runs exactly what was asked."""

# pylint: disable=redefined-outer-name,unused-argument

import json
import uuid
from datetime import datetime
from unittest.mock import patch

import pytest

from backend.api import backups_four_eyes as eyes_api
from backend.api import config_mgmt_jobs as jobs_api
from backend.api import upgrade_profiles as profiles_api
from backend.persistence import models
from backend.services import backup_four_eyes as four_eyes
from backend.services import fleet_four_eyes
from tests.services.test_fleet_four_eyes import (  # noqa: F401  pylint: disable=unused-import
    ALICE,
    BOB,
    CAROL,
    _hosts,
    ops_engine,
    setting,
)
from tests.test_backups_api import _status

NOW = datetime(2026, 12, 17, 12, 0, 0)


def _template(session):
    profile = models.ConfigProfile(
        id=uuid.uuid4(), name=f"baseline-{uuid.uuid4().hex[:6]}",
        engine="ansible-core", content="- hosts: all\n", version=1,
        is_active=True, created_at=NOW, updated_at=NOW,
    )  # fmt: skip
    inventory = models.ConfigInventory(
        id=uuid.uuid4(), name=f"web-{uuid.uuid4().hex[:6]}", all_hosts=True,
        created_at=NOW, updated_at=NOW,
    )  # fmt: skip
    session.add_all([profile, inventory])
    session.flush()
    template = models.ConfigJobTemplate(
        id=uuid.uuid4(), name=f"nightly-{uuid.uuid4().hex[:6]}",
        profile_id=profile.id, inventory_id=inventory.id, check_mode=False,
        concurrency=5, created_at=NOW, updated_at=NOW,
    )  # fmt: skip
    session.add(template)
    session.commit()
    return template


@pytest.fixture
def launched():
    advanced = []
    with patch.object(jobs_api.runner, "advance_job", lambda _s, j: advanced.append(j)):
        yield advanced


def test_a_launch_at_many_hosts_waits_and_approval_runs_those_hosts(
    session, ops_engine, setting, launched
):
    hosts = _hosts(session, 4)
    template = _template(session)
    with patch.object(jobs_api.fleet, "resolve_hosts", lambda *_a: hosts):
        held = jobs_api.launch_template(str(template.id), session, ALICE)
    assert held["status"] == four_eyes.AWAITING and held["hosts"] == 4
    assert launched == [] and session.query(models.ConfigJob).count() == 0

    more = _hosts(session, 3)  # the inventory grows: the approval does not
    with patch.object(jobs_api.fleet, "resolve_hosts", lambda *_a: hosts + more):
        out = eyes_api.approve_restore(held["request_id"], session, BOB)
    job = session.query(models.ConfigJob).one()
    assert out["result"]["total_targets"] == 4 and job.total_targets == 4
    assert job.requested_by == ALICE.userid
    targets = {str(t.host_id) for t in session.query(models.ConfigJobTarget)}
    assert targets == {str(h.id) for h in hosts}
    assert launched == [job]


@pytest.mark.asyncio
async def test_a_changed_template_is_not_launched_on_approval(
    session, ops_engine, setting, launched
):
    hosts = _hosts(session, 4)
    template = _template(session)
    with patch.object(jobs_api.fleet, "resolve_hosts", lambda *_a: hosts):
        held = jobs_api.launch_template(str(template.id), session, ALICE)
    template.check_mode = True
    session.commit()
    assert (
        await _status(
            lambda: eyes_api.approve_restore(held["request_id"], session, BOB)
        )
        == 409
    )
    assert session.query(models.ConfigJob).count() == 0
    assert (
        await _status(
            lambda: eyes_api.approve_restore(held["request_id"], session, CAROL)
        )
        == 403
    )


def test_a_small_launch_goes_ahead(session, ops_engine, setting, launched):
    hosts = _hosts(session, 2)
    template = _template(session)
    with patch.object(jobs_api.fleet, "resolve_hosts", lambda *_a: hosts):
        out = jobs_api.launch_template(str(template.id), session, ALICE)
    assert out.total_targets == 2 and len(launched) == 1


def _profile(session):
    row = models.UpgradeProfile(id=uuid.uuid4(), name=f"weekly-{uuid.uuid4().hex[:6]}")
    session.add(row)
    session.commit()
    return row


def test_a_profile_run_now_waits_and_approval_runs_those_hosts(
    session, ops_engine, setting, monkeypatch
):
    hosts = _hosts(session, 5)
    profile = _profile(session)
    fired = []

    def fire(_db, _eng, row, _now, triggered_by=None, only=None):
        fired.append((row.id, triggered_by, only))
        return {"queued": len(only or []), "skipped": 0, "nothing": 0}

    monkeypatch.setattr(profiles_api.module_loader, "get_module", lambda _n: object())
    monkeypatch.setattr(
        profiles_api.auto_update_runner, "profile_hosts", lambda *_a: hosts
    )
    monkeypatch.setattr(profiles_api.auto_update_runner, "fire_profile", fire)
    monkeypatch.setattr(profiles_api.auto_update_rollout, "enabled", lambda *_a: False)

    held = profiles_api.trigger_profile(str(profile.id), session, ALICE)
    assert held["kind"] == fleet_four_eyes.UPGRADE_PROFILE and fired == []
    stored = json.loads(
        session.get(models.BackupRestoreRequest, uuid.UUID(held["request_id"])).body
    )
    assert stored["request"]["host_ids"] == [str(h.id) for h in hosts]

    out = eyes_api.approve_restore(held["request_id"], session, BOB)
    assert fired == [(profile.id, BOB.userid, [str(h.id) for h in hosts])]
    assert out["result"]["queued"] == 5


@pytest.mark.asyncio
async def test_a_changed_profile_is_not_run_on_approval(
    session, ops_engine, setting, monkeypatch
):
    hosts = _hosts(session, 5)
    profile = _profile(session)
    monkeypatch.setattr(profiles_api.module_loader, "get_module", lambda _n: object())
    monkeypatch.setattr(
        profiles_api.auto_update_runner, "profile_hosts", lambda *_a: hosts
    )
    monkeypatch.setattr(profiles_api.auto_update_rollout, "enabled", lambda *_a: False)
    held = profiles_api.trigger_profile(str(profile.id), session, ALICE)
    profile.security_only = not profile.security_only
    session.commit()
    assert (
        await _status(
            lambda: eyes_api.approve_restore(held["request_id"], session, BOB)
        )
        == 409
    )
