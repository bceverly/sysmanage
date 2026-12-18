# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Four-eyes for fleet-wide power, scheduled runs (ROADMAP 28.5, Bryan
2026-12-18 "approve the schedule"): a schedule whose targets resolve to more
hosts than the threshold is approved once; its runs then go ahead unheld,
and a change to the targets, the content or the schedule asks again."""

# pylint: disable=redefined-outer-name,unused-argument

import uuid
from unittest.mock import patch

import pytest

from backend.api import backups_four_eyes as eyes_api
from backend.persistence import models
from backend.services import backup_four_eyes as four_eyes
from backend.services import config_mgmt_job_runner as job_runner
from backend.services import fleet_schedule_approval as approval
from tests.services.test_fleet_four_eyes import (  # noqa: F401  pylint: disable=unused-import
    ALICE,
    BOB,
    CAROL,
    _hosts,
    ops_engine,
    setting,
)
from tests.services.test_fleet_four_eyes_jobs import NOW, _template
from tests.test_backups_api import _status


@pytest.fixture
def scheduled(session):
    template = _template(session)
    template.schedule = "0 3 * * *"
    template.enabled = True
    template.updated_by = ALICE.userid
    session.commit()
    return template


@pytest.fixture
def many(session):
    hosts = _hosts(session, 5)
    with patch("backend.services.config_mgmt_fleet.resolve_hosts", lambda *_a: hosts):
        yield hosts


def _pending(session):
    return (
        session.query(models.BackupRestoreRequest)
        .filter(models.BackupRestoreRequest.status == "pending")
        .all()
    )


def test_saving_a_wide_schedule_asks_for_approval_once(
    session, ops_engine, setting, scheduled, many
):
    answer = approval.on_saved(session, approval.JOB_TEMPLATE, scheduled, ALICE)
    assert answer["status"] == four_eyes.AWAITING and answer["hosts"] == 5
    again = approval.on_saved(session, approval.JOB_TEMPLATE, scheduled, ALICE)
    assert again["request_id"] == answer["request_id"]  # one request, not two
    assert len(_pending(session)) == 1
    assert approval.may_run(session, approval.JOB_TEMPLATE, scheduled) is False
    assert len(_pending(session)) == 1  # the scheduler finds the same one


def test_after_approval_runs_go_ahead_until_something_changes(
    session, ops_engine, setting, scheduled, many
):
    answer = approval.on_saved(session, approval.JOB_TEMPLATE, scheduled, ALICE)
    eyes_api.approve_restore(answer["request_id"], session, BOB)
    assert approval.may_run(session, approval.JOB_TEMPLATE, scheduled) is True
    assert approval.on_saved(session, approval.JOB_TEMPLATE, scheduled, ALICE) is None

    scheduled.schedule = "0 4 * * *"  # the schedule itself
    session.commit()
    assert approval.may_run(session, approval.JOB_TEMPLATE, scheduled) is False


@pytest.mark.parametrize("change", ["content", "targets", "options"])
def test_a_change_to_content_or_targets_asks_again(
    session, ops_engine, setting, scheduled, many, change
):
    answer = approval.on_saved(session, approval.JOB_TEMPLATE, scheduled, ALICE)
    eyes_api.approve_restore(answer["request_id"], session, BOB)
    if change == "content":
        profile = session.get(models.ConfigProfile, scheduled.profile_id)
        profile.content = "- hosts: all\n  tasks: []\n"
    elif change == "targets":
        inventory = session.get(models.ConfigInventory, scheduled.inventory_id)
        inventory.all_hosts = False
    else:
        scheduled.check_mode = True
    session.commit()
    assert approval.may_run(session, approval.JOB_TEMPLATE, scheduled) is False


@pytest.mark.asyncio
async def test_an_approval_of_a_since_changed_schedule_is_refused(
    session, ops_engine, setting, scheduled, many
):
    answer = approval.on_saved(session, approval.JOB_TEMPLATE, scheduled, ALICE)
    scheduled.concurrency = 50
    session.commit()

    def approve():
        return eyes_api.approve_restore(answer["request_id"], session, BOB)

    assert await _status(approve) == 409
    assert session.query(models.FleetScheduleApproval).count() == 0


@pytest.mark.asyncio
async def test_the_approver_needs_the_role_and_is_someone_else(
    session, ops_engine, setting, scheduled, many
):
    answer = approval.on_saved(session, approval.JOB_TEMPLATE, scheduled, ALICE)
    for who in (CAROL, ALICE):

        def approve(who=who):
            return eyes_api.approve_restore(answer["request_id"], session, who)

        assert await _status(approve) == 403


def test_a_narrow_or_unscheduled_template_never_asks(
    session, ops_engine, setting, scheduled
):
    few = _hosts(session, 2)
    with patch("backend.services.config_mgmt_fleet.resolve_hosts", lambda *_a: few):
        assert (
            approval.on_saved(session, approval.JOB_TEMPLATE, scheduled, ALICE) is None
        )
    scheduled.schedule = None
    session.commit()
    assert approval.on_saved(session, approval.JOB_TEMPLATE, scheduled, ALICE) is None


def test_with_four_eyes_off_schedules_run(
    session, ops_engine, setting, scheduled, many
):
    setting[approval.fleet_four_eyes.SETTING] = False
    assert approval.may_run(session, approval.JOB_TEMPLATE, scheduled) is True


def test_the_tick_skips_an_unapproved_wide_schedule(
    session, ops_engine, setting, scheduled, many
):
    class Cron:  # always due
        @staticmethod
        def next_run_from_cron(_cron, anchor):
            return anchor

    summary = {"launched": 0, "released": 0, "skipped": 0, "expired": 0}
    scheduled.last_launched_at = None
    session.commit()
    with patch.object(job_runner, "_is_due", lambda *_a: True):
        job_runner._launch_due_templates(session, Cron(), NOW, summary)
    assert summary["launched"] == 0 and session.query(models.ConfigJob).count() == 0
    assert scheduled.last_launched_at == NOW  # this occurrence moves on
    assert len(_pending(session)) == 1
    request = _pending(session)[0]
    assert request.requested_by == ALICE.userid  # whoever last changed it


def _profile(session, hosts):
    row = models.UpgradeProfile(
        id=uuid.uuid4(), name=f"weekly-{uuid.uuid4().hex[:6]}", cron="0 2 * * 0",
        enabled=True, auto_apply=True,
    )  # fmt: skip
    session.add(row)
    session.flush()
    for host in hosts:
        session.add(models.UpgradeProfileHost(profile_id=row.id, host_id=host.id))
    session.commit()
    return row


def test_an_upgrade_profile_that_applies_by_itself_is_approved_once(
    session, ops_engine, setting
):
    hosts = _hosts(session, 5)
    profile = _profile(session, hosts)
    answer = approval.on_saved(session, approval.UPGRADE_PROFILE, profile, ALICE)
    assert answer["kind"] == approval.UPGRADE_PROFILE and answer["hosts"] == 5
    eyes_api.approve_restore(answer["request_id"], session, BOB)
    assert approval.may_run(session, approval.UPGRADE_PROFILE, profile) is True
    profile.reboot_mode = "when_needed"  # what it does changed
    session.commit()
    assert approval.may_run(session, approval.UPGRADE_PROFILE, profile) is False


def test_a_profile_that_does_not_apply_by_itself_never_asks(
    session, ops_engine, setting
):
    profile = _profile(session, _hosts(session, 5))
    profile.auto_apply = False
    session.commit()
    assert approval.on_saved(session, approval.UPGRADE_PROFILE, profile, ALICE) is None


def test_kind_names_fit_the_column():
    assert len(approval.JOB_TEMPLATE) <= 16 and len(approval.UPGRADE_PROFILE) <= 16
