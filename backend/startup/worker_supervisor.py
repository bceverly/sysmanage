# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
The server's worker supervisor: a small parent process that starts the
workers and replaces one with no downtime.

WHY
---
A live engine swap leaves the old build mapped in each worker
(``engine_swap``); only a fresh process gives that memory back.  What the
pinned uvicorn (0.40.0, ``uvicorn/supervisors/multiprocess.py``) offers does
not replace a worker without a gap, checked in its source on 2026-12-19:

* SIGHUP (``restart_all``) terminates and JOINS each worker before starting
  its replacement: with one worker nothing accepts while it restarts.
* SIGTTIN adds a worker, but SIGTTOU stops the LAST one in its list -- the
  one SIGTTIN just added -- so the pair cannot retire an old worker.
* With one worker ``uvicorn.run`` runs no supervisor at all.

SMALL ON PURPOSE
----------------
This module imports the standard library and nothing else: no ``backend``
code, no uvicorn, FastAPI, SQLAlchemy or engines.  The first version
subclassed uvicorn's supervisor inside ``backend.main``, so the parent held
the whole application (about 270 MB on a single-worker server -- too much on
a 4 GB server, Bryan, 2026-12-19).  Now the parent:

1. asks ``backend.startup.worker_plan`` in a throwaway process whether to
   supervise, how many workers, and which address to bind (the server's own
   configuration code answers; its memory goes when it exits);
2. binds the listening socket once;
3. starts each worker as a fresh process that imports ``backend.main`` and
   serves on that socket (``serve_worker``) -- exactly what a worker ran
   before, the application loaded once per worker.

WHAT IT DOES
------------
It keeps the workers alive (a dead or hung one -- no answer to a ping within
``api.worker_healthcheck_seconds`` -- is replaced, as uvicorn did), stops
them gracefully on SIGINT / SIGTERM, replaces them all one at a time on
SIGHUP, and watches ``SYSMANAGE_WORKER_DIR`` for ``<pid>.recycle`` requests
from its workers (``engine_recycle``).  For each, one at a time, on a helper
thread:

1. start a new worker on the same listening socket;
2. wait until it writes ``<pid>.ready`` (end of its startup) and a moment
   more for its listener -- the old worker keeps serving meanwhile;
3. put the new worker in the old one's place, then stop the old one
   gracefully (SIGTERM; on Windows a "stop" over its health-check pipe,
   which the worker turns into its own SIGBREAK -- see ``Worker.terminate``): it stops
   accepting, finishes the requests in flight, runs its shutdown (releasing
   the leader lock, if it held it) and exits.  After
   ``RETIRE_TIMEOUT_SECONDS`` a worker that has not exited is killed.

If the new worker does not become ready, it is stopped and the old one stays.

Files, not signals, so it works the same on every platform the server runs
on: systemd, the BSD rc.d scripts and daemon(8), macOS launchd, the Windows
service, the container -- all of them start ``python -m backend.main`` and
see one long-lived parent process, as before.

