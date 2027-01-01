# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Pack checksums an older rekey left stale (restate 6.0.0.10 rekey_sums):
counted and written again ON THE STORAGE HOST after a good read-back, then
checked; the false-"damaged" note stays only where that has not happened."""

# pylint: disable=redefined-outer-name,protected-access,unused-argument,unused-import
import json
from datetime import timedelta

from backend.persistence import models
from backend.services import backup_jobs as jobs
from backend.services import backup_rekey as rekey
from backend.services import backup_rekey_sums as sums
from backend.services import backup_results as results
from tests.services.test_backup_pq_signing_rekey import (  # noqa: F401
    _ready,
    loaded,
)
from tests.services.test_backup_results import (  # noqa: F401
    _result,
    _setup,
    sent,
)


def _rekeyed(session, s, abilities=(sums.ABILITY,)):
    _ready(session, s)
    s.policy.storage_abilities = json.dumps(
        ["sign", "post_quantum_keys", rekey.STORAGE_ABILITY, *abilities]
    )
    s.policy.rekey_requested_at = jobs.now() - timedelta(hours=2)
    s.policy.rekey_checked_at = jobs.now() - timedelta(hours=1)
    session.commit()


def _runs(session, action):
    return (
        session.query(models.BackupRun)
        .filter(models.BackupRun.action == action)
        .order_by(models.BackupRun.queued_at)
        .all()
    )


def _finish(session, run, status="ok", **result):
    results.record_result(session, run.host_id, _result(run, status, **result))
    session.commit()


def test_nothing_runs_before_a_read_back_or_on_an_older_storage_host(
    session, sent, loaded
):
    s = _setup(session)
    _ready(session, s)
    assert sums.phase(session, s.policy) == sums.NOT_YET
    assert sums.tick(session, s.policy) is False
    _rekeyed(session, s, abilities=())
    assert sums.phase(session, s.policy) == sums.UNSUPPORTED
    assert rekey.tick(session, s.policy) is False
    assert _runs(session, sums.DRY) == []


def test_stale_sums_are_counted_written_and_checked_on_the_storage_host(
    session, sent, loaded
):
    s = _setup(session)
    _rekeyed(session, s)
    assert sums.phase(session, s.policy) == sums.MEASURING
    assert rekey.tick(session, s.policy) is True  # the rekey's tick runs it
    dry = _runs(session, sums.DRY)[-1]
    assert str(dry.host_id) == str(s.nas.id)  # the storage host, never the client
    assert sent[-1][2]["action"] == "rekey_sums" and sent[-1][2]["dry_run"] is True
    assert sums.tick(session, s.policy) is False  # once
    _finish(session, dry, sums_rewritten=12)
    repair = _runs(session, sums.REPAIR)[-1]
    assert str(repair.host_id) == str(s.nas.id)
    assert sent[-1][2]["dry_run"] is False
    assert sums.phase(session, s.policy) == sums.REPAIRING
    _finish(session, repair, sums_rewritten=12)
    check = _runs(session, "check")[-1]
    assert str(check.host_id) == str(s.nas.id)
    assert json.loads(check.parameters)["after_sums"] is True
    assert sums.phase(session, s.policy) == sums.CHECKING
    _finish(session, check)
    assert sums.phase(session, s.policy) == sums.REPAIRED
    view = rekey.state(session, s.policy)["checksums"]
    assert view["state"] == sums.REPAIRED
    assert view["dry_run"]["sums_rewritten"] == 12
    assert view["check"]["status"] == "ok"


def test_none_stale_means_no_repair(session, sent, loaded):
    s = _setup(session)
    _rekeyed(session, s)
    rekey.tick(session, s.policy)
    _finish(session, _runs(session, sums.DRY)[-1], sums_rewritten=0)
    assert _runs(session, sums.REPAIR) == []
    assert sums.phase(session, s.policy) == sums.CLEAN
    assert sums.settled(session, s.policy)


def test_a_failed_count_or_repair_is_shown(session, sent, loaded):
    s = _setup(session)
    _rekeyed(session, s)
    rekey.tick(session, s.policy)
    _finish(session, _runs(session, sums.DRY)[-1], "failed")
    assert sums.phase(session, s.policy) == sums.REPAIR_FAILED
    assert _runs(session, sums.REPAIR) == []
    s2 = _setup(session)
    _rekeyed(session, s2)
    rekey.tick(session, s2.policy)
    dry = [r for r in _runs(session, sums.DRY) if r.policy_id == s2.policy.id][-1]
    _finish(session, dry, sums_rewritten=3)
    repair = [r for r in _runs(session, sums.REPAIR) if r.policy_id == s2.policy.id]
    _finish(session, repair[-1], "failed")
    assert sums.phase(session, s2.policy) == sums.REPAIR_FAILED
    assert not sums.settled(session, s2.policy)


def test_the_damaged_note_goes_once_the_storage_host_wrote_the_sums(
    session, sent, loaded
):
    s = _setup(session)
    _rekeyed(session, s)
    rekey.tick(session, s.policy)
    _finish(session, _runs(session, sums.DRY)[-1], sums_rewritten=0)
    check = jobs.queue_run(session, s.policy, s.nas.id, "check")
    session.commit()
    _finish(session, check, "failed", metadata_only=True)
    assert "post-quantum" not in (check.message or "")  # a real failure now
    s2 = _setup(session)
    _rekeyed(session, s2, abilities=())  # an older storage host: still noted
    check2 = jobs.queue_run(session, s2.policy, s2.nas.id, "check")
    session.commit()
    _finish(session, check2, "failed", metadata_only=True)
    assert "post-quantum" in (check2.message or "")


def test_every_sums_action_fits_the_run_column():
    for action in (sums.DRY, sums.REPAIR):
        assert len(action) <= 16
