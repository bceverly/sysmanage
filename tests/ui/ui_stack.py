# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The isolated SysManage stack the Selenium UI suite drives.

The suite must never talk to (or write a user into) the developer's real
server.  It reuses the load harness's disposable server, tests/load/stack.py:
a throwaway PostgreSQL (a container, or a native cluster where docker is
absent, as on the BSDs), a standalone single-tenant config that never reads
/etc/sysmanage.yaml, migrations, and the server on its own port.  On top of
that it runs a Vite dev server on its own port, proxying /api to that
server, and provisions the same test user `make test-e2e` uses
(scripts/e2e_test_user.py) in the throwaway database.

The stack is a load-harness *instance* of its own (SYSMANAGE_LOAD_INSTANCE,
default 40 here, override with SYSMANAGE_UI_STACK_INSTANCE), so it can run
beside the dev server on 8080/3000 and beside a load stack.

`make test-e2e` (Playwright) drives the same stack through tests/ui/e2e_run.py,
on an instance of its own and with the WebUI served from the built bundle
(`vite preview`) instead of the dev server.
"""

import importlib.util
import os
import signal
import socket
import subprocess  # nosec B404  # fixed argv lists, no shell
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
INSTANCE = os.environ.get("SYSMANAGE_UI_STACK_INSTANCE", "40")
WEBUI_PORT_BASE = 13000
# What _seed_host() adds; the Hosts and Updates tests look for them.
SEED_HOST_FQDN = "uitest-host.example.com"
SEED_PACKAGE = "uitest-package"


def _load_harness(instance):
    """tests/load/stack.py, bound to this stack's instance.

    stack.py fixes its state directory, container name and ports from
    SYSMANAGE_LOAD_INSTANCE when it is imported, so the variable is set
    first; a copy already imported for another instance is refused rather
    than silently shared."""
    os.environ["SYSMANAGE_LOAD_INSTANCE"] = str(instance)
    from tests.load import stack  # pylint: disable=import-outside-toplevel

    if str(stack.INSTANCE) != str(instance):
        raise RuntimeError(
            f"tests.load.stack was already imported for instance {stack.INSTANCE}; "
            f"this UI stack needs its own instance ({instance})"
        )
    return stack


def _e2e_user_module():
    """scripts/e2e_test_user.py (scripts/ is not a package)."""
    path = REPO / "scripts" / "e2e_test_user.py"
    spec = importlib.util.spec_from_file_location("e2e_test_user", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _port_open(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


def _wait_http(url, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            # nosemgrep: dynamic-urllib-use-detected -- polls the disposable test stack's own localhost URL
            with urllib.request.urlopen(url, timeout=5) as resp:  # nosec B310
                if resp.status == 200:
                    return True
        except urllib.error.HTTPError as exc:
            exc.close()  # an unclosed HTTPError leaks its response (ResourceWarning)
        except (urllib.error.URLError, OSError):
            pass  # not up yet
        time.sleep(1)
    return False


class UIStack:
    """A running isolated stack: URLs, the database URL and the test user.

    ``webui`` is "dev" (the Vite dev server, what the Selenium suite uses) or
    "preview" (`vite preview` serving frontend/dist, which must be built
    first; Playwright uses it because the dev server's on-the-fly transforms
    stall under parallel workers).  ``seed`` adds the demo host and update
    the Selenium tests look for."""

    def __init__(self, instance=INSTANCE, webui="dev", seed=True):
        self.harness = _load_harness(instance)
        self.webui = webui
        self.seed = seed
        self.api_port = 18080 + int(instance)
        self.webui_port = WEBUI_PORT_BASE + int(instance)
        # 127.0.0.1, never "localhost": a privileged IPv6 stack on this
        # machine must not be able to answer instead of ours.
        self.api_url = f"http://127.0.0.1:{self.api_port}"
        self.base_url = f"http://127.0.0.1:{self.webui_port}"
        self.timeout = 30
        self.db_url = None
        self._vite = None
        self._vite_log = None
        self._users = None

    def start(self):
        """Bring the server, the WebUI and the test user up."""
        if _port_open(self.webui_port):
            raise RuntimeError(
                f"port {self.webui_port} is already in use; stop what holds it "
                f"(ss -ltnp | grep :{self.webui_port}) or pick another instance "
                "with SYSMANAGE_UI_STACK_INSTANCE"
            )
        try:
            # Leftovers of an interrupted run (same instance) go first.
            self.harness.down()
            self.harness.up(self.api_port, None, pin=False)
        except SystemExit as exc:  # the harness reports failures this way
            raise RuntimeError(f"isolated UI stack failed to start: {exc}") from exc
        state = self.harness.load_state()
        self.db_url = state["db_url"].replace(
            "postgresql://", "postgresql+psycopg://", 1
        )
        self._start_vite()
        self._users = _e2e_user_module()
        if not self._users.create_test_user(self.db_url):
            raise RuntimeError("could not create the UI test user")
        if self.seed:
            self._seed_host()

    def _seed_host(self):
        """One approved host with one available update, so the Hosts grid
        and the Updates list have real data to show (an empty grid still
        renders its header row, which a test must not mistake for data)."""
        from sqlalchemy import (  # pylint: disable=import-outside-toplevel
            create_engine,
            text,
        )

        host_id = str(uuid.uuid4())
        engine = create_engine(self.db_url)
        try:
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO host (id, active, fqdn, ipv4, status, "
                        "approval_status, reboot_required, script_execution_enabled, "
                        "last_access) VALUES (:id, true, :fqdn, '192.0.2.10', 'up', "
                        "'approved', false, false, NOW())"
                    ),
                    {"id": host_id, "fqdn": SEED_HOST_FQDN},
                )
                conn.execute(
                    text(
                        "INSERT INTO package_update (id, host_id, package_name, "
                        "current_version, available_version, package_manager, "
                        "update_type, requires_reboot, status, discovered_at, "
                        "created_at, updated_at) VALUES (:id, :host_id, :pkg, "
                        "'1.0-1', '1.0-2', 'apt', 'security', false, 'available', "
                        "NOW(), NOW(), NOW())"
                    ),
                    {"id": str(uuid.uuid4()), "host_id": host_id, "pkg": SEED_PACKAGE},
                )
        finally:
            engine.dispose()

    @property
    def credentials(self):
        """(email, password) of the provisioned test user."""
        return self._users.TEST_USER_EMAIL, self._users.TEST_USER_PASSWORD

    def _start_vite(self):
        vite = REPO / "frontend" / "node_modules" / ".bin" / "vite"
        if not vite.exists():
            raise RuntimeError(
                "frontend/node_modules is missing: run `npm install` in frontend/"
            )
        env = dict(os.environ)
        env.update(
            FORCE_HTTP="true",
            VITE_HOST="127.0.0.1",
            VITE_PORT=str(self.webui_port),
            VITE_BACKEND_HOST="127.0.0.1",
            VITE_BACKEND_PORT=str(self.api_port),
        )
        log_path = self.harness.STATE_DIR / "vite.log"
        argv = [str(vite), "--strictPort"]
        if self.webui == "preview":
            if not (REPO / "frontend" / "dist" / "index.html").exists():
                raise RuntimeError(
                    "frontend/dist is missing: run `npm run build` in frontend/"
                )
            argv.insert(1, "preview")
        # The log stays open for the child's lifetime; closed in stop().
        self._vite_log = open(log_path, "ab")  # pylint: disable=consider-using-with
        self._vite = (
            subprocess.Popen(  # nosec B603 # pylint: disable=consider-using-with
                argv,
                cwd=REPO / "frontend",
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=self._vite_log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        )
        if not _wait_http(f"{self.base_url}/", 120):
            raise RuntimeError(
                f"Vite did not come up on {self.base_url}; see {log_path}"
            )
        if self.webui == "dev":
            # The first request for the app makes Vite optimize dependencies;
            # pay that here, not inside the first test's timeouts.
            _wait_http(f"{self.base_url}/src/index.tsx", 180)

    def _stop_vite(self):
        if self._vite is None:
            return
        try:
            os.killpg(self._vite.pid, signal.SIGTERM)
            self._vite.wait(timeout=15)
        except ProcessLookupError:
            pass  # already gone
        except subprocess.TimeoutExpired:
            os.killpg(self._vite.pid, signal.SIGKILL)
            self._vite.wait(timeout=5)
        self._vite = None

    def stop(self):
        """Tear everything down; the throwaway database goes with it."""
        if self._users is not None and self.db_url:
            self._users.delete_test_user(self.db_url)
        self._stop_vite()
        if self._vite_log is not None:
            self._vite_log.close()
            self._vite_log = None
        self.harness.down()
        # The config holds the throwaway database's password and JWT secret.
        (self.harness.STATE_DIR / "sysmanage-load.yaml").unlink(missing_ok=True)
