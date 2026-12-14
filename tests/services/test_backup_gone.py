# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Backups of hosts that are gone (ROADMAP 28.24): the record kept when a
host or its policy goes, silent hosts, the off-site check, and both
removals carried out by the storage host's agent."""

# pylint: disable=redefined-outer-name,unused-argument,protected-access

import json
import uuid
from datetime import datetime, timedelta

import pytest

from backend.persistence import models
from backend.services import backup_gone as gone
from backend.services import backup_gone_offsite as cover
from backend.services import backup_gone_removal as removal
from backend.services import backup_gone_runs as runs
from backend.services import backup_jobs as jobs
from backend.services import backup_results as results
from tests.services.test_backup_results import (
    _setup,
    sent,
)  # noqa: F401  # pylint: disable=unused-import
from tests.test_backups_api import MANAGER

T1 = datetime(2026, 11, 1, 1, 0)
T2 = datetime(2026, 11, 2, 1, 0)
ABLE = json.dumps(["keep_yearly", "repo_list", "repo_destroy"])


@pytest.fixture
def settings(monkeypatch):
    store = {}
    monkeypatch.setattr(gone, "_get", lambda key, db=None: store.get(key))
    monkeypatch.setattr(gone, "_set", store.__setitem__)
    return store


def _backed_up(session, abilities=ABLE, holds=()):
    s = _setup(session)
    s.policy.storage_abilities = abilities
    s.policy.repository_bytes = 5_000_000
    for name, when in (("20261101T010000Z", T1), ("20261102T010000Z", T2)):
        session.add(models.BackupSnapshot(
            id=uuid.uuid4(), policy_id=s.policy.id, host_id=s.host.id, name=name,
            created_at=when, bytes=1000, signed=False, seen_at=when,
        ))  # fmt: skip
    for snapshot in holds:
        session.add(models.BackupLegalHold(
            policy_id=s.policy.id, host_id=s.host.id, snapshot=snapshot,
            owner="Case 7", reason="Counsel", placed_by="a@b.c", placed_at=T2,
        ))  # fmt: skip
    session.commit()
    return s


def _delete_host(session, s):
    kept = gone.retain_host(session, s.host.id, "admin@lab")
    # The test database does not enforce the cascades: do what they do.
    for model in (models.BackupSnapshot, models.BackupLegalHold, models.BackupPolicy):
        session.query(model).filter(model.host_id == s.host.id).delete()
    session.delete(s.host)
    session.commit()
    return kept


def _row(session):
    return session.query(models.BackupGoneRepository).one()


def _offsite(session, s, streams=(("full", T2 + timedelta(hours=1), None),)):
    """A cloud copy of the target's dataset with these streams."""
    copy = models.BackupOffsiteCopy(
        target_id=s.target.id, bucket="b", region="us-east-2", created_by="x",
        created_at=T1, lock_verified=True,
        host_datasets=json.dumps([{"name": "tank/restate", "used": 1, "send_bytes": 1,
                                   "mountpoint": "/srv/backups/restate"}]),
    )  # fmt: skip
    session.add(copy)
    session.flush()
    previous = None
    for index, (kind, taken, expires) in enumerate(streams):
        name = f"offsite-{index}"
        session.add(models.BackupOffsiteStream(
            id=uuid.uuid4(), copy_id=copy.id, dataset="tank/restate", snapshot=name,
            base_snapshot=previous if kind == "incremental" else None, kind=kind,
            key_id="k1", storage_class="DEEP_ARCHIVE", retention_days=210,
            parts="[]", part_count=1, bytes_stored=10, manifest_key="m",
            created_at=taken, uploaded_at=taken,
            expires_at=expires or datetime(2099, 1, 1),
        ))  # fmt: skip
        previous = name
    session.commit()
    return copy


# --- the record ---------------------------------------------------------------------


def test_deleting_a_host_keeps_its_backups_record(session):
    s = _backed_up(session, holds=("20261101T010000Z",))
    fqdn, host_id = s.host.fqdn, s.host.id
    assert _delete_host(session, s) == 1
    row = _row(session)
    assert (row.reason, row.fqdn, row.host_id) == (gone.DELETED, fqdn, host_id)
    assert row.repository_path == "/srv/backups/restate/" + row.repo_dir
    assert row.snapshot_count == 2 and row.newest_snapshot == "20261102T010000Z"
    assert row.repository_bytes == 5_000_000 and row.status == gone.KEPT
    assert [h["snapshot"] for h in gone.active_holds(row)] == ["20261101T010000Z"]
    assert row.retired_by == "admin@lab"


