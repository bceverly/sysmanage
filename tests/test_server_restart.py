# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""'Restart SysManage now' on the engine-update banner.

The server writes a request file and never restarts itself; a root-side
watcher runs the restart helper (installer/restart-helper), which trusts
nothing in the file.  These tests cover the request (backend/services/
server_restart.py), the API around it and the helper script itself.
"""

import json
import os
import shutil
import signal
import subprocess  # nosec B404 - runs the repository's own helper script
import sys
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

from backend.services import server_restart

REPO = Path(__file__).resolve().parent.parent
HELPER = REPO / "installer" / "restart-helper" / "sysmanage-restart-helper.sh"


@pytest.fixture
def host(tmp_path, monkeypatch):
    """A host with the helper installed and its state directory in tmp_path."""
    helper = tmp_path / "sysmanage-restart-helper"
    helper.write_text("#!/bin/sh\n", encoding="utf-8")
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setattr(server_restart, "_DEFAULT_HELPER", str(helper))
    monkeypatch.setattr(server_restart, "_DEFAULT_STATE_DIR", str(state))
    # The same paths whatever platform the tests run on.
    monkeypatch.setattr(server_restart, "_HELPER_BY_SYSTEM", {})
    monkeypatch.setattr(server_restart, "_STATE_DIR_BY_SYSTEM", {})
    monkeypatch.delenv("SNAP_DATA", raising=False)
    monkeypatch.delenv(server_restart.CONTAINER_ENV, raising=False)
    return {"helper": helper, "request": state / server_restart.REQUEST_NAME}


@pytest.fixture
def container(tmp_path, monkeypatch):
    """The container image: SYSMANAGE_CONTAINER=1, no helper on disk, and
    the exit timer and the signal captured instead of run."""
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setattr(server_restart, "_DEFAULT_STATE_DIR", str(state))
    monkeypatch.setattr(server_restart, "_DEFAULT_HELPER", str(tmp_path / "none"))
    monkeypatch.setattr(server_restart, "_HELPER_BY_SYSTEM", {})
    monkeypatch.setattr(server_restart, "_STATE_DIR_BY_SYSTEM", {})
    monkeypatch.setattr(server_restart, "_container_exit", None)
    monkeypatch.setenv(server_restart.CONTAINER_ENV, "1")
    timers = []

    class FakeTimer:
        def __init__(self, delay, function):
            self.delay = delay
            self.function = function
            self.daemon = False
            self.started = False
            timers.append(self)

        def start(self):
            self.started = True

    monkeypatch.setattr(server_restart.threading, "Timer", FakeTimer)
    kills = []
    monkeypatch.setattr(
        server_restart.os, "kill", lambda pid, sig: kills.append((pid, sig))
    )
    return {"state": state, "timers": timers, "kills": kills}


class TestPaths:
    def test_request_file_per_platform(self):
        assert (
            server_restart.request_path("Linux") == "/var/lib/sysmanage/restart-request"
        )
        assert (
            server_restart.request_path("OpenBSD")
            == "/var/db/sysmanage/restart-request"
        )
        assert (
            server_restart.request_path("Windows")
            == "C:/ProgramData/SysManage/restart-request"
        )

    def test_helper_per_platform(self):
        env = {}
        assert (
            server_restart.helper_path("Linux", env)
            == "/usr/sbin/sysmanage-restart-helper"
        )
        assert server_restart.helper_path("FreeBSD", env).startswith("/usr/local/sbin/")
        assert server_restart.helper_path("NetBSD", env).startswith("/usr/pkg/sbin/")
        assert server_restart.helper_path("Windows", env).endswith(".ps1")

    def test_the_snap_has_no_helper(self):
        env = {"SNAP_DATA": "/var/snap/sysmanage/x1", "SNAP_NAME": "sysmanage"}
        assert server_restart.helper_path("Linux", env) is None
        assert server_restart.helper_installed("Linux", env) is False

    def test_helper_installed_follows_the_file(self, host):
        assert server_restart.helper_installed("Linux", {}) is True
        host["helper"].unlink()
        assert server_restart.helper_installed("Linux", {}) is False


class TestWriteRequest:
    def test_writes_an_atomic_record(self, host):
        request_id = server_restart.write_request("admin@example.com", "Linux")
        record = json.loads(host["request"].read_text(encoding="utf-8"))
        assert record["request_id"] == request_id
        assert record["user"] == "admin@example.com"
        assert record["requested_at"]
        leftovers = [p.name for p in host["request"].parent.iterdir()]
        assert leftovers == [server_restart.REQUEST_NAME]
        if os.name != "nt":
            assert (host["request"].stat().st_mode & 0o777) == 0o600

    def test_refused_without_a_helper(self, host):
        host["helper"].unlink()
        with pytest.raises(server_restart.RestartHelperMissing):
            server_restart.write_request("admin@example.com", "Linux")
        assert not host["request"].exists()

    def test_refused_while_one_is_pending(self, host):
        server_restart.write_request("admin@example.com", "Linux")
        assert server_restart.request_pending("Linux") is True
        with pytest.raises(server_restart.RestartAlreadyPending):
            server_restart.write_request("other@example.com", "Linux")

    def test_a_stale_request_is_replaced(self, host):
        server_restart.write_request("admin@example.com", "Linux")
        old = time.time() - server_restart.PENDING_SECONDS - 5
        os.utime(host["request"], (old, old))
        assert server_restart.request_pending("Linux") is False
        server_restart.write_request("other@example.com", "Linux")
        record = json.loads(host["request"].read_text(encoding="utf-8"))
        assert record["user"] == "other@example.com"

    def test_nothing_pending_without_a_file(self, host):
        assert server_restart.request_pending("Linux") is False


class TestContainer:
    def test_detected_only_from_the_image_variable(self):
        assert server_restart.in_container({"SYSMANAGE_CONTAINER": "1"})
        assert not server_restart.in_container({})
        assert not server_restart.in_container({"SYSMANAGE_CONTAINER": "0"})

    def test_the_restart_policy_stands_in_for_the_helper(self, container):
        assert server_restart.helper_installed()
        assert not server_restart.request_pending()

    def test_a_request_schedules_a_clean_exit_and_writes_no_file(self, container):
        request_id = server_restart.write_request("admin@example.com")
        assert request_id
        (timer,) = container["timers"]
        assert timer.started and timer.daemon
        assert timer.delay == server_restart.CONTAINER_EXIT_DELAY_SECONDS
        assert not (container["state"] / server_restart.REQUEST_NAME).exists()
        assert container["kills"] == []
        timer.function()
        assert container["kills"] == [(server_restart.server_pid(), signal.SIGTERM)]

    def test_a_second_request_is_pending(self, container):
        server_restart.write_request("admin@example.com")
        assert server_restart.request_pending()
        with pytest.raises(server_restart.RestartAlreadyPending):
            server_restart.write_request("admin@example.com")
        assert len(container["timers"]) == 1

    def test_the_command_shown_is_compose(self, container):
        assert server_restart.restart_command("Linux") == (
            "docker compose restart sysmanage"
        )

    def test_one_worker_stops_itself_more_stop_their_parent(self):
        assert server_restart.server_pid({}) == os.getpid()
        assert server_restart.server_pid({"SYSMANAGE_UVICORN_WORKERS": "1"}) == (
            os.getpid()
        )
        assert server_restart.server_pid({"SYSMANAGE_UVICORN_WORKERS": "4"}) == (
            os.getppid()
        )
        assert server_restart.server_pid({"SYSMANAGE_UVICORN_WORKERS": "x"}) == (
            os.getpid()
        )


class TestRestartCommand:
    def test_each_platform(self):
        with patch(
            "backend.services.server_restart.os.path.exists", return_value=False
        ):
            assert "rcctl restart sysmanage" in server_restart.restart_command(
                "OpenBSD"
            )
            assert "service sysmanage restart" in server_restart.restart_command(
                "FreeBSD"
            )
            assert server_restart.restart_command("Windows") == (
                "Restart-Service SysManageServer"
            )
            assert "brew services" in server_restart.restart_command("Darwin")
            assert "systemctl restart sysmanage" in server_restart.restart_command(
                "Linux"
            )

    def test_macos_package_and_alpine(self):
        with patch("backend.services.server_restart.os.path.exists", return_value=True):
            assert "launchctl kickstart -k system/com.sysmanage.server" in (
                server_restart.restart_command("Darwin")
            )
            assert "rc-service sysmanage restart" in server_restart.restart_command(
                "Linux"
            )


class TestModuleCompatFields:
    @staticmethod
    def _call(is_admin: bool):
        # pylint: disable=import-outside-toplevel
        from backend.api import license_management

        with patch.object(
            license_management, "_is_admin", return_value=is_admin
        ), patch(
            "backend.licensing.migration_compat.refresh_incompatibilities",
            return_value=[],
        ), patch.object(
            license_management, "sessionmaker"
        ):
            return license_management.get_module_compatibility(
                current_user="admin@example.com"
            )

    def test_admin_sees_helper_and_command(self, host):
        result = self._call(is_admin=True)
        assert result.restart_helper_available is True
        assert result.restart_requested is False
        assert result.restart_command

    def test_admin_sees_a_pending_request(self, host):
        server_restart.write_request("admin@example.com")
        assert self._call(is_admin=True).restart_requested is True

    def test_non_admin_sees_nothing(self, host):
        server_restart.write_request("admin@example.com")
        result = self._call(is_admin=False)
        assert result.restart_helper_available is False
        assert result.restart_requested is False
        assert result.restart_command == ""


class TestRequestEndpoint:
    @staticmethod
    def _db(is_admin: bool):
        user = MagicMock(is_admin=is_admin, id="u-1")
        session = MagicMock()
        session.query.return_value.filter.return_value.first.return_value = user
        session.__enter__ = MagicMock(return_value=session)
        session.__exit__ = MagicMock(return_value=False)
        return session

    def _call(self, is_admin: bool):
        # pylint: disable=import-outside-toplevel
        from backend.api import license_management

        session = self._db(is_admin)
        with patch.object(license_management, "db_module"), patch.object(
            license_management, "sessionmaker"
        ) as maker, patch.object(license_management, "AuditService") as audit:
            maker.return_value.return_value = session
            return (
                license_management._request_restart("admin@example.com", session),
                audit,
            )

    def test_admin_request_writes_the_file_and_audits(self, host):
        request_id, audit = self._call(is_admin=True)
        assert host["request"].exists()
        audit.log.assert_called_once()
        kwargs = audit.log.call_args.kwargs
        assert kwargs["username"] == "admin@example.com"
        assert kwargs["details"] == {"request_id": request_id}

    def test_non_admin_is_refused(self, host):
        with pytest.raises(HTTPException) as exc:
            self._call(is_admin=False)
        assert exc.value.status_code == 403
        assert not host["request"].exists()

    def test_no_helper_is_a_conflict_naming_the_command(self, host):
        host["helper"].unlink()
        with pytest.raises(HTTPException) as exc:
            self._call(is_admin=True)
        assert exc.value.status_code == 409
        assert server_restart.restart_command() in exc.value.detail

    def test_a_second_request_is_a_conflict(self, host):
        self._call(is_admin=True)
        with pytest.raises(HTTPException) as exc:
            self._call(is_admin=True)
        assert exc.value.status_code == 409

    def test_route_is_registered(self):
        # pylint: disable=import-outside-toplevel
        from backend.api.license_management import router

        assert "/license/restart-server" in [route.path for route in router.routes]


# --------------------------------------------------------------------------
# The helper script.  The real restart is replaced by one that leaves a
# marker; everything else -- the checks, the removal -- runs as shipped.
# --------------------------------------------------------------------------

needs_posix = pytest.mark.skipif(
    sys.platform.startswith("win") or shutil.which("sh") is None,
    reason="the restart helper is a POSIX shell script",
)


@pytest.fixture
def helper(tmp_path):
    marker = tmp_path / "restarted"
    script = HELPER.read_text(encoding="utf-8")
    start = script.index("restart_sysmanage() {")
    end = script.index("\n}\n", start) + 3
    script = (
        script[:start]
        + f'restart_sysmanage() {{\n\ttouch "{marker}"\n}}\n'
        + script[end:]
    )
    # The agent-mtls step works on this machine's real paths: covered with
    # its own stand-ins in tests/test_restart_helper_mtls.py.
    script = script.replace("\nensure_agent_mtls\n", "\n:\n", 1)
    path = tmp_path / "helper.sh"
    path.write_text(script, encoding="utf-8")
    request = tmp_path / "restart-request"
    owner = subprocess.run(  # nosec B603 B607 - fixed command
        ["id", "-un"], capture_output=True, text=True, check=True
    ).stdout.strip()

    def run(user: str = owner):
        return subprocess.run(  # nosec B603 B607 - the test's own copy
            ["sh", str(path), str(request), user],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )

    return {"run": run, "request": request, "marker": marker, "tmp": tmp_path}


@needs_posix
class TestHelperScript:
    def test_nothing_to_do_without_a_request(self, helper):
        result = helper["run"]()
        assert result.returncode == 0
        assert not helper["marker"].exists()

    def test_a_valid_request_restarts_and_is_removed(self, helper):
        helper["request"].write_text("{}", encoding="utf-8")
        result = helper["run"]()
        assert result.returncode == 0, result.stdout + result.stderr
        assert helper["marker"].exists()
        assert not helper["request"].exists()

    def test_a_symlink_is_refused_and_its_target_left_alone(self, helper):
        target = helper["tmp"] / "precious"
        target.write_text("keep", encoding="utf-8")
        helper["request"].symlink_to(target)
        result = helper["run"]()
        assert result.returncode == 1
        assert "symlink" in result.stdout
        assert not helper["marker"].exists()
        assert not helper["request"].is_symlink()
        assert target.read_text(encoding="utf-8") == "keep"

    def test_a_directory_is_refused(self, helper):
        helper["request"].mkdir()
        result = helper["run"]()
        assert result.returncode == 1
        assert not helper["marker"].exists()

    def test_another_owner_is_refused(self, helper):
        helper["request"].write_text("{}", encoding="utf-8")
        result = helper["run"](user="root" if os.getuid() != 0 else "nobody")
        assert result.returncode == 1
        assert "not owned by" in result.stdout
        assert not helper["marker"].exists()
        assert not helper["request"].exists()

    def test_an_old_request_is_refused(self, helper):
        helper["request"].write_text("{}", encoding="utf-8")
        old = time.time() - 11 * 60
        os.utime(helper["request"], (old, old))
        result = helper["run"]()
        assert result.returncode == 1
        assert "older than" in result.stdout
        assert not helper["marker"].exists()
        assert not helper["request"].exists()

    def test_only_the_sysmanage_service_is_restarted(self):
        script = HELPER.read_text(encoding="utf-8")
        start = script.index("restart_sysmanage() {")
        body = script[start : script.index("\n}\n", start)]
        for command in (
            "systemctl restart sysmanage.service",
            "launchctl kickstart -k system/com.sysmanage.server",
            "rcctl restart sysmanage",
            "rc-service sysmanage restart",
            "service sysmanage restart",
        ):
            assert command in body
