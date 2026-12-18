# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Dispatch correlations reach whichever worker handles the result.

The leader dispatches a plan; any worker may process the agent's result.
The correlation used to be that one process's memory, so a result handled
by another worker was dropped and the air-gap run waited forever
(2026-11-25)."""

from datetime import timedelta
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.persistence import models
from backend.services import dispatch_correlations, proplus_dispatch


@pytest.fixture
def bind():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    models.DispatchCorrelation.__table__.create(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def worker_memory():
    """This process's map, emptied: the 'other worker'."""
    with patch.dict(proplus_dispatch._CORRELATIONS, clear=True):
        yield proplus_dispatch._CORRELATIONS


def test_a_result_handled_by_another_worker_is_routed(bind, worker_memory):
    with patch.object(proplus_dispatch, "_outbound_engine", return_value=bind):
        proplus_dispatch.register_airgap_run_correlation(
            "m-1", "mirroring", "run-1", "h-1"
        )
    worker_memory.clear()  # the result lands on a worker that never saw it
    db = Session(bind=bind)
    try:
        with patch.object(proplus_dispatch, "_apply_simple_result") as applied:
            assert proplus_dispatch.route_proplus_command_result(
                "m-1", {"success": True, "result": {}}, db, "h-1"
            )
        assert applied.call_args.args[1:4] == ("airgap_run", "mirroring:run-1", "h-1")
        # Claimed: routed once, never twice.
        assert not proplus_dispatch.route_proplus_command_result(
            "m-1", {"success": True}, db, "h-1"
        )
    finally:
        db.close()


def test_the_dispatching_worker_clears_the_stored_copy(bind, worker_memory):
    with patch.object(proplus_dispatch, "_outbound_engine", return_value=bind):
        proplus_dispatch.register_airgap_run_correlation(
            "m-2", "building_iso", "run-2", "h-1"
        )
        assert proplus_dispatch._pop_correlation("m-2") == (
            "airgap_run",
            "building_iso:run-2",
            "h-1",
        )
    assert dispatch_correlations.take(bind, "m-2") is None


def test_an_unknown_result_is_not_routed(bind, worker_memory):
    db = Session(bind=bind)
    try:
        assert not proplus_dispatch.route_proplus_command_result(
            "nope", {"success": True}, db
        )
    finally:
        db.close()


def test_stale_correlations_are_pruned(bind):
    dispatch_correlations.save(bind, "old", "airgap_run", "x", "h")
    with Session(bind=bind) as session:
        row = session.get(models.DispatchCorrelation, "old")
        row.created_at = (
            row.created_at - dispatch_correlations.KEEP - timedelta(hours=1)
        )
        session.commit()
    dispatch_correlations.save(bind, "new", "airgap_run", "y", "h")
    assert dispatch_correlations.take(bind, "old") is None
    assert dispatch_correlations.take(bind, "new") == ("airgap_run", "y", "h")


def test_a_database_failure_never_breaks_dispatch(worker_memory):
    broken = create_engine("sqlite://")  # no table
    try:
        with patch.object(proplus_dispatch, "_outbound_engine", return_value=broken):
            proplus_dispatch.register_airgap_run_correlation(
                "m-3", "mirroring", "r", "h"
            )
            assert proplus_dispatch._pop_correlation("m-3")[0] == "airgap_run"
        assert dispatch_correlations.take(broken, "m-3") is None
    finally:
        broken.dispose()


def test_a_full_pool_does_not_lose_the_result(tmp_path, worker_memory):
    """The handler already holds its pool's only connection: the claim runs
    on that connection, never waiting for a second one (a tenant pool of 2
    per worker was full after a restart and a clone's result was dropped,
    lab, 2026-12-04)."""
    full = create_engine(
        f"sqlite:///{tmp_path / 'q.db'}", pool_size=1, max_overflow=0, pool_timeout=1
    )
    try:
        models.DispatchCorrelation.__table__.create(full)
        with patch.object(proplus_dispatch, "_outbound_engine", return_value=full):
            proplus_dispatch.register_airgap_run_correlation(
                "m-9", "mirroring", "run-9", "h-9"
            )
        worker_memory.clear()
        db = Session(bind=full)
        try:
            db.connection()  # the handler's connection: the pool is now empty
            with patch.object(proplus_dispatch, "_apply_simple_result") as applied:
                assert proplus_dispatch.route_proplus_command_result(
                    "m-9", {"success": True, "result": {}}, db, "h-9"
                )
            assert applied.call_args.args[1:4] == (
                "airgap_run",
                "mirroring:run-9",
                "h-9",
            )
            db.commit()
        finally:
            db.close()
        with Session(bind=full) as check:
            assert check.get(models.DispatchCorrelation, "m-9") is None
    finally:
        full.dispose()