def test_a_failing_record_never_stops_the_deletion(session, monkeypatch):
    s = _backed_up(session)

    def broken(*_args, **_kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(gone, "retain_policy", broken)
    assert _delete_host(session, s) == 0
    assert session.query(models.Host).filter_by(id=s.host.id).first() is None


def test_a_host_without_backups_leaves_nothing(session):
    s = _setup(session)
    assert _delete_host(session, s) == 0
    assert session.query(models.BackupGoneRepository).count() == 0


def test_the_repository_before_encryption_is_kept_too(session):
    s = _backed_up(session)
    s.policy.repository_dir = "web-enc"
    s.policy.previous_repository_dir = jobs.repo_dir(s.host)
    session.add(models.BackupSnapshot(
        id=uuid.uuid4(), policy_id=s.policy.id, host_id=s.host.id,
        name="20261103T010000Z", repository_dir="web-enc",
        created_at=T2 + timedelta(days=1), signed=False, seen_at=T2,
    ))  # fmt: skip
    session.commit()
    assert _delete_host(session, s) == 2


def test_a_host_backing_up_again_reclaims_its_record(session):
    s = _backed_up(session)
    rows = gone.retain_policy(session, s.policy, s.host, gone.POLICY, "x")
    assert gone.reclaimed(session, rows[0])  # the live policy names it


# --- silent hosts -------------------------------------------------------------------


def test_a_host_silent_past_the_threshold_is_listed(session, settings):
    s = _backed_up(session)
    s.host.last_access = jobs.now() - timedelta(days=31)
    session.commit()
    assert gone.silent_hosts(session) == [(s.policy, s.host)]
    settings[gone.SETTING_DAYS] = 60
    assert not gone.silent_hosts(session)
    s.host.last_access = jobs.now()
    settings[gone.SETTING_DAYS] = 1
    assert not gone.silent_hosts(session)


def test_settings_are_bounded(settings):
    settings[gone.SETTING_DAYS] = 0
    settings[gone.SETTING_RULE] = "whatever"
    assert gone.threshold_days() == gone.DEFAULT_DAYS
    assert gone.safe_rule() == gone.RULE_ALL


# --- off-site coverage ---------------------------------------------------------------


def test_every_snapshot_in_a_complete_chain_is_covered(session):
    s = _backed_up(session)
    _offsite(session, s)
    _delete_host(session, s)
    found = removal.coverage_of(session, _row(session))
    assert (found["state"], found["covered"], found["total"]) == (cover.ALL, 2, 2)
    assert found["dataset"] == "tank/restate" and found["until"].startswith("2099")


def test_only_the_older_snapshot_before_a_point(session):
    s = _backed_up(session)
    _offsite(session, s, (("full", T1 + timedelta(hours=1), None),))
    _delete_host(session, s)
    found = removal.coverage_of(session, _row(session))
    assert found["state"] == cover.SOME and found["covered"] == 1
    assert not cover.satisfies(found, gone.RULE_NEWEST)


def test_a_broken_chain_or_no_copy_covers_nothing(session):
    s = _backed_up(session)
    _offsite(session, s, (("full", T1, datetime(2020, 1, 1)),
                          ("incremental", T2 + timedelta(hours=1), None)))  # fmt: skip
    _delete_host(session, s)
    assert removal.coverage_of(session, _row(session))["state"] == cover.NONE
    session.query(models.BackupOffsiteStream).delete()
    session.query(models.BackupOffsiteCopy).delete()
    found = removal.coverage_of(session, _row(session))
    assert found["state"] == cover.NONE and found["copy"] is False


def test_an_excluded_dataset_is_not_covered(session):
    s = _backed_up(session)
    copy = _offsite(session, s)
    copy.settings = json.dumps({"exclude": ["tank/restate"]})
    session.commit()
    _delete_host(session, s)
    found = removal.coverage_of(session, _row(session))
    assert found["state"] == cover.NONE and found["excluded"] is True


# --- refusals -------------------------------------------------------------------------


def test_refusals(session, settings):
    s = _backed_up(session, holds=("20261101T010000Z",))
    _delete_host(session, s)
    row = _row(session)
    assert removal.refusal(session, [row], removal.SAFE, None) == "held"
    row.holds = "[]"
    assert removal.refusal(session, [row], removal.SAFE, None) == "not_covered"
    assert removal.refusal(session, [row], removal.ANYWAY, "nope") == "name_mismatch"
    assert removal.refusal(session, [row], removal.ANYWAY, row.fqdn) is None
    row.storage_abilities = json.dumps(["keep_yearly"])
    session.flush()
    assert removal.refusal(session, [row], removal.ANYWAY, row.fqdn) == "needs_agent"


def test_the_newest_rule_allows_a_safe_removal(session, settings):
    s = _backed_up(session)
    _offsite(session, s, (("full", T2 + timedelta(hours=1), None),))
    _delete_host(session, s)
    row = _row(session)
    assert removal.refusal(session, [row], removal.SAFE, None) is None
    settings[gone.SETTING_RULE] = gone.RULE_NEWEST
    assert removal.refusal(session, [row], removal.SAFE, None) is None


# --- the removal, done by the storage host ---------------------------------------------


def test_removal_lists_first_then_destroys(session, sent, settings):
    s = _backed_up(session)
    nas_id = str(s.nas.id)
    _delete_host(session, s)
    row = _row(session)
    out = removal.start(session, MANAGER, [row], removal.ANYWAY)
    assert out["status"] == gone.CONFIRMING
    host_id, kind, params = sent[-1]
    assert (host_id, kind, params["action"]) == (nas_id, "backup_run", runs.ACTION_LIST)
    listing = {"run_id": params["run_id"], "status": "ok", "result": {"repositories": [
        {"path": row.repository_path, "id": "r-1", "bytes": 7},
        {"path": "/srv/backups/restate/old-host-1234abcd", "id": "r-2",
         "snapshots": 3, "newest": "20260101T000000Z",
         "newest_time": "2026-01-01T00:00:00Z", "encrypted": True, "hosts": [],
         "newest_host": None, "summaries_unread": 3, "grants": ["old-client"]},
        {"path": "/elsewhere/x", "id": "r-3"},
    ], "leftovers": [], "unreadable": [], "partial": False}}  # fmt: skip
    assert results.record_result(session, s.nas.id, listing) is None
    assert row.status == gone.REMOVING and row.repo_id == "r-1"
    destroy = sent[-1][2]
    assert destroy["action"] == runs.ACTION_DESTROY and destroy["repo_id"] == "r-1"
    assert destroy["repository"] == row.repository_path
    found = (
        session.query(models.BackupGoneRepository).filter_by(reason=gone.FOUND).one()
    )
    assert (found.fqdn, found.repo_id, found.snapshot_count) == ("old-host", "r-2", 3)
    assert (found.host_short_id, json.loads(found.grants)) == (
        "1234abcd",
        ["old-client"],
    )
    assert found.newest_at == datetime(2026, 1, 1)
    done = {"run_id": destroy["run_id"], "status": "ok", "result": {"bytes_freed": 7}}
    results.record_result(session, s.nas.id, done)
    assert (row.status, row.bytes_freed) == (gone.REMOVED, 7)


def test_a_refused_command_fails_the_removal(session, sent, settings):
    s = _backed_up(session)
    _delete_host(session, s)
    row = _row(session)
    row.repo_id = "r-1"
    removal.start(session, MANAGER, [row], removal.ANYWAY)
    assert row.status == gone.REMOVING
    assert results.record_command_result(session, {
        "command_id": row.removal_command_id, "success": False, "error": "held",
    })  # fmt: skip
    assert (row.status, row.removal_message) == (gone.FAILED, "held")


def test_a_result_from_another_host_is_ignored(session, sent, settings):
    s = _backed_up(session)
    _delete_host(session, s)
    row = _row(session)
    row.repo_id = "r-1"
    removal.start(session, MANAGER, [row], removal.ANYWAY)
    payload = {"run_id": str(row.removal_run_id), "status": "ok", "result": {}}
    assert runs.record_result(session, uuid.uuid4(), payload)
    assert row.status == gone.REMOVING


def test_a_listing_without_it_marks_it_absent(session):
    s = _backed_up(session)
    _delete_host(session, s)
    row = _row(session)
    assert runs.note_listing(session, row.target_id, {"other"}) == 1
    assert row.status == gone.ABSENT
    assert runs.note_listing(session, row.target_id, {row.repo_dir}) == 1
    assert row.status == gone.KEPT


def test_a_silent_job_fails_after_a_day(session, sent, settings):
    s = _backed_up(session)
    _delete_host(session, s)
    row = _row(session)
    row.repo_id = "r-1"
    removal.start(session, MANAGER, [row], removal.ANYWAY)
    assert runs.fail_silent(session, jobs.now() + timedelta(hours=25)) == 1
    assert (row.status, row.removal_message) == (gone.FAILED, "no_answer")


def test_no_scan_without_the_ability(session):
    s = _setup(session)
    assert runs.queue_scan(session, s.target, "x") is None
