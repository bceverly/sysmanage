# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The advisory tick (2026-11-23): the vendor advisory catalog -- now every
distribution's feed -- was filled only when someone pressed Refresh, and a
host's applicable advisories recomputed only from its own page.  The tick
refreshes a catalog that is empty or a day old, then recomputes every
approved host in every host database."""

from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.persistence import models
from backend.persistence.db import Base
from backend.services import advisory_tick as tick

NOW = datetime(2026, 11, 23, 12, 0, 0)


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine, tables=[models.AdvisoryIngestionLog.__table__])
    session = sessionmaker(bind=engine)()
    yield session
    session.close()
    engine.dispose()


def _log(db, status, started, completed=None, source="debian"):
    db.add(models.AdvisoryIngestionLog(source=source, status=status,
                                       started_at=started, completed_at=completed))  # fmt: skip
    db.commit()


def test_a_catalog_never_refreshed_is_due(db):
    assert tick.refresh_due(db, NOW) == "empty"


def test_a_recent_failure_waits_an_hour(db):
    _log(db, "failed", NOW - timedelta(minutes=10), NOW - timedelta(minutes=9))
    assert tick.refresh_due(db, NOW) is None
    assert tick.refresh_due(db, NOW + timedelta(hours=1)) == "empty"


def test_a_fresh_success_is_not_due_and_a_day_old_one_is(db):
    _log(db, "success", NOW - timedelta(hours=2), NOW - timedelta(hours=2))
    assert tick.refresh_due(db, NOW) is None
    assert tick.refresh_due(db, NOW + timedelta(days=1)) == "stale"


def test_the_tick_refreshes_then_recomputes_every_approved_host():
    engine = MagicMock()
    service = engine._advisory_service  # pylint: disable=protected-access
    service.refresh_advisories.return_value = {"processed": {"debian": 3}}
    tenant_db = MagicMock()
    tenant_db.query.return_value.filter.return_value.all.return_value = [
        ("h1",),
        ("h2",),
    ]
    with patch.object(tick, "_engine", return_value=engine), \
            patch.object(tick, "shared_sessionmaker", return_value=MagicMock), \
            patch.object(tick, "refresh_due", return_value="stale"), \
            patch.object(tick, "sources_due", return_value=["debian"]), \
            patch.object(tick, "iter_host_databases", return_value=[("tenant", "t1", tenant_db)]):  # fmt: skip
        assert tick.run_one_tick() == "stale"
    assert service.refresh_advisories.call_args.kwargs["sources"] == ["debian"]
    assert [
        c.args[0] for c in service.compute_applicable_advisories.call_args_list
    ] == ["h1", "h2"]


def test_one_hosts_failure_does_not_stop_the_rest():
    engine = MagicMock()
    service = engine._advisory_service  # pylint: disable=protected-access
    service.compute_applicable_advisories.side_effect = [RuntimeError("boom"), {}]
    tenant_db = MagicMock()
    tenant_db.query.return_value.filter.return_value.all.return_value = [
        ("h1",),
        ("h2",),
    ]
    with patch.object(
        tick, "iter_host_databases", return_value=[("t", "t1", tenant_db)]
    ):
        assert (
            tick._recompute_all(engine, MagicMock()) == 1
        )  # pylint: disable=protected-access
    assert tenant_db.rollback.called


def test_nothing_runs_or_starts_unlicensed():
    with patch.object(tick, "_engine", return_value=None):
        assert tick.run_one_tick() is None
        assert tick.start_if_licensed() is None


# Per feed (2026-12-20): a feed that keeps failing was retried only when the
# NEWEST success of any feed turned a day old, so it could stay stale for
# days while the others succeeded.


def test_a_feed_that_failed_is_retried_after_an_hour_alone(db):
    _log(db, "success", NOW - timedelta(hours=2), NOW - timedelta(hours=2), "ubuntu")
    _log(db, "success", NOW - timedelta(days=2), NOW - timedelta(days=2), "redhat")
    _log(
        db, "failed", NOW - timedelta(minutes=10), NOW - timedelta(minutes=9), "redhat"
    )
    sources = ["ubuntu", "redhat"]
    assert tick.sources_due(db, NOW, sources) == []
    assert tick.sources_due(db, NOW + timedelta(hours=1), sources) == ["redhat"]


def test_feeds_nearly_due_go_with_the_due_one(db):
    _log(db, "success", NOW - timedelta(hours=25), NOW - timedelta(hours=25), "ubuntu")
    _log(db, "success", NOW - timedelta(hours=23), NOW - timedelta(hours=23), "debian")
    _log(db, "success", NOW - timedelta(hours=2), NOW - timedelta(hours=2), "fedora")
    sources = ["ubuntu", "debian", "fedora"]
    assert tick.sources_due(db, NOW, sources) == ["ubuntu", "debian"]
    # Nothing a day old: nothing runs, however close the others are.
    assert tick.sources_due(db, NOW, ["debian", "fedora"]) == []


def test_a_feed_never_refreshed_is_due(db):
    _log(db, "success", NOW - timedelta(hours=2), NOW - timedelta(hours=2), "ubuntu")
    assert tick.sources_due(db, NOW, ["ubuntu", "amazon"]) == ["amazon"]


def _run_with(engine, reason, sources):
    with patch.object(tick, "_engine", return_value=engine), \
            patch.object(tick, "shared_sessionmaker", return_value=MagicMock), \
            patch.object(tick, "refresh_due", return_value=reason), \
            patch.object(tick, "sources_due", return_value=sources), \
            patch.object(tick, "_recompute_all", return_value=2) as recompute:  # fmt: skip
        return tick.run_one_tick(), recompute


def test_an_empty_catalog_refreshes_every_feed():
    engine = MagicMock()
    service = engine._advisory_service  # pylint: disable=protected-access
    service.refresh_advisories.return_value = {"processed": {"debian": 3}}
    result, recompute = _run_with(engine, "empty", [])
    assert result == "empty"
    assert service.refresh_advisories.call_args.kwargs["sources"] is None
    assert recompute.called


def test_nothing_due_runs_nothing():
    engine = MagicMock()
    result, _recompute = _run_with(engine, None, [])
    assert result is None
    assert (
        not engine._advisory_service.refresh_advisories.called
    )  # pylint: disable=protected-access


def test_a_refresh_that_brought_nothing_recomputes_nothing():
    engine = MagicMock()
    service = engine._advisory_service  # pylint: disable=protected-access
    service.refresh_advisories.return_value = {"processed": {"redhat": 0}}
    result, recompute = _run_with(engine, None, ["redhat"])
    assert result == "stale"
    assert not recompute.called


def test_the_engine_names_its_feeds_else_the_registry():
    engine = MagicMock(ADVISORY_SOURCES=("ubuntu", "arch"))
    assert tick._feed_sources(engine) == [
        "ubuntu",
        "arch",
    ]  # pylint: disable=protected-access
    older = MagicMock(ADVISORY_SOURCES=None)
    assert "ubuntu" in tick._feed_sources(older)  # pylint: disable=protected-access
