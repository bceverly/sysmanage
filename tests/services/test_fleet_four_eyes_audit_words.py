# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Four-eyes lab findings of 2026-12-22 (ROADMAP 28.5): the requester was
told it could approve its own request (``can_approve``), an approved
schedule was audited as a command "approved and sent", and a request no one
decided expired without an audit entry."""

# pylint: disable=redefined-outer-name,unused-argument

import json
from datetime import timedelta

from backend.api import backups_four_eyes as eyes_api
from backend.api import fleet as fleet_api
from backend.persistence import models
from backend.services import backup_four_eyes as four_eyes
from backend.services import backup_jobs as jobs
from backend.services import fleet_four_eyes
from backend.services import fleet_schedule_approval as approval
from tests.services.test_fleet_four_eyes import (  # noqa: F401  pylint: disable=unused-import
    ALICE,
    BOB,
    _hosts,
    _request,
    _shell,
    ops_engine,
    queued,
    setting,
)
from tests.services.test_fleet_schedule_approval_assignment import (  # noqa: F401  pylint: disable=unused-import
    _assignment,
    many,
    profile,
)


def _entries(session, description):
    return (
        session.query(models.AuditLog)
        .filter(models.AuditLog.description == description)
        .all()
    )


def _details(entry):
    if isinstance(entry.details, dict):
        return entry.details
    return json.loads(entry.details)


def test_the_requester_is_never_told_it_may_approve(
    session, ops_engine, setting, queued
):
    _hosts(session, 4)
    fleet_api.broadcast_shell_command(_shell(), session, None, ALICE)
    # Alice holds the command's role, but approving her own is refused.
    mine = eyes_api.get_four_eyes(session, ALICE)["requests"][0]
    assert mine["requested_by"] == ALICE.userid and mine["can_approve"] is False
    assert eyes_api.get_four_eyes(session, BOB)["requests"][0]["can_approve"] is True


def test_an_approved_schedule_is_audited_as_a_schedule(
    session, ops_engine, setting, profile, many
):
    row = _assignment(session, profile)
    answer = approval.on_saved(session, approval.ASSIGNMENT, row, ALICE)
    eyes_api.approve_restore(answer["request_id"], session, BOB)
    session.commit()
    entries = _entries(session, fleet_four_eyes.SCHEDULE_APPROVED)
    assert len(entries) == 1
    assert entries[0].username == BOB.userid
    assert _details(entries[0])["requested_by"] == ALICE.userid
    assert not _entries(session, fleet_four_eyes.APPROVED)


def test_an_approved_command_keeps_its_words(session, ops_engine, setting, queued):
    _hosts(session, 4)
    held = fleet_api.broadcast_shell_command(_shell(), session, None, ALICE)
    eyes_api.approve_restore(held["request_id"], session, BOB)
    session.commit()
    assert len(_entries(session, fleet_four_eyes.APPROVED)) == 1
    assert not _entries(session, fleet_four_eyes.SCHEDULE_APPROVED)


def _age(session, held, ops_engine):
    request = _request(session, held)
    request.requested_at = jobs.now() - timedelta(
        hours=ops_engine.REQUEST_TTL_HOURS + 1
    )
    session.commit()
    return request


def test_expiry_by_the_tick_is_audited_once(session, ops_engine, setting, queued):
    _hosts(session, 4)
    held = fleet_api.broadcast_shell_command(_shell(), session, None, ALICE)
    request = _age(session, held, ops_engine)
    assert four_eyes.expire_due(session, jobs.now()) == 1
    assert request.status == "expired"
    entries = _entries(session, fleet_four_eyes.EXPIRED)
    assert len(entries) == 1
    assert entries[0].username == "system" and entries[0].user_id is None
    details = _details(entries[0])
    assert details["request_id"] == held["request_id"]
    assert details["kind"] == fleet_four_eyes.FLEET_SHELL
    assert details["requested_by"] == ALICE.userid
    # Nothing left to expire: no second entry.
    assert four_eyes.expire_due(session, jobs.now()) == 0
    eyes_api.get_four_eyes(session, BOB)
    assert len(_entries(session, fleet_four_eyes.EXPIRED)) == 1


def test_expiry_noticed_by_the_card_is_audited(session, ops_engine, setting, queued):
    _hosts(session, 4)
    held = fleet_api.broadcast_shell_command(_shell(), session, None, ALICE)
    _age(session, held, ops_engine)
    listed = eyes_api.get_four_eyes(session, BOB)["requests"]
    assert listed[0]["status"] == "expired"
    assert len(_entries(session, fleet_four_eyes.EXPIRED)) == 1


def test_an_expired_schedule_request_says_so(
    session, ops_engine, setting, profile, many
):
    row = _assignment(session, profile)
    answer = approval.on_saved(session, approval.ASSIGNMENT, row, ALICE)
    _age(session, answer, ops_engine)
    assert four_eyes.expire_due(session, jobs.now()) == 1
    assert len(_entries(session, fleet_four_eyes.SCHEDULE_EXPIRED)) == 1


def test_a_restore_kind_has_its_own_expiry_words():
    kind = four_eyes.KINDS[four_eyes.RESTORE]
    assert kind.expired.startswith("Restore request expired")
