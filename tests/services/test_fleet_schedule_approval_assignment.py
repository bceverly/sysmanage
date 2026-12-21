# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Four-eyes for configuration profile assignment schedules (ROADMAP 28.5,
Bryan's decision 2026-12-21): a scheduled assignment whose target resolves to
more hosts than the threshold is approved when it is made or changed, not on
every run.  Once approved its runs go out without a fresh approval; a change
to the schedule, the target or the profile's content asks again."""

# pylint: disable=redefined-outer-name,unused-argument

import uuid
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.api import backups_four_eyes as eyes_api
from backend.api import config_mgmt_profiles as profiles_api
from backend.persistence import models
from backend.services import config_mgmt_assignment_tick as tick
from backend.services import fleet_schedule_approval as approval
from tests.services.test_fleet_four_eyes import (  # noqa: F401  pylint: disable=unused-import
    ALICE,
    BOB,
    _hosts,
    ops_engine,
    setting,
)
from tests.services.test_fleet_four_eyes_jobs import NOW, _template


@pytest.fixture
def profile(session):
    return session.get(models.ConfigProfile, _template(session).profile_id)


@pytest.fixture
def many(session):
    hosts = _hosts(session, 5)
    with patch.object(tick, "hosts_for", lambda *_a: hosts):
        yield hosts


def _assignment(session, profile, schedule="0 3 * * *", by=ALICE):
    row = models.ConfigProfileAssignment(
        id=uuid.uuid4(), profile_id=profile.id, tag_id=None, host_id=None,
        site_id=None, enabled=True, schedule=schedule, check_mode=False,
        created_by=by.userid, created_at=NOW,
    )  # fmt: skip
    session.add(row)
    session.commit()
    return row


def _pending(session):
    return (
        session.query(models.BackupRestoreRequest)
        .filter(
            models.BackupRestoreRequest.status == "pending",
            models.BackupRestoreRequest.kind == approval.ASSIGNMENT,
        )
        .all()
    )


def test_a_wide_scheduled_assignment_asks_once_when_made(
    session, ops_engine, setting, profile, many
):
    row = _assignment(session, profile)
    answer = approval.on_saved(session, approval.ASSIGNMENT, row, ALICE)
    assert answer["kind"] == approval.ASSIGNMENT and answer["hosts"] == 5
    assert (
        approval.on_saved(session, approval.ASSIGNMENT, row, ALICE)["request_id"]
        == answer["request_id"]
    )
    assert approval.may_run(session, approval.ASSIGNMENT, row) is False
    assert len(_pending(session)) == 1
    assert _pending(session)[0].requested_by == ALICE.userid


def test_once_approved_every_run_goes_without_asking(
    session, ops_engine, setting, profile, many
):
    row = _assignment(session, profile)
    answer = approval.on_saved(session, approval.ASSIGNMENT, row, ALICE)
    eyes_api.approve_restore(answer["request_id"], session, BOB)
    for _run in range(3):
        assert approval.may_run(session, approval.ASSIGNMENT, row) is True
    assert not _pending(session)


@pytest.mark.parametrize("change", ["schedule", "target", "content", "check_mode"])
def test_a_change_asks_again(session, ops_engine, setting, profile, many, change):
    row = _assignment(session, profile)
    answer = approval.on_saved(session, approval.ASSIGNMENT, row, ALICE)
    eyes_api.approve_restore(answer["request_id"], session, BOB)
    if change == "schedule":
        row.schedule = "0 4 * * *"
    elif change == "target":
        row.tag_id = uuid.uuid4()
    elif change == "content":
        profile.content = "- hosts: all\n  tasks: []\n"
    else:
        row.check_mode = True
    session.commit()
    assert approval.may_run(session, approval.ASSIGNMENT, row) is False


def test_the_tick_skips_an_unapproved_one_and_sends_an_approved_one(
    session, ops_engine, setting, profile, many
):
    row = _assignment(session, profile)
    sent = []

    def run(db, automation, now):
        summary = {"due": 0, "queued": 0, "skipped_hosts": 0, "jobs": 0, "held": 0}
        with patch.object(tick, "_is_due", lambda *_a: True), patch.object(
            tick, "_apply_assignment", lambda _db, a, _s: sent.append(a.id)
        ):
            tick._tick_one_database(db, automation, now, summary)
        return summary

    first = run(session, None, NOW)
    assert first["held"] == 1 and not sent
    assert row.last_applied_at == NOW  # this occurrence moves on
    request = _pending(session)[0]
    assert request.requested_by == ALICE.userid  # whoever made it

    eyes_api.approve_restore(str(request.id), session, BOB)
    second = run(session, None, NOW)
    assert second["held"] == 0 and sent == [row.id]


@pytest.mark.asyncio
async def test_the_one_who_made_it_cannot_approve_it(
    session, ops_engine, setting, profile, many
):
    from tests.test_backups_api import (  # pylint: disable=import-outside-toplevel
        _status,
    )

    row = _assignment(session, profile)
    answer = approval.on_saved(session, approval.ASSIGNMENT, row, ALICE)

    def approve():
        return eyes_api.approve_restore(answer["request_id"], session, ALICE)

    assert await _status(approve) == 403


def test_narrow_or_unscheduled_assignments_never_ask(
    session, ops_engine, setting, profile
):
    few = _hosts(session, 2)
    row = _assignment(session, profile)
    with patch.object(tick, "hosts_for", lambda *_a: few):
        assert approval.on_saved(session, approval.ASSIGNMENT, row, ALICE) is None
    row.schedule = None
    session.commit()
    assert approval.on_saved(session, approval.ASSIGNMENT, row, ALICE) is None


def test_creating_an_assignment_answers_that_it_waits(
    session, ops_engine, setting, profile, many
):
    user = SimpleNamespace(userid=ALICE.userid, id=None, has_role=lambda _role: True)
    with patch.object(profiles_api.svc, "validate_assignment", lambda *_a: None):
        answer = profiles_api.create_assignment(
            str(profile.id),
            profiles_api.AssignmentCreateRequest(
                host_id=str(many[0].id), schedule="0 3 * * *"
            ),
            db_session=session,
            current_user=user,
        )
    assert answer.approval["kind"] == approval.ASSIGNMENT
    assert answer.approval["status"] == "awaiting_approval"


def test_changing_the_profile_asks_again_with_the_editor_as_requester(
    session, ops_engine, setting, profile, many
):
    row = _assignment(session, profile)
    answer = approval.on_saved(session, approval.ASSIGNMENT, row, ALICE)
    eyes_api.approve_restore(answer["request_id"], session, BOB)
    profile.content = "- hosts: all\n  tasks: [{debug: {msg: x}}]\n"
    session.commit()
    held = approval.on_profile_changed(session, profile, BOB)
    assert held is not None and held["kind"] == approval.ASSIGNMENT
    request = session.get(models.BackupRestoreRequest, uuid.UUID(held["request_id"]))
    assert request.requested_by == BOB.userid  # the editor may not approve it


def test_the_kind_fits_the_columns():
    assert len(approval.ASSIGNMENT) <= 16
