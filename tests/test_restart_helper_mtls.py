# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Agent mutual TLS from a fresh install's first start (ROADMAP 28.4,
Bryan's decision of 2026-12-18).

nginx can ask agents for client certificates only once the SysManage CA
exists, and the server makes it at its first start, after the package's
post-install.  The server now writes ``nginx-mtls-request`` once its CA
exists; the root restart helper writes the agent-mtls snippet, keeps it only
when ``nginx -t`` passes, and reloads nginx.

The helper runs as shipped except ``mtls_platform``, which points at
temporary paths and a stand-in nginx that records what it was asked.
"""

import os
import shutil
import subprocess  # nosec B404 - runs the repository's own helper script
import sys
from pathlib import Path

import pytest

from backend.services import server_restart

REPO = Path(__file__).resolve().parents[1]
HELPER = REPO / "installer" / "restart-helper" / "sysmanage-restart-helper.sh"

needs_posix = pytest.mark.skipif(
    sys.platform.startswith("win") or shutil.which("sh") is None,
    reason="the restart helper is a POSIX shell script",
)


def _fake_nginx(tmp_path, accepts):
    """A stand-in nginx: ``-t`` passes per ``accepts`` (a shell condition on
    the snippet), ``reload`` is recorded."""
    log = tmp_path / "nginx.log"
    nginx = tmp_path / "fake-nginx"
    nginx.write_text(
        "#!/bin/sh\n"
        f'echo "$*" >> "{log}"\n'
        'case "$*" in *-t*) ' + accepts + " ;; esac\nexit 0\n",
        encoding="utf-8",
    )
    nginx.chmod(0o755)
    return nginx, log


@pytest.fixture
def mtls(tmp_path):
    def build(accepts="exit 0"):
        nginx, log = _fake_nginx(tmp_path, accepts)
        ca = tmp_path / "ca.crt"
        snippet = tmp_path / "nginx" / "agent-mtls.conf"
        script = HELPER.read_text(encoding="utf-8")
        start = script.index("mtls_platform() {")
        end = script.index("\n}\n", start) + 3
        stub = (
            "mtls_platform() {\n"
            f'\tmtls_ca="{ca}"\n'
            f'\tmtls_snippet="{snippet}"\n'
            f'\tnginx_test="{nginx} -t"\n'
            f'\tnginx_reload="{nginx} reload"\n'
            "\treturn 0\n}\n"
        )
        path = tmp_path / "helper.sh"
        path.write_text(script[:start] + stub + script[end:], encoding="utf-8")
        request = tmp_path / "restart-request"

        def run():
            return subprocess.run(  # nosec B603 B607 - the test's own copy
                ["sh", str(path), str(request), "nobody"],
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )

        return {"run": run, "ca": ca, "snippet": snippet, "log": log,
                "ask": tmp_path / "nginx-mtls-request"}  # fmt: skip

    return build


@needs_posix
class TestHelperWritesTheSnippet:
    def test_once_the_ca_exists_nginx_asks_for_certificates(self, mtls):
        env = mtls()
        env["ca"].write_text("CA", encoding="utf-8")
        env["ask"].write_text("x", encoding="utf-8")
        result = env["run"]()
        assert result.returncode == 0, result.stdout + result.stderr
        text = env["snippet"].read_text(encoding="utf-8")
        assert "ssl_verify_client optional_no_ca;" in text
        assert f"ssl_client_certificate {env['ca']};" in text
        assert env["log"].read_text(encoding="utf-8").splitlines() == ["-t", "reload"]
        assert not env["ask"].exists()  # the request is consumed

    def test_no_ca_no_snippet(self, mtls):
        env = mtls()
        env["ask"].write_text("x", encoding="utf-8")
        assert env["run"]().returncode == 0
        assert not env["snippet"].exists() and not env["log"].exists()
        assert not env["ask"].exists()

    def test_an_existing_snippet_is_never_touched(self, mtls):
        env = mtls()
        env["ca"].write_text("CA", encoding="utf-8")
        env["snippet"].parent.mkdir()
        env["snippet"].write_text("# admin's own\n", encoding="utf-8")
        assert env["run"]().returncode == 0
        assert env["snippet"].read_text(encoding="utf-8") == "# admin's own\n"
        assert not env["log"].exists()

    def test_a_snippet_nginx_refuses_is_taken_out_and_nothing_reloaded(
        self, mtls, tmp_path
    ):
        # nginx fails its test only while the snippet is there.
        snippet = tmp_path / "nginx" / "agent-mtls.conf"
        env = mtls(accepts=f'[ -e "{snippet}" ] && exit 1')
        env["ca"].write_text("CA", encoding="utf-8")
        result = env["run"]()
        assert result.returncode == 0
        assert not snippet.exists()
        assert not Path(str(snippet) + ".try").exists()
        assert "reload" not in env["log"].read_text(encoding="utf-8")
        assert "refused" in result.stdout

    def test_nginx_failing_for_another_reason_keeps_it_unreloaded(self, mtls):
        env = mtls(accepts="exit 1")  # e.g. no TLS certificate yet
        env["ca"].write_text("CA", encoding="utf-8")
        result = env["run"]()
        assert result.returncode == 0
        assert env["snippet"].exists()
        assert "reload" not in env["log"].read_text(encoding="utf-8")

    def test_the_step_runs_before_the_restart_checks(self):
        script = HELPER.read_text(encoding="utf-8")
        assert (
            script.index("request=${1:-$(default_request)}")
            < script.index("\nensure_agent_mtls\n")
            < script.index('[ -L "$request" ] && refuse')
        )


@pytest.fixture
def host(tmp_path, monkeypatch):
    helper = tmp_path / "helper"
    helper.write_text("#!/bin/sh\n", encoding="utf-8")
    state = tmp_path / "state"
    state.mkdir()
    ca = tmp_path / "ca.crt"
    snippet = tmp_path / "agent-mtls.conf"
    monkeypatch.setattr(server_restart, "_DEFAULT_HELPER", str(helper))
    monkeypatch.setattr(server_restart, "_DEFAULT_STATE_DIR", str(state))
    monkeypatch.setattr(server_restart, "PACKAGED_CA", str(ca))
    monkeypatch.setattr(server_restart, "_DEFAULT_MTLS_SNIPPET", str(snippet))
    monkeypatch.delenv(server_restart.CONTAINER_ENV, raising=False)
    monkeypatch.delenv("SNAP_DATA", raising=False)
    return {"ca": ca, "snippet": snippet, "helper": helper,
            "ask": state / server_restart.MTLS_REQUEST_NAME}  # fmt: skip


class TestServerAsks:
    def test_asks_once_the_ca_exists(self, host):
        host["ca"].write_text("CA", encoding="utf-8")
        assert server_restart.request_nginx_mtls(str(host["ca"]), "linux") is True
        assert host["ask"].exists()

    def test_no_ca_no_request(self, host):
        assert server_restart.request_nginx_mtls(str(host["ca"]), "linux") is False
        assert not host["ask"].exists()

    def test_a_snippet_already_there_needs_no_request(self, host):
        host["ca"].write_text("CA", encoding="utf-8")
        host["snippet"].write_text("x", encoding="utf-8")
        assert server_restart.request_nginx_mtls(str(host["ca"]), "linux") is False

    def test_a_ca_elsewhere_is_not_the_packages(self, host, tmp_path):
        other = tmp_path / "other-ca.crt"
        other.write_text("CA", encoding="utf-8")
        assert server_restart.request_nginx_mtls(str(other), "linux") is False

    def test_no_helper_no_request(self, host):
        host["ca"].write_text("CA", encoding="utf-8")
        os.unlink(host["helper"])
        assert server_restart.request_nginx_mtls(str(host["ca"]), "linux") is False

    def test_never_on_windows_or_in_the_container(self, host, monkeypatch):
        host["ca"].write_text("CA", encoding="utf-8")
        assert server_restart.request_nginx_mtls(str(host["ca"]), "windows") is False
        monkeypatch.setenv(server_restart.CONTAINER_ENV, "1")
        assert server_restart.request_nginx_mtls(str(host["ca"]), "linux") is False

    def test_snippet_paths_per_platform(self):
        assert server_restart.mtls_snippet_path("linux").startswith("/etc/sysmanage/")
        assert server_restart.mtls_snippet_path("freebsd").startswith("/usr/local/")
        assert server_restart.mtls_snippet_path("netbsd").startswith("/usr/pkg/")


def test_the_watchers_watch_the_request():
    path_unit = (REPO / "installer/restart-helper/sysmanage-restart.path").read_text(
        encoding="utf-8"
    )
    plist = (REPO / "installer/restart-helper/com.sysmanage.restart.plist").read_text(
        encoding="utf-8"
    )
    assert "PathExists=/var/lib/sysmanage/nginx-mtls-request" in path_unit
    assert "<string>/var/lib/sysmanage/nginx-mtls-request</string>" in plist
