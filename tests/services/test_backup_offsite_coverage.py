# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Nothing on a storage host is backed up nowhere, and the cloud copy rolls
its fulls (2026-12-20).

What must hold:
  * a storage host with no cloud copy is a problem (its backups and data
    pools exist only there), unless a replica holds its backups and it has
    no ZFS pool; a frozen copy is a problem; datasets of the data pools or
    the backups the copy leaves out are a problem, named, with why; a first
    copy still going is shown but is not a problem -- in every edition;
  * the data pools are in the copy once the engine plans rolling fulls, and
    an older agent's list is classified the agent's way (every pool but the
    one ``/`` is on);
  * an upload's plan comes from the engine's rolling plan, with the newest
    restore point by snapshot name, its full's start and retention, the
    measured rate and the automatic interval;
  * a rolling full and its night's incremental of the same snapshot: the
    full wins in a chain, and it is one restore point.
"""

# pylint: disable=redefined-outer-name,protected-access,unused-argument
import json
import uuid
from datetime import datetime, timedelta

import pytest

from backend.persistence import models
from backend.services import backup_offsite as offsite
from backend.services import backup_offsite_coverage as coverage
from backend.services import backup_offsite_runs as runs
from backend.services import backup_offsite_schedule as schedule
from backend.services import backup_views as views
from tests.services.test_backup_offsite import (  # noqa: F401  # pylint: disable=unused-import
    FakeEngine,
    _copy,
    _stream,
    vault,
)
from tests.services.test_backup_results import (  # noqa: F401  # pylint: disable=unused-import
    _setup,
    sent,
)

TB = 10**12


class RollingEngine(FakeEngine):
    """FakeEngine plus the rolling-fulls functions, recording their calls."""

    calls: dict = {}

    @staticmethod
    def offsite_rolling_plan(settings, storage_class, key_id, datasets, wanted, now,
                             rate_bps=None, window_minutes=None):  # fmt: skip
        RollingEngine.calls["plan"] = {"settings": settings, "datasets": datasets,
                                       "wanted": wanted, "rate": rate_bps,
                                       "window": window_minutes}  # fmt: skip
        bases = {n: s["last_snapshot"] for n, s in datasets.items() if s["chain_ok"]}
        return {"bases": bases, "fulls": sorted(n for n in wanted if n not in bases),
                "yearly": [], "planned": True, "full_window_minutes": window_minutes,
                "full_class": "monthly",
                "retention": {"full_days": 270, "incremental_days": 180,
                              "yearly_days": 2645}}  # fmt: skip

    @staticmethod
    def offsite_rolling_estimate(settings, storage_class, key_id, datasets, wanted, now,
                                 rate_bps=None, window_minutes=None, incremental_per_day=0):  # fmt: skip
        return {"interval_days": settings.get("auto_full_days"), "automatic": True,
                "total_bytes": sum(w["bytes"] for w in wanted.values())}  # fmt: skip

    @staticmethod
    def offsite_window_minutes(settings, start_local, max_minutes=None):
        return min(660, max_minutes if max_minutes is not None else 660)

    @staticmethod
    def offsite_measured_rate(pairs):
        rates = [b / s for b, s in pairs if s > 0 and b >= 10**9]
        return sorted(rates)[len(rates) // 2] if rates else None

    @staticmethod
    def offsite_auto_interval(
        settings, total, rate, churn, start_local, max_minutes=None
    ):
        return {"days": 90 if total >= 4 * TB else 30, "fits": True}


@pytest.fixture
def rolling(monkeypatch):
    monkeypatch.setattr(offsite, "engine", RollingEngine)
    monkeypatch.setattr(offsite, "airgapped", lambda: False)


@pytest.fixture
def old_engine(monkeypatch):
    monkeypatch.setattr(offsite, "engine", FakeEngine)
    monkeypatch.setattr(offsite, "airgapped", lambda: False)


NAS_LIST = [  # as nas's agent lists them (OS on ext4: every pool is a data pool)
    {"name": "zfs-pool", "used": 9 * TB, "send_bytes": 19 * 10**9, "mountpoint": "/zfs-pool",
     "pool": "zfs-pool", "data_pool": True, "compressed_bytes": 18 * 10**9},
    {"name": "zfs-pool/backups/restate", "used": TB, "send_bytes": TB,
     "mountpoint": "/srv/backups/restate", "pool": "zfs-pool", "data_pool": True},
    {"name": "zfs-pool/gdr", "used": 3 * TB, "send_bytes": 3 * TB, "mountpoint": "/zfs-pool/gdr",
     "pool": "zfs-pool", "data_pool": True, "compressed_bytes": 2 * TB,
     "full_in_progress": {"bytes_sent": 5 * 10**11, "started_at": "2026-12-20T02:00:00"}},
    {"name": "zfs-pool/yam-hist", "used": 5 * 10**11, "send_bytes": 5 * 10**11,
     "mountpoint": "legacy", "pool": "zfs-pool", "data_pool": True},
]  # fmt: skip


def _listed(session, copy, rows=None):
    offsite.note_host_datasets(copy, rows if rows is not None else NAS_LIST)
    session.commit()


def _record(session, copy, *streams):
    run = models.BackupOffsiteRun(id=uuid.uuid4(), copy_id=copy.id, host_id=uuid.uuid4(),
                                  action="upload", status="ok", queued_at=offsite.now())  # fmt: skip
    session.add(run)
    session.flush()
    for stream in streams:
        runs._store_stream(session, run, stream)
    session.commit()


# --- coverage (every edition) -------------------------------------------------------


def test_no_copy_on_a_storage_host_is_a_problem(session):
    s = _setup(session)
    found = views.target_dict(s.target, session)
    assert "offsite_missing" in found["warnings"] and found["problem"] is True
    assert found["offsite_coverage"]["copy"] is False


def test_a_replica_without_zfs_pools_is_enough(session):
    s = _setup(session)
    s.target.replica_target_id = uuid.uuid4()
    session.commit()
    assert coverage.target_warnings(session, s.target, s.nas) == []
    session.add(models.HardwareComponent(
        id=uuid.uuid4(), host_id=s.nas.id, kind="pool", ident="zfs-pool", name="zfs-pool",
        state="ok", first_seen_at=offsite.now(), last_seen_at=offsite.now(),
        state_since=offsite.now(),
    ))  # fmt: skip
    session.commit()
    assert coverage.target_warnings(session, s.target, s.nas) == ["offsite_missing"]
    assert coverage.target_detail(session, s.target, s.nas)["pools"] == ["zfs-pool"]


def test_a_frozen_copy_is_a_problem(session, vault, rolling, monkeypatch):
    s = _setup(session)
    _copy(session, s)
    monkeypatch.setattr(offsite, "engine", lambda: None)
    assert coverage.target_warnings(session, s.target, s.nas) == ["offsite_frozen"]


def test_left_out_and_first_copy_datasets_are_named(session, vault, rolling):
    s = _setup(session)
    copy = _copy(session, s, settings={"exclude": ["zfs-pool/yam-hist"]})
    _listed(session, copy)
    snap = "sysmanage-offsite-20261127T020000Z"
    _record(session, copy, _stream(copy.id, "zfs-pool", snap),
            _stream(copy.id, "zfs-pool/backups/restate", snap))  # fmt: skip
    found = coverage.copy_coverage(session, copy, offsite.host_datasets(session, copy))
    assert found["state"] == "gaps"
    assert found["uncovered"] == [{"name": "zfs-pool/yam-hist", "bytes": 5 * 10**11,
                                   "reason": "excluded"}]  # fmt: skip
    assert found["first_copy"] == [{"name": "zfs-pool/gdr", "bytes": 2 * TB,
                                    "bytes_sent": 5 * 10**11}]  # fmt: skip
    codes = coverage.target_warnings(session, s.target, s.nas)
    assert codes == ["offsite_uncovered", "offsite_first_copy"]
    host_view = coverage.for_storage_host(session, s.nas)
    assert (
        host_view[0]["codes"] == codes
        and coverage.for_storage_host(session, s.host) == []
    )


def test_an_older_engine_does_not_send_the_data_pools(session, vault, old_engine):
    s = _setup(session)
    copy = _copy(session, s)
    _listed(session, copy)
    listed = offsite.host_datasets(session, copy)
    assert listed["data_pools"] is False
    by_name = {d["name"]: d for d in listed["datasets"]}
    assert by_name["zfs-pool/backups/restate"]["in_copy"] is True  # the storage dataset
    assert by_name["zfs-pool/gdr"]["in_copy"] is False
    reasons = {u["name"]: u["reason"] for u in
               coverage.copy_coverage(session, copy, listed)["uncovered"]}  # fmt: skip
    assert reasons == {"zfs-pool": "not_sent", "zfs-pool/gdr": "not_sent",
                       "zfs-pool/yam-hist": "not_sent"}  # fmt: skip


def test_an_older_agents_list_is_classified_by_the_root_pool(session, vault, rolling):
    s = _setup(session)
    copy = _copy(session, s)
    _listed(session, copy, [
        {"name": "zroot/ROOT/default", "used": 1, "send_bytes": 1, "mountpoint": "/"},
        {"name": "zroot/usr/home", "used": 1, "send_bytes": 1, "mountpoint": "/usr/home"},
        {"name": "zroot/srv", "used": 1, "send_bytes": 1, "mountpoint": "/srv/backups/restate"},
        {"name": "tank/data", "used": 1, "send_bytes": 1, "mountpoint": "none"},
    ])  # fmt: skip
    rows = {d["name"]: d for d in offsite.host_datasets(session, copy)["datasets"]}
    assert (
        rows["tank/data"]["data_pool"] is True and rows["tank/data"]["in_copy"] is True
    )
    assert rows["zroot/usr/home"]["data_pool"] is False
    assert (
        rows["zroot/usr/home"]["in_copy"] is False
    )  # the storage host's own backup has it
    found = coverage.copy_coverage(session, copy, offsite.host_datasets(session, copy))
    assert found["uncovered"] == []


def test_what_an_agent_reports_is_kept_checked(session, vault, rolling):
    s = _setup(session)
    copy = _copy(session, s)
    offsite.note_host_datasets(copy, [{"name": "tank/a", "used": 1, "send_bytes": 2,
                                       "mountpoint": "-", "type": "volume", "pool": "tank",
                                       "data_pool": "yes", "compressed_bytes": -5,
                                       "full_in_progress": {"bytes_sent": "x"}}])  # fmt: skip
    kept = json.loads(copy.host_datasets)[0]
    assert kept["type"] == "volume" and "data_pool" not in kept
    assert kept["compressed_bytes"] == 0 and kept["full_in_progress"]["bytes_sent"] == 0


# --- the rolling plan's facts ---------------------------------------------------------


def test_an_upload_is_planned_by_the_rolling_engine(session, vault, rolling, sent):
    s = _setup(session)
    s.nas.timezone = "America/New_York"
    copy = _copy(session, s)
    _listed(session, copy)
    old, new = (
        "sysmanage-offsite-20261127T020000Z",
        "sysmanage-offsite-20261219T020000Z",
    )
    _record(session, copy, _stream(copy.id, "zfs-pool", old, days=2585,
                                   when=datetime(2026, 11, 27, 2)),
            _stream(copy.id, "zfs-pool", new, base=old, kind="incremental", days=180,
                    when=datetime(2026, 12, 19, 2)))  # fmt: skip
    run = models.BackupOffsiteRun(id=uuid.uuid4(), copy_id=copy.id, host_id=s.nas.id,
                                  action="upload", status="ok", bytes_moved=8 * 10**11,
                                  queued_at=offsite.now() - timedelta(days=2),
                                  started_at=offsite.now() - timedelta(days=2),
                                  finished_at=offsite.now() - timedelta(days=2)
                                  + timedelta(seconds=10**5))  # fmt: skip
    session.add(run)
    session.commit()
    runs.queue_upload(session, copy.id, "ops")
    _host, _command, params = sent[-1]
    assert params["planned"] is True and params["data_pools"] is True
    assert params["bases"] == {"zfs-pool": new}
    assert params["retention"]["yearly_days"] == 2645
    assert "zfs-pool/gdr" in params["fulls"] and params["full_window_minutes"] <= 660
    facts = RollingEngine.calls["plan"]
    seen = facts["datasets"]["zfs-pool"]
    assert seen["chain_ok"] is True and seen["full_days"] == 2585
    assert seen["last_full_at"] == datetime(2026, 11, 27, 2)
    assert facts["wanted"]["zfs-pool/gdr"] == {"bytes": 2 * TB, "bytes_sent": 5 * 10**11,
                                               "in_progress": True}  # fmt: skip
    assert facts["rate"] == pytest.approx(8 * 10**6)
    assert facts["settings"]["auto_full_days"] == 30  # 3.5 TB listed here: under 4 TB


def test_the_card_shows_the_automatic_interval(session, vault, rolling):
    s = _setup(session)
    copy = _copy(session, s)
    _listed(session, copy, NAS_LIST + [{"name": "zfs-pool/legacy", "used": 3 * TB,
                                        "send_bytes": 3 * TB, "mountpoint": "/zfs-pool/legacy",
                                        "pool": "zfs-pool", "data_pool": True}])  # fmt: skip
    found = offsite.view(session, copy)
    assert found["schedule"]["interval_days"] == 90
    assert found["schedule"]["auto"]["days"] == 90
    assert found["coverage"]["state"] == "first_copy"


def test_a_rolling_full_wins_in_a_chain_and_is_one_restore_point(
    session, vault, rolling
):
    s = _setup(session)
    copy = _copy(session, s)
    a, b, c = ("sysmanage-offsite-20261201T020000Z", "sysmanage-offsite-20261210T020000Z",
               "sysmanage-offsite-20261211T020000Z")  # fmt: skip
    _record(session, copy,
            _stream(copy.id, "tank/x", a, when=datetime(2026, 12, 1, 2)),
            _stream(copy.id, "tank/x", b, base=a, kind="incremental", days=180,
                    when=datetime(2026, 12, 10, 2)),
            _stream(copy.id, "tank/x", c, base=b, kind="incremental", days=180,
                    when=datetime(2026, 12, 11, 2)),
            # the full of b, paused on the 10th, finished on the 11th
            _stream(copy.id, "tank/x", b, when=datetime(2026, 12, 10, 2, 30)))  # fmt: skip
    links = runs.chain(session, copy.id, "tank/x", c)
    assert [(l["snapshot"], l["kind"]) for l in links] == [
        (b, "full"),
        (c, "incremental"),
    ]
    points = [p["snapshot"] for p in runs.restore_points(session, copy.id)]
    assert sorted(points) == [a, b, c]
    seen = schedule.seen(session, copy, datetime(2026, 12, 12))
    assert seen["tank/x"]["last_snapshot"] == c
    assert seen["tank/x"]["last_full_at"] == datetime(2026, 12, 10, 2, 30)
