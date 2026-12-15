# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Backups of hosts that are gone with restate's real repos / destroy
(ROADMAP 28.24): partial listings, cut-off removals, busy, protected,
identity by layout; copies on another target kept and counted toward a
safe removal; the warning ahead of the cloud copy expiring."""

# pylint: disable=redefined-outer-name,unused-argument,protected-access

import json
import uuid
from datetime import datetime, timedelta
from unittest.mock import patch

from backend.persistence import models
from backend.services import backup_gone as gone
from backend.services import backup_gone_copies as copies
from backend.services import backup_gone_expiry as expiry
from backend.services import backup_gone_removal as removal
from backend.services import backup_gone_runs as runs
from backend.services import backup_results as results
from tests.services.test_backup_gone import (  # noqa: F401  pylint: disable=unused-import
    T2,
    _backed_up,
    _delete_host,
    _offsite,
    _row,
    sent,
    settings,
)
from tests.test_backups_api import MANAGER

RID = "0123456789abcdef0123456789abcdef"


def _gone_row(session, s):
    _delete_host(session, s)
    return _row(session)


def _scan(session, s, sent, repos, **extra):
    scan = runs.queue_scan(session, s.target, "admin")
    params = sent[-1][2]
    result = {"repositories": repos, "leftovers": [], "unreadable": [],
              "partial": False}  # fmt: skip
    result.update(extra)
    payload = {"run_id": params["run_id"], "status": "ok", "result": result}
    results.record_result(session, s.nas.id, payload)
    session.commit()  # as the result handler does
    return scan


def test_versions_are_named():
    assert runs.needs() == {"restate": "5.6.0.0", "agent": "3.16.1.0"}


def test_identity_from_the_layout():
    assert runs.layout("web1.lab-02dc027d") == {"fqdn": "web1.lab", "short": "02dc027d"}
    assert runs.layout("mtlab-d-host2-02dc027d-enc") == {
        "fqdn": "mtlab-d-host2", "short": "02dc027d"}  # fmt: skip
    assert runs.layout("a-deadbeef-cafebabe")["fqdn"] == "a-deadbeef"
    assert runs.layout("not-ours") == {"fqdn": None, "short": None}
    assert runs.layout(".restate-destroying-x-02dc027d")["fqdn"] is None


def test_a_partial_listing_marks_nothing_absent(session, sent, settings):
    s = _backed_up(session)
    row = _gone_row(session, s)
    scan = _scan(session, s, sent, [], partial=True,
                 unreadable=[{"path": "/srv/backups/restate/x", "error": "denied"}])  # fmt: skip
    assert scan.status == "ok" and scan.partial is True
    assert row.status == gone.KEPT
    assert json.loads(scan.unreadable)[0]["error"] == "denied"
    _scan(session, s, sent, [])
    assert row.status == gone.ABSENT


def test_protect_and_grants_are_recorded(session, sent, settings):
    s = _backed_up(session)
    row = _gone_row(session, s)
    _scan(session, s, sent, [{"path": row.repository_path, "id": RID, "bytes": 9,
                             "protected": False, "append_only": True,
                             "grants": ["web1"]}])  # fmt: skip
    assert (row.repo_id, row.protected, json.loads(row.grants)) == (RID, True, ["web1"])


def test_a_leftover_marks_its_row_partly_removed(session, sent, settings):
    s = _backed_up(session)
    row = _gone_row(session, s)
    row.repo_id = RID
    left = "/srv/backups/restate/" + runs.STAGING + RID
    _scan(session, s, sent, [], leftovers=[{"path": left, "id": RID}])
    assert (row.status, row.removal_message) == (gone.FAILED, runs.PARTLY)
    # One nothing names becomes a found row, so it can be finished too.
    other = "f" * 32
    _scan(session, s, sent, [], leftovers=[{"path": left, "id": RID},
                                           {"path": left[:-32] + other, "id": other}])  # fmt: skip
    found = session.query(models.BackupGoneRepository).filter_by(repo_id=other).one()
    assert found.reason == gone.FOUND and found.status == gone.FAILED


def test_destroy_says_whether_protected_may_go(session, sent, settings):
    s = _backed_up(session)
    s.policy.storage_protects = True
    session.commit()
    row = _gone_row(session, s)
    assert row.sysmanage_protected is True
    row.repo_id = RID
    removal.start(session, MANAGER, [row], removal.ANYWAY)
    assert sent[-1][2]["even_protected"] is True
    found = models.BackupGoneRepository(reason=gone.FOUND, protected=True)
    assert removal.even_protected(found)
    found.protected = False
    assert not removal.even_protected(found)
    assert not removal.even_protected(models.BackupGoneRepository(reason=gone.DELETED,
                                                                  protected=True))  # fmt: skip


def test_busy_and_partly_removed_answers(session, sent, settings):
    s = _backed_up(session)
    row = _gone_row(session, s)
    row.repo_id = RID
    removal.start(session, MANAGER, [row], removal.ANYWAY)
    busy = {"run_id": str(row.removal_run_id), "status": "failed",
            "result": {"reason": "busy", "retryable": True, "errors": ["locked"]}}  # fmt: skip
    results.record_result(session, s.nas.id, busy)
    assert (row.status, row.removal_message) == (gone.FAILED, runs.BUSY)
    assert row.status in gone.REMOVABLE  # asked again by hand
    removal.start(session, MANAGER, [row], removal.ANYWAY)
    cut = {"run_id": str(row.removal_run_id), "status": "failed",
           "result": {"reason": "partly_removed", "left_at": "/x", "errors": ["e"]}}  # fmt: skip
    results.record_result(session, s.nas.id, cut)
    assert row.removal_message == runs.PARTLY
    removal.start(session, MANAGER, [row], removal.ANYWAY)
    done = {"run_id": str(row.removal_run_id), "status": "ok",
            "result": {"bytes_freed": 0, "already_gone": True}}  # fmt: skip
    results.record_result(session, s.nas.id, done)
    assert row.status == gone.REMOVED


def test_a_confirming_row_not_listed_fails_plainly(session, sent, settings):
    s = _backed_up(session)
    row = _gone_row(session, s)
    removal.start(session, MANAGER, [row], removal.ANYWAY)
    assert row.status == gone.CONFIRMING
    params = sent[-1][2]
    results.record_result(session, s.nas.id, {
        "run_id": params["run_id"], "status": "ok",
        "result": {"repositories": [], "partial": True, "leftovers": [],
                   "unreadable": []}})  # fmt: skip
    assert (row.status, row.removal_message) == (gone.FAILED, "not_listed")


# --- copies on another target ------------------------------------------------------


def _replica(session, s, names):
    far = models.BackupTarget(
        id=uuid.uuid4(), name="far", host_mount_point="/mnt/far",
        storage_host_id=s.nas.id, storage_path="/srv/far/restate",
        max_concurrent=1, seal_mode="none", transport="proxy",
        created_at=T2, updated_at=T2,
    )  # fmt: skip
    session.add(far)
    session.flush()
    replica = models.BackupReplica(
        policy_id=s.policy.id, target_id=far.id, repo_dir="copy-of-web",
        snapshots=json.dumps(names), repository_bytes=77, created_at=T2,
        updated_at=T2, abilities=json.dumps(["repo_list", "repo_destroy"]),
    )  # fmt: skip
    session.add(replica)
    session.commit()
    return far


def test_a_copy_on_another_target_is_kept_and_counts(session, sent, settings):
    s = _backed_up(session)
    far = _replica(session, s, ["20261101T010000Z", "20261102T010000Z"])
    _delete_host(session, s)
    session.query(models.BackupReplica).delete()  # the cascade
    session.commit()
    rows = session.query(models.BackupGoneRepository).all()
    primary = next(r for r in rows if r.copy_of is None)
    copy = next(r for r in rows if r.copy_of is not None)
    assert copy.copy_of == primary.id and copy.target_id == far.id
    assert (copy.snapshot_count, copy.repository_bytes) == (2, 77)
    assert copy.repository_path == "/srv/far/restate/copy-of-web"
    found = removal.coverage_of(session, primary)
    assert found["state"] == "all" and found["copies"][0]["covered"] == 2
    assert removal.refusal(session, [primary], removal.SAFE, None) is None
    # The host's own repository covers the copy too, while it is there.
    assert removal.coverage_of(session, copy)["state"] == "all"
    primary.status = gone.REMOVED
    assert removal.coverage_of(session, copy)["state"] != "all"


def test_a_copy_missing_the_newest_is_not_enough(session, sent, settings):
    s = _backed_up(session)
    _replica(session, s, ["20261101T010000Z"])
    _delete_host(session, s)
    primary = session.query(models.BackupGoneRepository).filter_by(copy_of=None).one()
    assert removal.coverage_of(session, primary)["state"] == "some"
    settings[gone.SETTING_RULE] = gone.RULE_NEWEST
    assert removal.refusal(session, [primary], removal.SAFE, None) == "not_covered"


def test_a_silent_hosts_live_copy_counts(session):
    s = _backed_up(session)
    _replica(session, s, ["20261101T010000Z", "20261102T010000Z"])
    peers = copies.live_peers(session, s.policy)
    snaps = [{"name": "20261101T010000Z"}, {"name": "20261102T010000Z"}]
    found = copies.combine({"state": "none", "snapshots": []}, snaps, peers)
    assert found["state"] == "all" and found["covered"] == 2


# --- the cloud copy expiring --------------------------------------------------------


def test_expiry_settings(settings):
    assert gone.expiry_days() == gone.DEFAULT_EXPIRY_DAYS
    gone.save_settings(30, "all", 14)
    assert gone.expiry_days() == 14
    settings[gone.SETTING_EXPIRY] = 0
    assert gone.expiry_days() == gone.DEFAULT_EXPIRY_DAYS


def test_a_warning_before_the_cloud_copy_expires(session, settings):
    s = _backed_up(session)
    until = datetime(2027, 1, 10)
    _offsite(session, s, streams=(("full", T2 + timedelta(hours=1), until),))
    row = _gone_row(session, s)
    expiry._LAST.clear()
    mails = []
    with patch("backend.services.backup_gone_notice.mail",
               side_effect=lambda db, compose: mails.append(compose()[1])):  # fmt: skip
        assert expiry.tick(session, datetime(2026, 11, 1)) == 0  # too far ahead
        expiry._LAST.clear()
        assert expiry.tick(session, datetime(2026, 12, 20)) == 1
        assert row.expiry_warned_until == until
        assert "2027-01-10" in mails[-1]
        expiry._LAST.clear()
        assert expiry.tick(session, datetime(2026, 12, 21)) == 0  # told once
        assert expiry.tick(session, datetime(2026, 12, 22)) == 0  # hourly at most
    audit = session.query(models.AuditLog).filter(
        models.AuditLog.description
        == "Cloud copy of a gone host's backups expires soon"
    )
    assert audit.count() == 1
