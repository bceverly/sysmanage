# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Backups of hosts that are gone (ROADMAP 28.24): the API -- the list, the
settings, both removals with their refusals, the silent host, four-eyes
approval, the scan, the hold that outlived its host, and the notice."""

# pylint: disable=redefined-outer-name,unused-argument

import json
import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest

from backend.api import backups as backups_api
from backend.api import backups_four_eyes as four_eyes_api
from backend.api import backups_gone as api
from backend.persistence import models
from backend.security.roles import SecurityRoles
from backend.services import backup_four_eyes as four_eyes
from backend.services import backup_gone as gone
from backend.services import backup_gone_notice as notice
from backend.services import backup_gone_removal as removal
from backend.services import backup_jobs as jobs
from tests.services.test_backup_gone import _backed_up, _delete_host, _row
from tests.services.test_backup_results import (
    sent,
)  # noqa: F401  # pylint: disable=unused-import
from tests.test_backups_api import MANAGER, NOBODY, _status

SECOND = SimpleNamespace(
    id=uuid.uuid4(), userid="second@example.com",
    has_role=lambda r: r == SecurityRoles.MANAGE_BACKUPS,
)  # fmt: skip


@pytest.fixture
def settings(monkeypatch):
    store = {}
    monkeypatch.setattr(gone, "_get", lambda key, db=None: store.get(key))
    monkeypatch.setattr(gone, "_set", store.__setitem__)
    return store


class _FourEyes:
    """An engine that holds every removal anyway and lets anyone else approve."""

    REQUEST_TTL_HOURS = 24

    @staticmethod
    def needs_approval(kind, enabled, facts):
        return enabled

    @staticmethod
    def request_state(request, now):
        return request["status"]

    @staticmethod
    def approval_refusal(request, userid, has_role, now):
        return "own_request" if userid == request["requested_by"] else None

    @staticmethod
    def withdraw_refusal(request, userid, now):
        return None


@pytest.fixture
def four_eyes_on(monkeypatch):
    monkeypatch.setattr(four_eyes, "engine", _FourEyes)
    monkeypatch.setattr(four_eyes, "enabled", lambda: True)


def _gone(session):
    s = _backed_up(session)
    _delete_host(session, s)
    return s, _row(session)


def test_the_list_shows_a_deleted_host(session, settings):
    _s, row = _gone(session)
    out = api.list_gone(session)
    assert out["threshold_days"] == gone.DEFAULT_DAYS and out["silent"] == []
    entry = out["repositories"][0]
    assert entry["id"] == str(row.id) and entry["reason"] == gone.DELETED
    assert entry["offsite"]["state"] == "none"
    assert entry["allowed"] == {"blocked": None, "safe": False, "anyway": True}


@pytest.mark.asyncio
async def test_settings_need_the_role(session, settings):
    body = api.SettingsBody(threshold_days=45, safe_rule="newest")
    assert await _status(lambda: api.put_gone_settings(body, session, NOBODY)) == 403
    assert api.put_gone_settings(body, session, MANAGER) == {
        "threshold_days": 45, "safe_rule": "newest", "expiry_days": 30}  # fmt: skip
    body = api.SettingsBody(threshold_days=45, safe_rule="newest", expiry_days=14)
    assert api.put_gone_settings(body, session, MANAGER)["expiry_days"] == 14


@pytest.mark.asyncio
async def test_refusals_answer_with_their_codes(session, settings, sent):
    _s, row = _gone(session)
    safe = api.RemoveBody(mode="safe")
    wrong = api.RemoveBody(mode="anyway", confirm_name="other")
    rid = str(row.id)
    assert await _status(lambda: api.remove_gone(rid, safe, session, NOBODY)) == 403
    assert await _status(lambda: api.remove_gone(rid, safe, session, MANAGER)) == 409
    assert await _status(lambda: api.remove_gone(rid, wrong, session, MANAGER)) == 422
    assert await _status(
        lambda: api.remove_gone(str(uuid.uuid4()), safe, session, MANAGER)) == 404  # fmt: skip
    assert sent == []


def test_removal_anyway_is_sent_and_audited(session, settings, sent):
    _s, row = _gone(session)
    row.repo_id = "r-1"
    body = api.RemoveBody(mode="anyway", confirm_name=row.fqdn)
    out = api.remove_gone(str(row.id), body, session, MANAGER)
    assert out["status"] == gone.REMOVING and sent[-1][2]["repo_id"] == "r-1"
    audit = session.query(models.AuditLog).order_by(models.AuditLog.timestamp.desc())
    assert "only copy" in audit.first().description


def test_four_eyes_holds_a_removal_anyway(session, settings, sent, four_eyes_on):
    s, row = _gone(session)
    row.repo_id = "r-1"
    body = api.RemoveBody(mode="anyway", confirm_name=row.fqdn)
    held = api.remove_gone(str(row.id), body, session, MANAGER)
    assert held["status"] == gone.AWAITING and row.status == gone.AWAITING
    assert sent == []
    request = session.get(models.BackupRestoreRequest, uuid.UUID(held["request_id"]))
    assert request.kind == removal.KIND and request.host_id == s.nas.id
    four_eyes_api.approve_restore(held["request_id"], session, SECOND)
    assert row.status == gone.REMOVING and row.removal_approved_by == SECOND.userid


def test_a_rejected_request_keeps_the_backups(session, settings, sent, four_eyes_on):
    _s, row = _gone(session)
    body = api.RemoveBody(mode="anyway", confirm_name=row.fqdn)
    held = api.remove_gone(str(row.id), body, session, MANAGER)
    four_eyes_api.reject_restore(
        held["request_id"], four_eyes_api.RejectBody(reason="no"), session, SECOND
    )
    api.list_gone(session)
    assert row.status == gone.KEPT and row.removal_message == "rejected"


def test_a_safe_removal_is_never_held(session, settings, sent, four_eyes_on):
    assert not removal.needs_approval(removal.SAFE)
    assert removal.needs_approval(removal.ANYWAY)


@pytest.mark.asyncio
async def test_a_silent_host(session, settings, sent):
    s = _backed_up(session)
    s.host.last_access = jobs.now()
    session.commit()
    host_id = str(s.host.id)
    body = api.RemoveBody(mode="anyway", confirm_name=s.host.fqdn)
    assert (
        await _status(lambda: api.remove_silent(host_id, body, session, MANAGER)) == 409
    )
    s.host.last_access = jobs.now() - timedelta(days=40)
    session.commit()
    assert api.list_gone(session)["silent"][0]["host_id"] == host_id
    wrong = api.RemoveBody(mode="anyway", confirm_name="nope")
    assert (
        await _status(lambda: api.remove_silent(host_id, wrong, session, MANAGER))
        == 422
    )
    assert session.query(models.BackupGoneRepository).count() == 0  # nothing kept
    out = api.remove_silent(host_id, body, session, MANAGER)
    assert out["status"] == gone.CONFIRMING  # its restate id is listed first
    assert (
        session.query(models.BackupPolicy).filter_by(host_id=s.host.id).first() is None
    )


@pytest.mark.asyncio
async def test_the_scan_needs_the_ability(session, settings, sent):
    s = _backed_up(session, abilities=json.dumps(["keep_yearly"]))
    target_id = str(s.target.id)
    assert await _status(lambda: api.scan_target(target_id, session, MANAGER)) == 409
    s.policy.storage_abilities = json.dumps(["repo_list"])
    session.commit()
    assert api.scan_target(target_id, session, MANAGER)["status"] == "queued"
    assert sent[-1][2]["action"] == "list_repositories"


@pytest.mark.asyncio
async def test_a_hold_outlives_its_host(session, settings, monkeypatch):
    s = _backed_up(session, holds=("20261101T010000Z",))
    _delete_host(session, s)
    row = _row(session)
    hold_id = gone.active_holds(row)[0]["id"]
    monkeypatch.setattr(api.legal_hold.module_loader, "get_module", lambda code: None)
    assert await _status(
        lambda: api.release_gone_hold(str(row.id), hold_id, session, MANAGER)) == 402  # fmt: skip

    class _Ops:
        @staticmethod
        def hold_refusal(*_args):
            return None

        @staticmethod
        def release_refusal(hold):
            return "already_released" if hold["released_at"] else None

    monkeypatch.setattr(api.legal_hold.module_loader, "get_module", lambda code: _Ops)
    api.release_gone_hold(str(row.id), hold_id, session, MANAGER)
    assert gone.active_holds(row) == []


def test_deleting_a_policy_keeps_the_record(session, settings):
    s = _backed_up(session)
    backups_api.delete_policy(str(s.host.id), session, MANAGER)
    assert _row(session).reason == gone.POLICY


def test_the_notice_goes_out_once(session, settings, monkeypatch):
    mails = []
    monkeypatch.setattr(notice, "mail", lambda db, compose: mails.append(compose()[1]))
    _s, row = _gone(session)
    other = _backed_up(session)
    other.host.last_access = jobs.now() - timedelta(days=40)
    session.commit()
    assert notice.tick(session) == 2
    assert row.notified_at is not None and other.policy.silent_notified_at is not None
    assert row.fqdn in mails[0] and other.host.fqdn in mails[0]
    assert notice.tick(session) == 0
    other.host.last_access = jobs.now()
    notice.tick(session)
    assert other.policy.silent_notified_at is None  # seen again: told again later
