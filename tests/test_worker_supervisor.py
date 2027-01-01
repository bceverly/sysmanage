# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Replacing a server worker with no downtime (startup.worker_supervisor).

The replacement starts first and serves before the old worker is stopped,
so even a single-worker server never drops a request.  Checked in uvicorn
0.40.0: its own SIGHUP restart stops each worker BEFORE starting the next
(a gap), and SIGTTOU removes the newest worker, not a chosen one -- hence a
supervisor of our own.  It is a small parent that imports none of the
application (2026-12-19: the first version held ~270 MB)."""

import json
import os
import socket
import subprocess
import sys
import threading
from multiprocessing import Pipe
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.startup import worker_plan, worker_supervisor
from backend.startup.worker_supervisor import Supervisor

_next_pid = [50000]


class _FakeWorker:
    """``worker_supervisor.Worker``: what the supervisor touches."""

    created = []

    def __init__(self, _context=None, _sock=None):
        _next_pid[0] += 1
        self._pid = _next_pid[0]
        self.alive = False
        self.healthy = True
        self.events = []
        self.process = SimpleNamespace(
            is_alive=lambda: self.alive, exitcode=None, pid=self._pid
        )
        _FakeWorker.created.append(self)

    @property
    def pid(self):
        return self._pid

    def start(self):
        self.alive = True
        self.events.append("start")

    def is_alive(self, timeout=5):  # pylint: disable=unused-argument
        return self.alive and self.healthy

    def terminate(self):
        self.events.append("terminate")
        self.alive = False
        self.process.exitcode = 0

    def kill(self):
        self.events.append("kill")
        self.alive = False
        self.process.exitcode = -9

    def join(self, timeout=None):  # pylint: disable=unused-argument
        return None


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    monkeypatch.setattr(worker_supervisor, "LISTEN_GRACE_SECONDS", 0)
    monkeypatch.setattr(worker_supervisor, "Worker", _FakeWorker)
    _FakeWorker.created = []


def _supervisor(tmp_path, workers=1):
    sup = Supervisor(None, workers, str(tmp_path), 1, context=object())
    for _ in range(workers):
        sup.processes.append(sup._new_worker())  # pylint: disable=protected-access
    return sup


def _touch(tmp_path, name):
    (tmp_path / name).write_text("x", encoding="utf-8")


class TestTheParentIsSmall:
    def test_imports_nothing_of_the_application(self):
        code = (
            "import sys; from backend.startup import worker_supervisor; "
            "print(sorted(m for m in sys.modules if m.split('.')[0] in "
            "('backend', 'uvicorn', 'fastapi', 'sqlalchemy', 'yaml', 'starlette')))"
        )
        done = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            check=True,
            cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        )
        assert done.stdout.strip() == str(
            ["backend", "backend.startup", "backend.startup.worker_supervisor"]
        )


class TestReplace:
    def test_single_worker_new_one_serves_before_the_old_stops(self, tmp_path):
        sup = _supervisor(tmp_path)
        old = sup.processes[0]
        order = []

        def ready(pid):
            # the replacement is asked whether it serves while the old one runs
            if pid != old.pid and old.alive:
                order.append("new ready while old alive")
                return True
            return False

        with patch.object(sup, "_is_ready", side_effect=ready):
            sup._replace_worker(old.pid)  # pylint: disable=protected-access
        new = sup.processes[0]
        assert new is not old and new.alive
        assert order == ["new ready while old alive"]
        assert old.events == ["start", "terminate"]
        assert sup._extra == []  # pylint: disable=protected-access

    def test_replacement_never_ready_keeps_the_old_worker(self, tmp_path, monkeypatch):
        monkeypatch.setattr(worker_supervisor, "READY_TIMEOUT_SECONDS", 0.01)
        sup = _supervisor(tmp_path)
        old = sup.processes[0]
        sup._replace_worker(old.pid)  # pylint: disable=protected-access
        assert sup.processes == [old] and old.alive
        discarded = _FakeWorker.created[-1]
        assert discarded.events == ["start", "terminate"]
        assert sup._extra == []  # pylint: disable=protected-access

    def test_replacement_that_dies_keeps_the_old_worker(self, tmp_path):
        sup = _supervisor(tmp_path)
        old = sup.processes[0]

        def start(self):
            self.events.append("start")  # never alive: crashed on startup

        with patch.object(_FakeWorker, "start", start):
            sup._replace_worker(old.pid)  # pylint: disable=protected-access
        assert sup.processes == [old]

    def test_only_the_requested_worker_of_several_is_replaced(self, tmp_path):
        sup = _supervisor(tmp_path, workers=3)
        first, middle, last = sup.processes[0], sup.processes[1], sup.processes[2]
        with patch.object(sup, "_is_ready", return_value=True):
            sup._replace_worker(middle.pid)  # pylint: disable=protected-access
        assert sup.processes[0] is first and sup.processes[2] is last
        assert sup.processes[1] not in (first, middle, last)
        assert not middle.alive

    def test_a_worker_that_will_not_stop_is_killed(self, tmp_path, monkeypatch):
        monkeypatch.setattr(worker_supervisor, "RETIRE_TIMEOUT_SECONDS", 0)
        sup = _supervisor(tmp_path)
        old = sup.processes[0]
        with patch.object(_FakeWorker, "terminate", lambda self: None), patch.object(
            sup, "_is_ready", return_value=True
        ):
            sup._replace_worker(old.pid)  # pylint: disable=protected-access
        assert "kill" in old.events

    def test_unknown_pid_is_ignored(self, tmp_path):
        sup = _supervisor(tmp_path)
        before = list(sup.processes)
        sup._replace_worker(1)  # pylint: disable=protected-access
        assert sup.processes == before

    def test_sighup_replaces_every_worker_one_at_a_time(self, tmp_path):
        sup = _supervisor(tmp_path, workers=2)
        old = list(sup.processes)
        sup._replace_all.set()  # pylint: disable=protected-access
        with patch.object(sup, "_is_ready", return_value=True), patch.object(
            worker_supervisor.threading, "Thread"
        ) as thread:
            sup.keep_subprocess_alive()
            (pids,) = thread.call_args.kwargs["args"]
            sup._replace(pids)  # pylint: disable=protected-access
        assert pids == [p.pid for p in old]
        assert not any(p in sup.processes for p in old)
        assert all(not p.alive for p in old)


class TestKeepAlive:
    def test_a_dead_worker_is_restarted_in_place(self, tmp_path):
        sup = _supervisor(tmp_path, workers=2)
        dead, other = sup.processes[0], sup.processes[1]
        dead.alive = False
        dead.process.exitcode = 1
        sup.keep_subprocess_alive()
        assert sup.processes[1] is other
        assert sup.processes[0] is not dead and sup.processes[0].alive

    def test_a_hung_worker_is_killed_and_restarted(self, tmp_path):
        sup = _supervisor(tmp_path)
        hung = sup.processes[0]
        hung.healthy = False  # running, but no answer to the ping
        sup.keep_subprocess_alive()
        assert "kill" in hung.events
        assert sup.processes[0] is not hung

    def test_one_replacement_at_a_time(self, tmp_path):
        sup = _supervisor(tmp_path, workers=2)
        a, b = sup.processes[0], sup.processes[1]
        _touch(tmp_path, f"{a.pid}.recycle")
        _touch(tmp_path, f"{b.pid}.recycle")
        started = []
        with patch.object(worker_supervisor.threading, "Thread") as thread:
            thread.return_value.start.side_effect = lambda: started.append(1)
            sup.keep_subprocess_alive()
            sup.keep_subprocess_alive()  # a replacement is already running
        assert started == [1]

    def test_run_starts_the_workers_and_stops_them(self, tmp_path):
        sup = Supervisor(None, 2, str(tmp_path), 1, context=object())
        with patch.object(sup, "_install_signals"), patch.object(
            worker_supervisor, "CHECK_SECONDS", 0.01
        ):
            threading.Timer(0.1, sup.should_exit.set).start()
            assert sup.run() == 0
        assert len(sup.processes) == 2
        assert all(p.events == ["start", "terminate"] for p in sup.processes)


class TestRequests:
    def test_oldest_request_from_a_current_worker(self, tmp_path):
        sup = _supervisor(tmp_path, workers=2)
        a, b = sup.processes[0], sup.processes[1]
        _touch(tmp_path, f"{b.pid}.recycle")
        os.utime(tmp_path / f"{b.pid}.recycle", (1, 1))
        _touch(tmp_path, f"{a.pid}.recycle")
        _touch(tmp_path, "12345.recycle")  # a worker that is gone
        _touch(tmp_path, "junk.recycle")
        assert sup._pending_request() == b.pid  # pylint: disable=protected-access
        assert not (tmp_path / "12345.recycle").exists()
        assert not (tmp_path / "junk.recycle").exists()

    def test_replace_clears_its_request(self, tmp_path):
        sup = _supervisor(tmp_path)
        pid = sup.processes[0].pid
        _touch(tmp_path, f"{pid}.recycle")
        sup._replacing.set()  # pylint: disable=protected-access
        with patch.object(sup, "_replace_worker", side_effect=RuntimeError("x")):
            sup._replace([pid])  # pylint: disable=protected-access
        assert not (tmp_path / f"{pid}.recycle").exists()
        assert not sup._replacing.is_set()  # pylint: disable=protected-access

    def test_stale_files_are_cleared_at_start(self, tmp_path):
        _touch(tmp_path, "1.recycle")
        _touch(tmp_path, "1.ready")
        _touch(tmp_path, "keep.txt")
        _supervisor(tmp_path)
        assert sorted(os.listdir(tmp_path)) == ["keep.txt"]


class TestWorkerPieces:
    def test_answers_pings_until_the_pipe_closes(self):
        parent, child = Pipe()
        thread = threading.Thread(
            target=worker_supervisor._answer_pings,
            args=(child,),  # pylint: disable=protected-access
        )
        thread.start()
        parent.send(b"ping")
        assert parent.poll(5) and parent.recv() == b"pong"
        parent.close()
        thread.join(5)
        assert not thread.is_alive()

    def test_bind_shares_one_listening_socket(self):
        sock = worker_supervisor.bind("127.0.0.1", 0)
        try:
            assert sock.family == socket.AF_INET
            assert sock.get_inheritable()
        finally:
            sock.close()

    def test_bind_ipv6(self):
        if not socket.has_ipv6:
            pytest.skip("no IPv6")
        try:
            sock = worker_supervisor.bind("::1", 0)
        except OSError:
            pytest.skip("IPv6 loopback unavailable")
        else:
            assert sock.family == socket.AF_INET6
            sock.close()

    def test_run_refuses_a_busy_port(self, tmp_path):
        with patch.object(
            worker_supervisor, "bind", side_effect=OSError("busy")
        ), patch.dict(os.environ), patch.object(
            worker_supervisor.logging, "basicConfig"
        ):
            plan = {"workers": 1, "worker_dir": str(tmp_path), "host": "h", "port": 1}
            assert worker_supervisor.run(plan) == 1


class TestPlan:
    def _run(self, stdout, returncode=0):
        done = SimpleNamespace(stdout=stdout, stderr="", returncode=returncode)
        with patch.object(worker_supervisor.subprocess, "run", return_value=done):
            return worker_supervisor.load_plan()

    def test_supervise(self):
        plan = {"supervise": True, "workers": 2}
        assert self._run("log line\n" + json.dumps(plan)) == plan

    def test_no_supervisor(self):
        assert self._run(json.dumps({"supervise": False})) is None

    def test_failed_or_garbled_plan_starts_without_one(self):
        assert self._run("", returncode=1) is None
        assert self._run("not json") is None

    def test_plan_that_cannot_run(self):
        with patch.object(
            worker_supervisor.subprocess, "run", side_effect=OSError("no python")
        ):
            assert worker_supervisor.load_plan() is None

    def test_plan_module_answers_from_the_server_config(self, tmp_path):
        config = {"api": {"port": 8080}, "license": {"modules_path": str(tmp_path)}}
        with patch("backend.config.config.get_config", return_value=config), patch(
            "backend.persistence.db.get_database_url",
            return_value="postgresql://x/y",
        ), patch(
            "backend.config.bind_policy.resolve_api_bind_host", return_value="127.0.0.1"
        ), patch(
            "backend.startup.workers.resolve", return_value=(3, "test")
        ):
            plan = worker_plan.plan()
        assert plan == {
            "supervise": True,
            "workers": 3,
            "why": "test",
            "host": "127.0.0.1",
            "port": 8080,
            "worker_dir": os.path.join(str(tmp_path), ".runtime", "workers"),
            "healthcheck_timeout": plan["healthcheck_timeout"],
        }

    def test_plan_module_on_sqlite(self):
        with patch("backend.config.config.get_config", return_value={}), patch(
            "backend.persistence.db.get_database_url", return_value="sqlite:///x"
        ):
            assert worker_plan.plan() == {"supervise": False}

    def test_plan_main_prints_one_json_line(self, capsys):
        with patch.object(worker_plan, "plan", side_effect=RuntimeError("bad config")):
            assert worker_plan.main() == 0
        assert json.loads(capsys.readouterr().out) == {"supervise": False}


class TestWorkerDir:
    def test_postgres_default_is_supervised(self, tmp_path):
        config = {"license": {"modules_path": str(tmp_path)}}
        path = worker_plan.worker_dir_for(config, sqlite=False)
        assert path == os.path.join(str(tmp_path), ".runtime", "workers")
        assert os.path.isdir(path)

    def test_sqlite_is_not_supervised(self, tmp_path):
        config = {"license": {"modules_path": str(tmp_path)}}
        assert worker_plan.worker_dir_for(config, sqlite=True) is None

    def test_turned_off(self, tmp_path):
        config = {"license": {"modules_path": str(tmp_path), "engine_recycle": False}}
        assert worker_plan.worker_dir_for(config, sqlite=False) is None

    def test_unwritable_dir(self, tmp_path):
        blocker = tmp_path / "file"
        blocker.write_text("x", encoding="utf-8")
        config = {"license": {"modules_path": str(blocker)}}
        assert worker_plan.worker_dir_for(config, sqlite=False) is None


# -- graceful stop over the pipe (Windows path; 2026-12-26) ------------------------

_RealWorker = worker_supervisor.Worker  # the fixture swaps in _FakeWorker


def _graceful_child(conn) -> None:
    """A stand-in worker: uvicorn's graceful handler, the real ping thread."""
    import signal as _signal  # pylint: disable=import-outside-toplevel
    import time as _time  # pylint: disable=import-outside-toplevel

    stopped = threading.Event()
    # pylint: disable-next=protected-access
    _signal.signal(worker_supervisor._graceful_signal(), lambda *_: stopped.set())
    threading.Thread(
        target=worker_supervisor._answer_pings,  # pylint: disable=protected-access
        args=(conn,),
        daemon=True,
    ).start()
    deadline = _time.monotonic() + 30
    while not stopped.is_set() and _time.monotonic() < deadline:
        _time.sleep(0.05)  # the main thread must run for the handler to fire
    os._exit(7 if stopped.is_set() else 1)  # pylint: disable=protected-access