def test_a_plan_is_queued_on_the_callers_full_pool(tmp_path, worker_memory):
    """A backup result's handler makes a clone's plan while it holds its
    pool's only connection: the plan and its correlation go in on that
    connection (the plan of drill abeff95d was lost to a timed-out second
    checkout, lab 2026-12-04)."""
    full = create_engine(
        f"sqlite:///{tmp_path / 'q.db'}", pool_size=1, max_overflow=0, pool_timeout=1
    )
    try:
        models.DispatchCorrelation.__table__.create(full)
        db = Session(bind=full)
        try:
            db.connection()  # the handler's connection: the pool is now empty
            with patch.object(
                proplus_dispatch, "_outbound_engine", return_value=full
            ), patch.object(
                proplus_dispatch._queue_ops, "enqueue_message", return_value="m-5"
            ) as queued:
                message_id = proplus_dispatch.enqueue_apply_plan(
                    "h-5", {"action": "create"}, timeout=60, db=db
                )
                proplus_dispatch.register_child_host_correlation(
                    message_id, "c-5", "create", "h-5", db
                )
            assert message_id == "m-5"
            assert queued.call_args.kwargs["db"] is db
            db.commit()
        finally:
            db.close()
        with Session(bind=full) as check:
            row = check.get(models.DispatchCorrelation, "m-5")
            assert (row.engine, row.primary_id) == ("child_host_op", "create:c-5")
    finally:
        full.dispose()


def test_a_session_on_another_database_is_not_used(bind, worker_memory):
    other = create_engine("sqlite://")
    try:
        with Session(bind=other) as foreign:
            assert proplus_dispatch._same_database(foreign, bind) is None
        with Session(bind=bind) as same:
            assert proplus_dispatch._same_database(same, bind) is same
        assert proplus_dispatch._same_database(None, bind) is None
    finally:
        other.dispose()


# The hypervisor the plan went to: the child's parent (28.5 checks they match).
_PARENT_7 = "00000000-0000-0000-0000-000000000001"


def test_a_failed_install_is_recorded_on_the_callers_full_pool(tmp_path, worker_memory):
    """The router holds its pool's only connection when a clone's plan fails:
    the child host is marked failed on that connection, not lost to a second
    checkout (a drill's failed install went unrecorded and the drill waited
    six hours for a host that was never coming, lab 2026-12-05)."""
    # pylint: disable-next=import-outside-toplevel
    from backend.persistence import partitions

    full = create_engine(
        f"sqlite:///{tmp_path / 'q.db'}", pool_size=1, max_overflow=0, pool_timeout=1
    )
    try:
        models.DispatchCorrelation.__table__.create(full)
        models.HostChild.__table__.create(full)
        with Session(bind=full) as setup:
            child = models.HostChild(
                parent_host_id=_PARENT_7,
                child_name="drill-x",
                child_type="kvm",
                status="creating",
            )
            setup.add(child)
            setup.commit()
            child_id = str(child.id)
        with patch.object(proplus_dispatch, "_outbound_engine", return_value=full):
            proplus_dispatch.register_child_host_correlation(
                "m-7", child_id, "create", _PARENT_7
            )
        worker_memory.clear()
        db = Session(bind=full)
        try:
            db.connection()  # the router's connection: the pool is now empty
            with patch.object(partitions, "tenant_engine_for_host", return_value=full):
                assert proplus_dispatch.route_proplus_command_result(
                    "m-7",
                    {
                        "success": False,
                        "error": "the installer did not finish",
                        "result": {},
                    },
                    db,
                    _PARENT_7,
                )
            db.commit()
        finally:
            db.close()
        with Session(bind=full) as check:
            row = check.get(models.HostChild, child.id)
            assert row.status == "error"
            assert "installer did not finish" in row.error_message
            assert check.get(models.DispatchCorrelation, "m-7") is None
    finally:
        full.dispose()


def test_a_session_on_another_database_is_not_lent(bind):
    # pylint: disable-next=import-outside-toplevel
    from backend.persistence import partitions

    other = create_engine("sqlite://")
    try:
        with Session(bind=bind) as router, partitions.lend_session(router):
            assert partitions._lent_maker(other) is None
            assert partitions._lent_maker(None) is None
            assert partitions._lent_maker(bind) is not None
        assert partitions._lent_maker(bind) is None
    finally:
        other.dispose()


def test_a_plan_queued_inside_a_handler_uses_its_lent_connection(
    tmp_path, worker_memory
):
    """A drill's verdict queues its teardown with no session of its own while
    the inbound handler holds the pool's only connection: the plan goes in
    on the lent session (a second checkout timed out and rolled the passing
    verdict back, lab 2026-12-05)."""
    # pylint: disable-next=import-outside-toplevel
    from backend.persistence import partitions

    full = create_engine(
        f"sqlite:///{tmp_path / 'q.db'}", pool_size=1, max_overflow=0, pool_timeout=1
    )
    try:
        models.DispatchCorrelation.__table__.create(full)
        db = Session(bind=full)
        try:
            db.connection()  # the handler's connection: the pool is now empty
            with partitions.lend_session(db), patch.object(
                proplus_dispatch, "_outbound_engine", return_value=full
            ), patch.object(
                proplus_dispatch._queue_ops, "enqueue_message", return_value="m-8"
            ) as queued:
                message_id = proplus_dispatch.enqueue_apply_plan(
                    "h-8", {"action": "clone_teardown"}, timeout=60
                )
                proplus_dispatch.register_child_host_correlation(
                    message_id, "c-8", "delete", "h-8"
                )
            assert queued.call_args.kwargs["db"] is db
            db.commit()
        finally:
            db.close()
        with Session(bind=full) as check:
            assert check.get(models.DispatchCorrelation, "m-8") is not None
    finally:
        full.dispose()
