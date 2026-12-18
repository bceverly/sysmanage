# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Tests for backend.services.proplus_dispatch -- the schedule-dispatch glue
between the Pro+ Cython engines and the OSS message queue.
"""

# pylint: disable=missing-class-docstring,missing-function-docstring,redefined-outer-name

import json
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from backend.services import proplus_automation_dispatch, proplus_dispatch


@pytest.fixture(autouse=True)
def no_approval_hosts():
    """No host requires approval unless a test says so (no database here)."""
    with patch.object(
        proplus_automation_dispatch, "_approval_hosts", return_value=[]
    ) as hosts:
        yield hosts


def _send_all(execution_id, approval_hosts=None):
    """An engine's plan_dispatch that holds nothing."""
    del execution_id, approval_hosts
    return {"send": ["h1", "h2", "h3"], "held": [], "approval_id": None}


@pytest.fixture
def stub_module_loader():
    """Patch module_loader.get_module to return a stub automation_engine."""
    with patch.object(proplus_dispatch, "module_loader") as ml:
        yield ml


class TestQueueAutomationExecution:
    def test_skips_when_engine_not_loaded(self, stub_module_loader):
        stub_module_loader.get_module.return_value = None
        execution = SimpleNamespace(id="e1", script_id="s1", host_results=[])
        schedule = SimpleNamespace(name="x")
        # Should not raise; just logs
        proplus_dispatch.queue_automation_execution(execution, schedule)

    def test_skips_when_script_unknown(self, stub_module_loader):
        engine = MagicMock()
        engine.get_script.return_value = None
        stub_module_loader.get_module.return_value = engine
        execution = SimpleNamespace(id="e1", script_id="missing", host_results=[])
        schedule = SimpleNamespace(name="x")
        proplus_dispatch.queue_automation_execution(execution, schedule)
        engine.build_script_command_plan.assert_not_called()

    def test_queues_one_message_per_host(self, stub_module_loader):
        engine = MagicMock()
        engine.get_script.return_value = SimpleNamespace(
            shell="bash",
            timeout_seconds=300,
        )
        engine.build_script_command_plan.return_value = {"files": [], "commands": []}
        engine.plan_dispatch.side_effect = _send_all
        stub_module_loader.get_module.return_value = engine

        execution = SimpleNamespace(
            id="e1",
            script_id="s1",
            rendered_content="echo hi",
            host_results=[
                SimpleNamespace(host_id="h1"),
                SimpleNamespace(host_id="h2"),
                SimpleNamespace(host_id="h3"),
            ],
        )
        schedule = SimpleNamespace(name="nightly")

        with patch.object(proplus_dispatch, "_enqueue_apply_plan") as enq:
            proplus_dispatch.queue_automation_execution(execution, schedule)

        assert enq.call_count == 3
        # Each call uses host_id as first arg
        host_ids = {c.args[0] for c in enq.call_args_list}
        assert host_ids == {"h1", "h2", "h3"}

    def test_individual_queue_failure_is_isolated(self, stub_module_loader):
        engine = MagicMock()
        engine.get_script.return_value = SimpleNamespace(
            shell="bash", timeout_seconds=60
        )
        engine.build_script_command_plan.return_value = {"files": [], "commands": []}
        engine.plan_dispatch.side_effect = _send_all
        stub_module_loader.get_module.return_value = engine

        execution = SimpleNamespace(
            id="e1",
            script_id="s1",
            rendered_content="echo",
            host_results=[
                SimpleNamespace(host_id="h1"),
                SimpleNamespace(host_id="h2"),  # this one will fail
                SimpleNamespace(host_id="h3"),
            ],
        )
        schedule = SimpleNamespace(name="x")

        def enq_with_failure(host_id, *_args, **_kw):
            if host_id == "h2":
                raise RuntimeError("queue is full")

        with patch.object(
            proplus_dispatch, "_enqueue_apply_plan", side_effect=enq_with_failure
        ) as enq:
            proplus_dispatch.queue_automation_execution(execution, schedule)
        # Tried all 3 despite middle failure
        assert enq.call_count == 3

    def test_held_hosts_are_not_sent_and_the_approval_goes_with_the_plan(
        self, stub_module_loader, no_approval_hosts
    ):
        """A host whose agent runs only approved scripts waits for approval;
        once approved, the plan carries the approval's id."""
        engine = MagicMock()
        engine.get_script.return_value = SimpleNamespace(
            shell="bash", timeout_seconds=60
        )
        engine.plan_dispatch.return_value = {
            "send": ["h1"],
            "held": ["h2"],
            "approval_id": "a1",
        }
        stub_module_loader.get_module.return_value = engine
        no_approval_hosts.return_value = ["h2"]
        execution = SimpleNamespace(
            id="e1",
            script_id="s1",
            rendered_content="echo",
            host_results=[SimpleNamespace(host_id="h1"), SimpleNamespace(host_id="h2")],
        )
        with patch.object(proplus_dispatch, "_enqueue_apply_plan") as enq:
            proplus_dispatch.queue_automation_execution(execution, None)
        assert [c.args[0] for c in enq.call_args_list] == ["h1"]
        engine.plan_dispatch.assert_called_once_with("e1", approval_hosts=["h2"])
        assert engine.build_script_command_plan.call_args.args[3] == "a1"

    def test_a_run_approved_on_a_worker_without_the_script_still_goes_out(
        self, stub_module_loader
    ):
        """The execution carries its own shell and timeout (28.5): approved
        on a worker that does not hold the script in memory, it is sent."""
        engine = MagicMock()
        engine.get_script.return_value = None
        engine.build_script_command_plan.return_value = {"files": []}
        engine.plan_dispatch.return_value = {
            "send": ["h1"],
            "held": [],
            "approval_id": "a1",
        }
        stub_module_loader.get_module.return_value = engine
        execution = SimpleNamespace(
            id="e1",
            script_id="elsewhere",
            rendered_content="echo",
            shell="zsh",
            timeout_seconds=42,
            host_results=[SimpleNamespace(host_id="h1")],
        )
        with patch.object(proplus_dispatch, "_enqueue_apply_plan") as enq:
            proplus_dispatch.queue_automation_execution(execution, None)
        assert engine.build_script_command_plan.call_args.args[1:] == ("zsh", 42, "a1")
        assert enq.call_args.args[0] == "h1" and enq.call_args.args[2] == 42

    def test_an_engine_without_plan_dispatch_sends_every_host(self, stub_module_loader):
        engine = SimpleNamespace(
            get_script=lambda _sid: SimpleNamespace(shell="bash", timeout_seconds=60),
            build_script_command_plan=MagicMock(return_value={"files": []}),
        )
        stub_module_loader.get_module.return_value = engine
        execution = SimpleNamespace(
            id="e1",
            script_id="s1",
            rendered_content="echo",
            host_results=[SimpleNamespace(host_id="h1"), SimpleNamespace(host_id="h2")],
        )
        with patch.object(proplus_dispatch, "_enqueue_apply_plan") as enq:
            proplus_dispatch.queue_automation_execution(
                execution, SimpleNamespace(name="n")
            )
        assert enq.call_count == 2
        assert engine.build_script_command_plan.call_args.args[3] is None


