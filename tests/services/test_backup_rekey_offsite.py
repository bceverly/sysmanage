# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""ROADMAP 28.18: the off-site cloud copy follows a post-quantum rekey.

What must hold:
  * the cost is stated before anything starts: the rekey's state carries
    the cloud copy's estimate (the rewritten files in the next incremental,
    a new full, no retrieval, no early deletion, what deleting the older
    streams now would cost and when they leave the bucket), and ``start``
    is refused until the administrator acknowledged it;
  * prices come from the one table (offsite_prices);
  * after the read-back an administrator may ask for a new full of the
    repository's dataset: the next upload puts it first (planned) or drops
    its base (unplanned) until a full taken after the read-back lands;
    status and failures are shown;
  * nothing is held back: without a request the plan is unchanged, and
    after a lapse the estimate is still shown while a new full is refused.
"""

# pylint: disable=redefined-outer-name,protected-access,unused-argument,unused-import
import json
import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from backend.api import backups_rekey as api
from backend.persistence import models
from backend.services import backup_jobs as jobs
from backend.services import backup_offsite as offsite
from backend.services import backup_offsite_runs as runs
from backend.services import backup_offsite_secrets as secrets
from backend.services import backup_rekey as rekey
from backend.services import backup_rekey_offsite as rekey_offsite
from backend.services import offsite_prices as prices
from tests.services.test_backup_offsite import (  # noqa: F401
    FakeEngine,
    _copy,
    licensed,
    vault,
)
from tests.services.test_backup_pq_signing_rekey import (  # noqa: F401
    _ready,
    loaded,
)
from tests.services.test_backup_results import (  # noqa: F401
    _setup,
    sent,
)

GB = 10**9
ADMIN = SimpleNamespace(id=1, userid="admin@example.com", has_role=lambda _r: True)


def _repo(s):
    return "/srv/backups/restate/" + jobs.repo_dir(s.host)


def _listed(copy, s, own_dataset=True, exclude=False):
    rows = [{"name": "tank/restate", "mountpoint": "/srv/backups/restate",
             "compressed_bytes": 300 * GB},
            {"name": "tank/restate/nas", "mountpoint": "/srv/backups/restate/nas",
             "compressed_bytes": 5 * GB}]  # fmt: skip
    if own_dataset:
        rows.append({"name": "tank/restate/web", "mountpoint": _repo(s),
                     "compressed_bytes": 100 * GB})  # fmt: skip
    copy.host_datasets = json.dumps(rows)
    if exclude:
        copy.settings = json.dumps({"exclude": ["tank/restate"]})


def _stream(session, copy, kind, created, size, days=210, base=None, key_id=None):
    row = models.BackupOffsiteStream(
        id=uuid.uuid4(), copy_id=copy.id, dataset="tank/restate/web",
        snapshot="sysmanage-offsite-" + created.strftime("%Y%m%dT%H%M%SZ"),
        base_snapshot=base, kind=kind,
        key_id=key_id or secrets.current_key(session, copy.id).key_id,
        storage_class="DEEP_ARCHIVE", retention_days=days, parts="[]", part_count=1,
        bytes_stored=size, manifest_key="nas/m/x", created_at=created,
        uploaded_at=created + timedelta(minutes=5),
        expires_at=created + timedelta(days=days),
    )  # fmt: skip
    session.add(row)
    session.commit()
    return row


@pytest.fixture
def cloud(session, vault, licensed, loaded):
    s = _setup(session)
    _ready(session, s)
    copy = _copy(session, s)
    _listed(copy, s)
    session.commit()
    return SimpleNamespace(s=s, copy=copy)


# --- the price table -------------------------------------------------------


def test_prices_live_in_one_table():
    assert (
        runs.THAW_PRICES is prices.THAW
        and runs.TRANSFER_PER_GB == prices.TRANSFER_PER_GB
    )
    assert prices.stored_usd("DEEP_ARCHIVE", 1000 * GB, 30) == pytest.approx(0.99)
    assert prices.early_deletion_usd("DEEP_ARCHIVE", 1000 * GB, 150) == pytest.approx(
        0.99
    )
    assert prices.early_deletion_usd("DEEP_ARCHIVE", 1000 * GB, 200) == 0.0
    assert prices.early_deletion_usd("STANDARD", 1000 * GB, 0) == 0.0
    assert prices.storage_price("ONEZONE") == prices.STORAGE_GB_MONTH["STANDARD"]
    assert prices.puts_usd("DEEP_ARCHIVE", 2000) == pytest.approx(0.10)


# --- the estimate -----------------------------------------------------------


def test_no_estimate_without_a_cloud_copy(session, loaded):
    s = _setup(session)
    assert rekey_offsite.estimate(session, s.policy) is None
    assert rekey_offsite.covers(session, s.policy) is False


def test_the_estimate_states_every_cost(session, cloud):
    now = offsite.now()
    full = _stream(session, cloud.copy, "full", now - timedelta(days=30), 100 * GB)
    _stream(session, cloud.copy, "incremental", now - timedelta(days=10), GB, days=180)
    found = rekey_offsite.estimate(session, cloud.s.policy, {"bytes": 50 * GB}, at=now)
    assert found["dataset"] == "tank/restate/web" and found["shared"] is False
    assert found["storage_class"] == "DEEP_ARCHIVE" and found["minimum_days"] == 180
    assert found["rewrapped_bytes"] == 50 * GB and found["rewrapped_measured"] is True
    # 50 GB for 180 days, plus 187 parts of 256 MiB
    assert found["incremental_usd"] == round(50 * 0.00099 * 6 + 187 * 0.05 / 1000, 2)
    # a new full: 100 GB for the monthly class (210 days), 373 parts
    assert found["full_usd"] == round(100 * 0.00099 * 7 + 373 * 0.05 / 1000, 2)
    assert found["retrieval_usd"] == 0.0 and found["early_deletion_usd"] == 0.0
    assert found["old_streams"] == 2 and found["old_bytes"] == 101 * GB
    assert found["old_until"] == full.expires_at.isoformat()
    # deleting now: 150 days left of the full, 170 of the incremental
    want = 100 * 0.00099 * 150 / 30 + 0.00099 * 170 / 30
    assert found["delete_now_usd"] == round(want, 2)


def test_without_a_dry_run_the_whole_dataset_is_the_bound(session, cloud):
    found = rekey_offsite.estimate(session, cloud.s.policy, None)
    assert found["rewrapped_bytes"] == 100 * GB and found["rewrapped_measured"] is False
    assert found["old_streams"] == 0 and found["old_until"] is None


def test_a_repository_inside_the_storage_dataset_says_it_is_shared(session, cloud):
    _listed(cloud.copy, cloud.s, own_dataset=False)
    found = rekey_offsite.estimate(session, cloud.s.policy, None)
    assert found["dataset"] == "tank/restate" and found["shared"] is True
    assert found["full_bytes"] == 300 * GB


def test_a_dataset_the_copy_leaves_out_has_no_estimate(session, cloud):
    _listed(cloud.copy, cloud.s, exclude=True)
    assert rekey_offsite.estimate(session, cloud.s.policy, None) is None
    cloud.copy.settings = None
    cloud.copy.enabled = False
    assert rekey_offsite.covers(session, cloud.s.policy) is False


def test_the_rekey_state_carries_the_estimate(session, cloud):
    state = rekey.state(session, cloud.s.policy)
    assert state["state"] == rekey.IDLE
    assert state["offsite_cloud"]["dataset"] == "tank/restate/web"
    assert state["offsite_follow_up"] is None  # nothing read back yet


def test_a_broken_estimate_never_breaks_the_panel(session, cloud, monkeypatch):
    def boom(*_args, **_kw):
        raise ValueError("bad listing")

    monkeypatch.setattr(rekey_offsite, "estimate", boom)
    state = rekey.state(session, cloud.s.policy)
    assert state["offsite_cloud"] is None and state["state"] == rekey.IDLE


# --- the rekey starts only once the cost was acknowledged ----------------------


def test_start_needs_the_offsite_cost_acknowledged(session, cloud, sent):
    policy = cloud.s.policy
    with pytest.raises(rekey.RekeyRefused) as refused:
        rekey.start(session, policy, jobs.now())
    assert refused.value.code == "offsite_cost" and policy.rekey_requested_at is None
    policy.rekey_offsite_full_at = jobs.now()
    rekey.start(session, policy, jobs.now(), offsite_ack=True)
    assert policy.rekey_requested_at is not None
    assert policy.rekey_offsite_full_at is None  # a new rekey, a new follow-up


def test_start_without_a_cloud_copy_needs_no_acknowledgment(session, sent, loaded):
    s = _setup(session)
    _ready(session, s)
    rekey.start(session, s.policy, jobs.now())
    assert s.policy.rekey_requested_at is not None


def test_the_api_start_takes_the_acknowledgment(session, cloud, sent):
    host = str(cloud.s.host.id)
    with pytest.raises(HTTPException) as refused:
        api.rekey_start(host, session, ADMIN)
    assert refused.value.status_code == 409 and "off-site" in refused.value.detail
    body = api.StartBody(confirm_offsite_cost=True)
    assert api.rekey_start(host, session, ADMIN, body)["state"] == rekey.WAITING


# --- the new full after the read-back ------------------------------------------


def _checked(session, cloud):
    policy = cloud.s.policy
    policy.rekey_requested_at = jobs.now() - timedelta(days=1)
    policy.rekey_checked_at = jobs.now() - timedelta(hours=1)
    session.commit()
    return policy


def test_a_new_full_waits_for_the_read_back(session, cloud):
    with pytest.raises(rekey_offsite.OffsiteFullRefused) as refused:
        rekey_offsite.request_full(session, cloud.s.policy, jobs.now())
    assert refused.value.code == "not_checked"


def test_without_a_request_the_plan_is_unchanged(session, cloud, sent):
    _checked(session, cloud)
    assert rekey_offsite.forced_fulls(session, cloud.copy) == []
    params = {"planned": True, "fulls": ["tank/restate/nas"], "bases": {}}
    assert rekey_offsite.apply_to_plan(session, cloud.copy, params) == []
    assert params["fulls"] == ["tank/restate/nas"]


def test_a_requested_full_drops_the_base_until_it_lands(session, cloud, sent):
    policy = _checked(session, cloud)
    base = _stream(
        session, cloud.copy, "full", jobs.now() - timedelta(days=3), 100 * GB
    )
    run = runs.queue_upload(session, cloud.copy.id, "ops")
    assert sent[-1][2]["bases"] == {"tank/restate/web": base.snapshot}
    run.status = offsite.OK
    session.commit()
    rekey_offsite.request_full(session, policy, jobs.now())
    session.commit()
    view = rekey.state(session, policy)["offsite_follow_up"]
    assert view["full_state"] == rekey_offsite.REQUESTED and view["synced_at"] is None
    with pytest.raises(rekey_offsite.OffsiteFullRefused) as busy:
        rekey_offsite.request_full(session, policy, jobs.now())
    assert busy.value.code == "busy"
    runs.queue_upload(session, cloud.copy.id, "ops")
    assert "tank/restate/web" not in sent[-1][2]["bases"]  # the agent sends a full
    assert (
        rekey_offsite.follow_up(session, policy)["full_state"]
        == rekey_offsite.UPLOADING
    )
    landed = _stream(session, cloud.copy, "full", jobs.now(), 100 * GB)
    view = rekey_offsite.follow_up(session, policy)
    assert view["full_state"] == rekey_offsite.DONE
    assert view["full_done_at"] == landed.uploaded_at.isoformat()
    assert view["synced_at"] == landed.uploaded_at.isoformat()
    assert rekey_offsite.forced_fulls(session, cloud.copy) == []


def test_a_planned_run_puts_the_requested_full_first(session, cloud):
    policy = _checked(session, cloud)
    rekey_offsite.request_full(session, policy, jobs.now())
    session.commit()
    params = {"planned": True, "fulls": ["tank/restate/nas", "tank/restate/web"],
              "bases": {"tank/restate/web": "s"}}  # fmt: skip
    assert rekey_offsite.apply_to_plan(session, cloud.copy, params) == [
        "tank/restate/web"
    ]
    # first among the fulls; the incremental from its base still goes
    assert params["fulls"] == ["tank/restate/web", "tank/restate/nas"]
    assert params["bases"] == {"tank/restate/web": "s"}


def test_a_failed_upload_is_shown_and_the_full_is_tried_again(session, cloud, sent):
    policy = _checked(session, cloud)
    rekey_offsite.request_full(session, policy, jobs.now())
    session.commit()
    run = runs.queue_upload(session, cloud.copy.id, "ops")
    run.status = offsite.FAILED
    run.message = "the bucket refused the upload"
    session.commit()
    view = rekey_offsite.follow_up(session, policy)
    assert view["full_state"] == rekey_offsite.FAILED
    assert view["message"] == "the bucket refused the upload"
    assert rekey_offsite.forced_fulls(session, cloud.copy) == ["tank/restate/web"]
    rekey_offsite.request_full(session, policy, jobs.now())  # asking again is fine


def test_a_planning_failure_never_stops_the_upload(session, cloud, monkeypatch):
    def boom(*_args):
        raise KeyError("datasets")

    monkeypatch.setattr(rekey_offsite, "forced_fulls", boom)
    params = {"bases": {"a": "b"}}
    assert rekey_offsite.apply_to_plan(session, cloud.copy, params) == []
    assert params == {"bases": {"a": "b"}}


def test_after_a_lapse_the_estimate_stays_and_a_new_full_is_refused(
    session, cloud, monkeypatch
):
    policy = _checked(session, cloud)
    rekey_offsite.request_full(session, policy, jobs.now())
    _stream(session, cloud.copy, "full", jobs.now() - timedelta(days=40), 100 * GB)
    monkeypatch.setattr(offsite, "engine", lambda: None)
    found = rekey_offsite.estimate(session, policy, None)
    assert found["full_days"] == 210 and found["incremental_days"] == 180
    assert (
        rekey_offsite.follow_up(session, policy)["full_state"] == rekey_offsite.FROZEN
    )
    policy.rekey_offsite_full_at = None
    with pytest.raises(rekey_offsite.OffsiteFullRefused) as refused:
        rekey_offsite.request_full(session, policy, jobs.now())
    assert refused.value.code == "no_engine"


SEEN = api.FollowUpBody(confirm_cost=True)


def test_the_api_offsite_full(session, cloud):
    host = str(cloud.s.host.id)
    with pytest.raises(HTTPException) as early:
        api.rekey_offsite_full(host, SEEN, session, ADMIN)
    assert early.value.status_code == 409
    viewer = SimpleNamespace(id=2, userid="v@example.com", has_role=lambda _r: False)
    with pytest.raises(HTTPException) as denied:
        api.rekey_offsite_full(host, SEEN, session, viewer)
    assert denied.value.status_code == 403
    _checked(session, cloud)
    with pytest.raises(HTTPException) as unconfirmed:  # the cost first (28.5)
        api.rekey_offsite_full(host, None, session, ADMIN)
    assert unconfirmed.value.status_code == 409
    state = api.rekey_offsite_full(host, SEEN, session, ADMIN)
    assert state["offsite_follow_up"]["full_state"] == rekey_offsite.REQUESTED
    with pytest.raises(HTTPException) as busy:
        api.rekey_offsite_full(host, SEEN, session, ADMIN)
    assert busy.value.status_code == 409


# --- restate's stale .sum after a rekey (2026-12-26) ------------------------------


def _check_run(session, s, status, result, queued):
    run = models.BackupRun(
        id=uuid.uuid4(), policy_id=s.policy.id, host_id=s.nas.id, action="check",
        status=status, queued_at=queued, message="2 packs damaged",
        result=json.dumps(result), parameters=json.dumps({"action": "check"}),
    )  # fmt: skip
    session.add(run)
    session.commit()
    return run


def test_a_failed_keyless_check_after_a_rekey_says_why(session, cloud):
    s = cloud.s
    s.policy.rekey_requested_at = jobs.now() - timedelta(days=1)
    run = _check_run(session, s, "failed", {"metadata_only": True}, jobs.now())
    assert rekey.note_stale_sums(run, s.policy) is True
    assert run.message.startswith(
        "2 packs damaged. After a move onto the post-quantum key"
    )


def test_no_note_without_a_rekey_or_for_a_full_read(session, cloud):
    s = cloud.s
    run = _check_run(session, s, "failed", {"metadata_only": True}, jobs.now())
    assert rekey.note_stale_sums(run, s.policy) is False  # never rekeyed
    s.policy.rekey_requested_at = jobs.now()
    early = _check_run(session, s, "failed", {"metadata_only": True},
                       jobs.now() - timedelta(days=2))  # fmt: skip
    assert rekey.note_stale_sums(early, s.policy) is False  # before the rekey
    full = _check_run(session, s, "failed", {"read_all": True}, jobs.now())
    assert rekey.note_stale_sums(full, s.policy) is False
    good = _check_run(session, s, "ok", {"metadata_only": True}, jobs.now())
    assert rekey.note_stale_sums(good, s.policy) is False
    assert full.message == "2 packs damaged"


def test_the_note_fits_the_message_column(session, cloud):
    s = cloud.s
    s.policy.rekey_requested_at = jobs.now() - timedelta(days=1)
    run = _check_run(session, s, "failed", {"metadata_only": True}, jobs.now())
    run.message = "x" * 1000
    rekey.note_stale_sums(run, s.policy)
    assert len(run.message) <= 1000 and run.message.endswith("post-quantum key")