Used only on PostgreSQL: the old and new worker overlap for a moment, and
leader election and per-host queue claims need PostgreSQL's advisory locks
to make that safe.  On SQLite (or with the ``engine_recycle`` setting off) the
plan says so and ``backend.main`` starts uvicorn as before.
"""

import contextlib
import json
import logging
import multiprocessing
import os
import signal
import socket
import subprocess  # nosec B404  # runs this interpreter on one fixed module
import sys
import threading
import time
from typing import Any, List, Optional

logger = logging.getLogger("sysmanage.supervisor")

PLAN_MODULE = "backend.startup.worker_plan"
PLAN_TIMEOUT_SECONDS = 300
ENV_DIR = "SYSMANAGE_WORKER_DIR"
ENV_WORKERS = "SYSMANAGE_UVICORN_WORKERS"
CHECK_SECONDS = 0.5
READY_TIMEOUT_SECONDS = 600.0
LISTEN_GRACE_SECONDS = 2.0
RETIRE_TIMEOUT_SECONDS = 900.0
REQUEST_SUFFIX = ".recycle"
READY_SUFFIX = ".ready"


# -- the plan ---------------------------------------------------------------------


def load_plan() -> Optional[dict]:
    """The supervisor's plan, or None to start the server without one."""
    try:
        done = subprocess.run(  # nosec B603  # this interpreter, one fixed module
            [sys.executable, "-m", PLAN_MODULE],
            capture_output=True,
            text=True,
            timeout=PLAN_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        sys.stderr.write(f"No worker supervisor: the plan did not run: {exc}\n")
        return None
    lines = done.stdout.strip().splitlines()
    try:
        found = json.loads(lines[-1]) if done.returncode == 0 and lines else {}
    except ValueError:
        found = {}
    if not isinstance(found, dict) or not found.get("supervise"):
        if done.returncode != 0:
            sys.stderr.write(done.stderr[-2000:])
        return None
    return found


# -- one worker -------------------------------------------------------------------


STOP = b"stop"


def _on_windows() -> bool:
    return os.name == "nt"


def _graceful_signal() -> int:
    """The signal uvicorn treats as "finish in-flight requests and exit".

    On Windows that is SIGBREAK (SIGTERM there cannot be caught); uvicorn
    installs its handler for it with ``signal.signal``."""
    return getattr(signal, "SIGBREAK", signal.SIGTERM)


def _answer_pings(conn) -> None:
    """In a worker: answer the supervisor's health check (a thread).

    ``b"stop"`` asks for a graceful stop: the worker raises its own graceful
    signal, so uvicorn's handler runs in the main thread exactly as if the
    signal had come from outside."""
    try:
        while True:
            message = conn.recv()
            if message == b"ping":
                conn.send(b"pong")
            elif message == STOP:
                signal.raise_signal(_graceful_signal())
    except (EOFError, OSError):
        pass  # the supervisor is gone or closed the pipe


def _worker_main(sock: socket.socket, conn) -> None:
    """A worker process: import the application and serve on ``sock``."""
    threading.Thread(target=_answer_pings, args=(conn,), daemon=True).start()
    from backend import main as server_main  # pylint: disable=import-outside-toplevel

    server_main.serve_worker([sock])


class Worker:
    """One worker process and the pipe its health check answers on."""

    def __init__(self, context, sock: socket.socket) -> None:
        self.parent_conn, child_conn = context.Pipe()
        self.process = context.Process(target=_worker_main, args=(sock, child_conn))
        # The health check (supervisor loop) and a stop (replacement thread)
        # share the pipe: one message exchange at a time.
        self._pipe_lock = threading.Lock()

    @property
    def pid(self) -> Optional[int]:
        """The worker's process id once started."""
        return self.process.pid

    def start(self) -> None:
        """Start the worker."""
        self.process.start()

    def is_alive(self, timeout: float = 5) -> bool:
        """Running, and answering its health check within ``timeout``."""
        if not self.process.is_alive():
            return False
        # A closed pipe is a worker that cannot answer: not alive.
        with self._pipe_lock, contextlib.suppress(EOFError, OSError):
            self.parent_conn.send(b"ping")
            if self.parent_conn.poll(timeout):
                self.parent_conn.recv()
                return True
        return False

    def terminate(self) -> None:
        """Ask for a graceful stop (uvicorn finishes requests in flight).

        POSIX: SIGTERM.  Windows: a "stop" over the pipe.  uvicorn's own
        supervisor sends CTRL_BREAK_EVENT there, but GenerateConsoleCtrlEvent
        takes a process GROUP id, and a multiprocessing worker leads no group:
        the event then goes to every process on the console -- the supervisor
        and the replacement worker too -- and under a service with no console
        it fails outright, leaving the old worker running.  A worker whose
        pipe is already closed cannot be asked (nor answer a health check):
        it is killed."""
        if self.process.exitcode is not None or self.process.pid is None:
            return
        if not _on_windows():
            os.kill(self.process.pid, signal.SIGTERM)
            return
        if not self.request_stop():
            self.kill()

    def request_stop(self) -> bool:
        """Send the graceful-stop request over the pipe; False if it is closed."""
        with self._pipe_lock:
            try:
                self.parent_conn.send(STOP)
            except (EOFError, OSError):
                return False
        return True

    def kill(self) -> None:
        """Stop at once."""
        self.process.kill()

    def join(self, timeout: Optional[float] = None) -> None:
        """Wait for the worker to exit."""
        self.process.join(timeout)


# -- the supervisor ---------------------------------------------------------------


class Supervisor:  # pylint: disable=too-many-instance-attributes
    """Starts the workers, keeps them alive and replaces one on request."""

    def __init__(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        sock: socket.socket,
        workers: int,
        worker_dir: str,
        healthcheck_timeout: float = 5,
        context: Any = None,
    ) -> None:
        self.sock = sock
        self.workers = max(1, workers)
        self.worker_dir = worker_dir
        self.healthcheck_timeout = healthcheck_timeout
        self.context = context or multiprocessing.get_context("spawn")
        self.processes: List[Worker] = []
        self._extra: List[Worker] = []  # starting or retiring, not in the list
        self._lock = threading.RLock()
        self._replacing = threading.Event()
        self._replace_all = threading.Event()
        self.should_exit = threading.Event()
        os.makedirs(worker_dir, exist_ok=True)
        self._clear_dir()

    def _new_worker(self) -> Worker:
        worker = Worker(self.context, self.sock)
        worker.start()
        return worker

    # -- the request directory ----------------------------------------------------

    def _clear_dir(self) -> None:
        for name in os.listdir(self.worker_dir):
            if name.endswith((REQUEST_SUFFIX, READY_SUFFIX)):
                self._remove(name)

    def _remove(self, name: str) -> None:
        # Already gone is the goal.
        with contextlib.suppress(OSError):
            os.remove(os.path.join(self.worker_dir, name))

    def _pending_request(self) -> Optional[int]:
        """The oldest request from a current worker; stale files dropped."""
        with self._lock:
            pids = {p.pid for p in self.processes}
        found = []
        for name in os.listdir(self.worker_dir):
            if not name.endswith(REQUEST_SUFFIX):
                continue
            try:
                pid = int(name[: -len(REQUEST_SUFFIX)])
            except ValueError:
                self._remove(name)
                continue
            if pid not in pids:
                self._remove(name)
                continue
            path = os.path.join(self.worker_dir, name)
            found.append((os.path.getmtime(path), pid))
        return min(found)[1] if found else None

    def _is_ready(self, pid: Optional[int]) -> bool:
        return pid is not None and os.path.exists(
            os.path.join(self.worker_dir, f"{pid}{READY_SUFFIX}")
        )

    # -- the loop -------------------------------------------------------------------

    def run(self) -> int:
        """Start the workers and supervise them until told to stop."""
        self._install_signals()
        with self._lock:
            for _ in range(self.workers):
                self.processes.append(self._new_worker())
        logger.info(
            "Started %d worker(s): %s",
            len(self.processes),
            ", ".join(str(p.pid) for p in self.processes),
        )
        while not self.should_exit.wait(CHECK_SECONDS):
            self.keep_subprocess_alive()
        logger.info("Stopping the workers")
        self.terminate_all()
        self.join_all()
        return 0

    def _install_signals(self) -> None:
        def stop(*_args):
            self.should_exit.set()

        def replace_all(*_args):
            self._replace_all.set()

        signal.signal(signal.SIGINT, stop)
        signal.signal(signal.SIGTERM, stop)
        if hasattr(signal, "SIGHUP"):
            signal.signal(signal.SIGHUP, replace_all)  # pylint: disable=no-member

    def keep_subprocess_alive(self) -> None:
        """Replace dead or hung workers, then serve one replacement request."""
        with self._lock:
            current = list(self.processes)
        for worker in current:
            if self.should_exit.is_set():
                return
            if worker.is_alive(self.healthcheck_timeout):
                continue
            self._restart_dead(worker)
        if self.should_exit.is_set() or self._replacing.is_set():
            return
        self._start_replacement()

    def _restart_dead(self, worker: Worker) -> None:
        if worker.process.exitcode is None:
            worker.kill()  # hung: no answer to its health check
        worker.join()
        with self._lock:
            if worker not in self.processes:
                return
            new = self._new_worker()
            self.processes[self.processes.index(worker)] = new
        self._remove(f"{worker.pid}{READY_SUFFIX}")
        logger.warning(
            "Worker [%s] died (exit %s); started [%s]",
            worker.pid,
            worker.process.exitcode,
            new.pid,
        )

    def _start_replacement(self) -> None:
        if self._replace_all.is_set():
            self._replace_all.clear()
            with self._lock:
                pids = [p.pid for p in self.processes]
        else:
            try:
                pid = self._pending_request()
            except OSError as exc:
                logger.warning("Cannot read %s: %s", self.worker_dir, exc)
                return
            pids = [pid] if pid is not None else []
        if pids:
            self._replacing.set()
            threading.Thread(
                target=self._replace, args=(pids,), name="worker-replace", daemon=True
            ).start()

    def terminate_all(self) -> None:
        """Ask every worker, including one starting or retiring, to stop."""
        with self._lock:
            everyone = list(self.processes) + list(self._extra)
        for worker in everyone:
            worker.terminate()

    def join_all(self) -> None:
        """Wait for every worker to exit."""
        with self._lock:
            everyone = list(self.processes) + list(self._extra)
        for worker in everyone:
            worker.join()

    # -- replacing workers ------------------------------------------------------------

    def _replace(self, old_pids: List[int]) -> None:
        try:
            for old_pid in old_pids:
                if self.should_exit.is_set():
                    return
                try:
                    self._replace_worker(old_pid)
                except Exception:  # pylint: disable=broad-except
                    logger.exception("Replacing worker %d failed", old_pid)
                finally:
                    self._remove(f"{old_pid}{REQUEST_SUFFIX}")
        finally:
            self._replacing.clear()

    def _replace_worker(self, old_pid: int) -> None:
        with self._lock:
            old = next((p for p in self.processes if p.pid == old_pid), None)
        if old is None:
            return
        new = Worker(self.context, self.sock)
        with self._lock:
            self._extra.append(new)
        new.start()
        logger.info(
            "Replacing worker [%d] to free old engine builds: started [%s]",
            old_pid,
            new.pid,
        )
        if not self._wait_ready(new):
            logger.error(
                "Replacement worker [%s] did not become ready; keeping [%d]",
                new.pid,
                old_pid,
            )
            self._discard(new)
            return
        with self._lock:
            self._extra.remove(new)
            self._extra.append(old)
            self.processes[self.processes.index(old)] = new
        self._retire(old)
        with self._lock:
            self._extra.remove(old)
        self._remove(f"{old_pid}{READY_SUFFIX}")
        logger.info("Worker [%d] replaced by [%s]", old_pid, new.pid)

    def _wait_ready(self, new: Worker) -> bool:
        deadline = time.monotonic() + READY_TIMEOUT_SECONDS
        while time.monotonic() < deadline and not self.should_exit.is_set():
            if not new.process.is_alive():
                return False
            if self._is_ready(new.pid):
                time.sleep(LISTEN_GRACE_SECONDS)  # its listener opens next
                return new.process.is_alive()
            time.sleep(0.5)
        return False

    def _discard(self, worker: Worker) -> None:
        self._stop(worker)
        with self._lock:
            if worker in self._extra:
                self._extra.remove(worker)

    def _retire(self, old: Worker) -> None:
        """A graceful stop; killed only after RETIRE_TIMEOUT_SECONDS."""
        self._stop(old)

    @staticmethod
    def _stop(worker: Worker) -> None:
        worker.terminate()
        worker.join(RETIRE_TIMEOUT_SECONDS)
        if worker.process.is_alive():
            logger.warning(
                "Worker [%s] still running after %.0f s; killing it",
                worker.pid,
                RETIRE_TIMEOUT_SECONDS,
            )
            worker.kill()
            worker.join()


# -- the parent process -----------------------------------------------------------


def bind(host: str, port: int) -> socket.socket:
    """The listening socket every worker shares (as uvicorn binds it)."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((host, port))
    sock.set_inheritable(True)
    return sock


def _detach_main_module() -> None:
    """Keep the workers from re-running ``backend.main`` as ``__mp_main__``.

    A spawned process first re-imports the parent's main module; here that is
    ``backend.main``, which would load the whole application once more in
    every worker before the worker imports it for real.  The parent has
    finished with its main module, so it is pointed at this small module."""
    sys.modules["__main__"] = sys.modules[__name__]


def run(plan: dict) -> int:
    """The supervised server's parent process; blocks until it stops."""
    from backend.utils import log_redaction  # noqa: PLC0415

    log_redaction.install()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )
    workers = int(plan["workers"])
    worker_dir = str(plan["worker_dir"])
    os.environ[ENV_WORKERS] = str(workers)
    os.environ[ENV_DIR] = worker_dir
    logger.info(
        "Launching %d supervised worker(s) (%s; %s) on %s:%s",
        workers,
        plan.get("why", ""),
        worker_dir,
        plan["host"],
        plan["port"],
    )
    try:
        sock = bind(str(plan["host"]), int(plan["port"]))
    except OSError:
        logger.exception("Cannot listen on %s:%s", plan["host"], plan["port"])
        return 1
    _detach_main_module()
    supervisor = Supervisor(
        sock, workers, worker_dir, float(plan.get("healthcheck_timeout") or 5)
    )
    return supervisor.run()