class TestQueueFleetBulkOp:
    def test_skips_unsupported_op_type(self):
        op = SimpleNamespace(operation_type="apply_deployment_plan", id="o1")
        schedule = SimpleNamespace(name="x")
        with patch.object(proplus_dispatch, "_enqueue_apply_plan") as enq:
            proplus_dispatch.queue_fleet_bulk_op(op, schedule)
        enq.assert_not_called()

    def test_reboot_queues_per_host(self):
        op = SimpleNamespace(
            operation_type="reboot",
            id="o1",
            target_host_ids=["h1", "h2"],
            parameters={},
        )
        schedule = SimpleNamespace(name="nightly-reboot")
        with patch.object(proplus_dispatch, "_enqueue_apply_plan") as enq:
            proplus_dispatch.queue_fleet_bulk_op(op, schedule)
        assert enq.call_count == 2
        host_ids = {c.args[0] for c in enq.call_args_list}
        assert host_ids == {"h1", "h2"}

    def test_run_script_queues_per_host(self):
        op = SimpleNamespace(
            operation_type="run_script",
            id="o2",
            target_host_ids=["h1"],
            parameters={"content": "echo", "shell": "bash"},
        )
        schedule = SimpleNamespace(name="x")
        with patch.object(proplus_dispatch, "_enqueue_apply_plan") as enq:
            proplus_dispatch.queue_fleet_bulk_op(op, schedule)
        assert enq.call_count == 1