class TestGracefulStopOverThePipe:
    """Windows has no catchable SIGTERM and CTRL_BREAK_EVENT needs a process
    group the worker does not lead (it would reach every process on the
    console, the supervisor included).  So there the supervisor asks over the
    health-check pipe and the worker raises its own graceful signal."""

    def test_stop_message_raises_the_graceful_signal(self):
        parent, child = Pipe()
        raised = []
        with patch.object(worker_supervisor.signal, "raise_signal", raised.append):
            thread = threading.Thread(
                target=worker_supervisor._answer_pings,  # pylint: disable=protected-access
                args=(child,),
            )
            thread.start()
            parent.send(worker_supervisor.STOP)
            parent.send(b"ping")  # still answering afterwards
            assert parent.poll(5) and parent.recv() == b"pong"
            parent.close()
            thread.join(5)
        # pylint: disable-next=protected-access
        assert raised == [worker_supervisor._graceful_signal()]

    def test_graceful_signal_is_sigbreak_on_windows(self):
        import signal as _signal  # pylint: disable=import-outside-toplevel

        with patch.object(worker_supervisor.signal, "SIGBREAK", 21, create=True):
            assert (
                worker_supervisor._graceful_signal() == 21
            )  # pylint: disable=protected-access
        if not hasattr(_signal, "SIGBREAK"):
            # pylint: disable-next=protected-access
            assert worker_supervisor._graceful_signal() == _signal.SIGTERM

    def _worker(self, context=None):
        import multiprocessing  # pylint: disable=import-outside-toplevel

        # spawn, as the supervisor uses (and the only start method on Windows)
        ctx = context or multiprocessing.get_context("spawn")
        worker = _RealWorker.__new__(_RealWorker)
        worker.parent_conn, child = ctx.Pipe()
        worker.process = ctx.Process(target=_graceful_child, args=(child,))
        worker._pipe_lock = threading.Lock()  # pylint: disable=protected-access
        return worker

    def test_windows_terminate_stops_a_real_worker_gracefully(self):
        worker = self._worker()
        worker.start()
        assert worker.is_alive(5)
        with patch.object(
            worker_supervisor, "_on_windows", return_value=True
        ), patch.object(worker_supervisor.os, "kill") as kill:
            worker.terminate()
        kill.assert_not_called()  # no CTRL_BREAK_EVENT, no signal from outside
        worker.join(20)
        assert worker.process.exitcode == 7  # its own graceful handler ran

    @pytest.mark.skipif(sys.platform == "win32", reason="SIGTERM is POSIX")
    def test_posix_terminate_still_sends_sigterm(self):
        worker = self._worker()
        worker.start()
        assert worker.is_alive(5)
        worker.terminate()
        worker.join(20)
        assert worker.process.exitcode == 7

    def test_windows_worker_with_a_closed_pipe_is_killed(self):
        worker = _RealWorker.__new__(_RealWorker)
        worker._pipe_lock = threading.Lock()  # pylint: disable=protected-access
        worker.parent_conn = SimpleNamespace(
            send=lambda _m: (_ for _ in ()).throw(OSError("closed"))
        )
        events = []
        worker.process = SimpleNamespace(
            exitcode=None, pid=12345, kill=lambda: events.append("kill")
        )
        with patch.object(worker_supervisor, "_on_windows", return_value=True):
            worker.terminate()
        assert events == ["kill"]

    def test_finished_worker_is_left_alone(self):
        worker = _RealWorker.__new__(_RealWorker)
        worker.process = SimpleNamespace(exitcode=0, pid=12345)
        with patch.object(worker_supervisor.os, "kill") as kill:
            worker.terminate()
        kill.assert_not_called()