class TestRouteProplusCommandResult:
    def setup_method(self):
        # Clean correlation map between tests
        with proplus_dispatch._CORRELATIONS_LOCK:
            proplus_dispatch._CORRELATIONS.clear()

    def test_returns_false_when_no_correlation(self):
        # Unknown command_id → no Pro+ correlation, caller continues.
        out = proplus_dispatch.route_proplus_command_result(
            "unknown-msg-id", {"success": True}
        )
        assert out is False

    def test_consumes_correlation_on_first_match(self):
        proplus_dispatch._register_correlation("m1", "automation_engine", "exec1", "h1")
        with patch.object(
            proplus_dispatch.module_loader, "get_module", return_value=None
        ):
            # Engine not loaded -- still routes (returns True), correlation consumed
            assert (
                proplus_dispatch.route_proplus_command_result(
                    "m1", {"success": True}, host_id="h1"
                )
                is True
            )
        assert proplus_dispatch.correlation_count() == 0

    def test_routes_automation_success_to_engine(self):
        proplus_dispatch._register_correlation("m2", "automation_engine", "exec2", "h2")
        engine = MagicMock()
        with patch.object(
            proplus_dispatch.module_loader, "get_module", return_value=engine
        ):
            proplus_dispatch.route_proplus_command_result(
                "m2",
                {
                    "success": True,
                    "command_id": "m2",
                    "result": {
                        "success": True,
                        "results": {
                            "commands": [
                                {
                                    "success": True,
                                    "returncode": 0,
                                    "stdout": "ok",
                                    "stderr": "",
                                },
                            ]
                        },
                        "errors": [],
                    },
                },
                host_id="h2",
            )
        engine.update_execution_host_result.assert_called_once()
        kwargs = engine.update_execution_host_result.call_args
        assert kwargs.args[0] == "exec2"
        assert kwargs.args[1] == "h2"
        assert kwargs.args[2] == "succeeded"

    def test_routes_automation_failure_with_error(self):
        proplus_dispatch._register_correlation("m3", "automation_engine", "exec3", "h3")
        engine = MagicMock()
        with patch.object(
            proplus_dispatch.module_loader, "get_module", return_value=engine
        ):
            proplus_dispatch.route_proplus_command_result(
                "m3",
                {
                    "success": False,
                    "command_id": "m3",
                    "error": "subprocess crashed",
                    "result": {
                        "success": False,
                        "results": {"commands": []},
                        "errors": [],
                    },
                },
                host_id="h3",
            )
        engine.update_execution_host_result.assert_called_once()
        # Status should be 'failed'
        assert engine.update_execution_host_result.call_args.args[2] == "failed"

    def test_routes_fleet_success(self):
        proplus_dispatch._register_correlation("m4", "fleet_engine", "op4", "h4")
        engine = MagicMock()
        with patch.object(
            proplus_dispatch.module_loader, "get_module", return_value=engine
        ):
            proplus_dispatch.route_proplus_command_result(
                "m4",
                {
                    "success": True,
                    "command_id": "m4",
                    "result": {
                        "success": True,
                        "results": {"commands": [{"returncode": 0}]},
                    },
                },
                host_id="h4",
            )
        engine.update_bulk_host_result.assert_called_once()
        assert engine.update_bulk_host_result.call_args.args[0] == "op4"
        assert engine.update_bulk_host_result.call_args.args[1] == "h4"
        assert engine.update_bulk_host_result.call_args.args[2] == "succeeded"


class TestBuildHostProvider:
    """The fleet scheduler's host list.

    These tests patch ``iter_host_databases``.  They previously stubbed only
    ``db_maker``, which stopped describing the code when the provider was
    changed to read EVERY tenant database -- and worse, the unpatched
    ``iter_host_databases`` then opened real sessions, so the suite read the
    developer's live database and its result depended on which hosts happened
    to exist locally.
    """

    @staticmethod
    def _session(hosts=None, raises=None):
        session = MagicMock()
        if raises is not None:
            session.query.side_effect = raises
        else:
            session.query.return_value.all.return_value = list(hosts or [])
        return session

    def test_aggregates_hosts_across_every_tenant_database(self):
        # A tenant's hosts live in that tenant's database, so a provider that
        # read only the bootstrap one returned an empty fleet per tenant and a
        # scheduled op "fired" against nothing while reporting success.
        a, b = self._session(["h1"]), self._session(["h2", "h3"])
        rows = [("tenant-a", "ta", a), ("tenant-b", "tb", b)]
        with patch(
            "backend.persistence.partitions.iter_host_databases",
            return_value=iter(rows),
        ):
            result = proplus_dispatch.build_host_provider(MagicMock())()
        assert result == ["h1", "h2", "h3"]

    def test_one_unreachable_tenant_does_not_empty_the_fleet(self):
        # The whole point of the per-database error isolation: a tenant whose
        # database is down must cost only its own hosts.
        bad = self._session(raises=RuntimeError("tenant db down"))
        good = self._session(["h9"])
        rows = [("tenant-bad", "tb", bad), ("tenant-good", "tg", good)]
        with patch(
            "backend.persistence.partitions.iter_host_databases",
            return_value=iter(rows),
        ):
            result = proplus_dispatch.build_host_provider(MagicMock())()
        assert result == ["h9"]

    def test_sessions_are_closed_even_when_the_query_raises(self):
        bad = self._session(raises=RuntimeError("boom"))
        good = self._session(["h1"])
        rows = [("a", "ta", bad), ("b", "tb", good)]
        with patch(
            "backend.persistence.partitions.iter_host_databases",
            return_value=iter(rows),
        ):
            proplus_dispatch.build_host_provider(MagicMock())()
        bad.close.assert_called_once()
        good.close.assert_called_once()

    def test_falls_back_to_db_maker_when_partitions_unavailable(self):
        # Losing the partition helper must degrade to the single application
        # database rather than losing the fleet entirely.
        session = self._session(["only-host"])

        def fake_db_maker():
            yield session

        with patch.dict(sys.modules, {"backend.persistence.partitions": None}):
            result = proplus_dispatch.build_host_provider(fake_db_maker)()
        assert result == ["only-host"]

    def test_fallback_returns_empty_when_db_maker_yields_nothing(self):
        def empty_maker():
            return  # deliberately not a generator that yields
            yield  # pragma: no cover

        with patch.dict(sys.modules, {"backend.persistence.partitions": None}):
            result = proplus_dispatch.build_host_provider(empty_maker)()
        assert result == []


class TestFleetScriptHostFacts:
    """28.16 G13: a scheduled fleet script is planned with each host's facts."""

    def test_run_script_uses_each_hosts_interpreter_path(self):
        from backend.services import proplus_fleet_dispatch  # noqa: PLC0415

        op = SimpleNamespace(
            operation_type="run_script",
            id="o3",
            target_host_ids=["fb", "nb"],
            parameters={"content": "echo hi", "shell": "bash"},
        )
        infos = {
            "fb": {"platform": "FreeBSD", "platform_release": "14.2-RELEASE"},
            "nb": {"platform": "NetBSD", "platform_release": "10.1"},
        }
        with patch.object(
            proplus_fleet_dispatch, "_fleet_host_infos", return_value=infos
        ), patch.object(proplus_dispatch, "_enqueue_apply_plan") as enq:
            proplus_dispatch.queue_fleet_bulk_op(op, SimpleNamespace(name="x"))
        plans = {c.args[0]: json.dumps(c.args[1]) for c in enq.call_args_list}
        assert "/usr/local/bin/bash" in plans["fb"]
        assert "/usr/pkg/bin/bash" in plans["nb"]

    def test_host_facts_are_read_only_for_scripts(self):
        from backend.services import proplus_fleet_dispatch  # noqa: PLC0415

        assert proplus_fleet_dispatch._fleet_host_infos("reboot", ["h1"]) == {}

    def test_an_unreadable_host_is_skipped_not_fatal(self):
        from backend.services import proplus_fleet_dispatch  # noqa: PLC0415

        with patch(
            "backend.persistence.partitions.tenant_engine_for_host",
            side_effect=RuntimeError("down"),
        ):
            out = proplus_fleet_dispatch._fleet_host_infos("run_script", ["h1"])
        assert out == {}
