# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Which hosts use post-quantum key exchange (28.18)."""

import os
import subprocess  # nosec B404  # runs the generated preflight
import sys
from types import SimpleNamespace

import pytest

from backend.services import tls_posture
from backend.websocket import heartbeat_batch
from scripts import render_nginx_configs


def _host(group=None, library=None):
    return SimpleNamespace(tls_group=group, tls_library=library)


def test_hybrid_groups_by_name_and_by_codepoint():
    for group in ("X25519MLKEM768", "SecP256r1MLKEM768", "0x11ec", "0x11ED"):
        assert tls_posture.status(_host(group)) == tls_posture.POST_QUANTUM, group
    for group in ("X25519", "prime256v1", "secp384r1"):
        assert tls_posture.status(_host(group)) == tls_posture.CLASSICAL, group
    assert tls_posture.status(_host()) == tls_posture.UNKNOWN


def test_the_heartbeat_report_is_stored_and_junk_is_ignored():
    host = _host("X25519", "OpenSSL 3.0.13")
    tls_posture.note(host, None)  # an older agent: last report kept
    assert host.tls_group == "X25519"
    tls_posture.note(host, {"group": "X25519MLKEM768", "library": "OpenSSL 3.5.5"})
    assert (host.tls_group, host.tls_library) == ("X25519MLKEM768", "OpenSSL 3.5.5")
    tls_posture.note(host, {"group": 7, "library": "x" * 500})
    assert host.tls_group is None and len(host.tls_library) == 128


def test_a_new_report_is_not_batched_away():
    before = {"agent_version": "1", "tls": {"group": "X25519"}}
    after = {"agent_version": "1", "tls": {"group": "X25519MLKEM768"}}
    assert heartbeat_batch.fingerprint(before) != heartbeat_batch.fingerprint(after)


def test_every_post_install_script_writes_the_report_and_reloads():
    """Existing installs get it with no hand edit: the snippet sits where the
    include every installed configuration already has picks it up."""
    for platform in render_nginx_configs.POST_INSTALL_SCRIPTS:
        block = render_nginx_configs.preflight_block(platform)
        include = render_nginx_configs.PLATFORMS[platform]["MTLS_INCLUDE"]
        snippet = include.replace("agent-mtls*.conf", "agent-mtls-tls-group.conf")
        # FreeBSD's table serves the port (%%PREFIX%%); the package is /usr/local.
        snippet = snippet.replace("%%PREFIX%%", "/usr/local")
        assert f"> '{snippet}'" in block, platform
        assert "add_header X-SysManage-TLS-Group $ssl_curve always;" in block
        reload_cmd = render_nginx_configs.PLATFORMS[platform]["RELOAD_CMD"]
        # Reloaded through the selection: the system nginx unless
        # sysmanage-nginx serves SysManage (28.18).
        assert f"sm_reload='{reload_cmd}'" in block, platform
        assert "$sm_reload >/dev/null 2>&1 || true" in block, platform


def test_the_post_install_uses_sysmanage_nginx_where_it_is_installed():
    """28.18 (2026-12-09): where sysmanage-nginx is installed, every test,
    reload and version check is ITS, and the server's package hands it the
    ports once a certificate exists.  No step names the system nginx
    directly, which would test a configuration nothing serves."""
    for platform in render_nginx_configs.POST_INSTALL_SCRIPTS:
        block = render_nginx_configs.preflight_block(platform)
        code = [
            line.strip()
            for line in block.splitlines()
            if line.strip() and not line.strip().startswith(("#", "echo"))
        ]
        for line in code:
            assert not line.startswith("nginx "), (platform, line)
            assert "if nginx" not in line and "! nginx" not in line, (platform, line)
            assert "$(nginx" not in line and "command -v nginx" not in line.replace(
                "|| command -v nginx", ""
            ), (platform, line)
        if platform not in render_nginx_configs.SM_NGINX:
            continue
        binary, conf, reload_cmd = render_nginx_configs.SM_NGINX[platform]
        assert f"if [ -x '{binary}' ]; then" in block, platform
        assert f"sm_nginx='{binary} -c {conf}'" in block, platform
        assert f"sm_reload='{reload_cmd}'" in block, platform
        takeover = binary.replace("/sbin/nginx", "/libexec/takeover.sh")
        cert = render_nginx_configs.PLATFORMS[platform]["TLS_CERT"].replace(
            "%%PREFIX%%", "/usr/local"
        )
        assert f"if [ -x '{takeover}' ] && [ -f '{cert}' ]; then" in block, platform


def _run_preflight(tmp_path, monkeypatch, nginx_test):
    """Run the generated preflight against a fake nginx whose ``-t`` is the
    shell condition ``nginx_test``; returns the snippet path."""
    etc = tmp_path / "etc"
    table = dict(render_nginx_configs.PLATFORMS["ubuntu"])
    table.update(
        RELOAD_CMD="true",
        TLS_CERT=str(etc / "server.crt"),
        TLS_KEY=str(etc / "server.key"),
        MTLS_INCLUDE=str(etc / "nginx" / "agent-mtls*.conf"),
        MTLS_SNIPPET=str(etc / "nginx" / "agent-mtls.conf"),
        CA_CERT=str(etc / "ca.crt"),
        AIRGAP_ROOT=str(tmp_path / "data" / "airgap-repo") + "/",
    )
    monkeypatch.setitem(render_nginx_configs.PLATFORMS, "lab", table)
    snippet = etc / "nginx" / "agent-mtls-tls-group.conf"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "nginx"
    fake.write_text(
        "#!/bin/sh\n"
        f'if [ "$1" = -t ]; then {nginx_test}; fi\n'
        'echo "nginx version: nginx/1.30.8 built with OpenSSL 3.5.9" >&2\n'
    )
    fake.chmod(0o755)
    script = render_nginx_configs.preflight_block("lab")
    subprocess.run(  # nosec B603 B607  # the generated script, fake nginx
        ["sh", "-c", script],
        env={"PATH": f"{bin_dir}:{os.environ['PATH']}", "SNIPPET": str(snippet)},
        check=False,
        capture_output=True,
    )
    return snippet


@pytest.mark.skipif(sys.platform == "win32", reason="runs the generated shell")
def test_a_fresh_install_keeps_the_report_while_the_certificate_is_missing(
    tmp_path, monkeypatch
):
    """nginx fails its test for want of a certificate: the snippet is not the
    cause, so it stays (it used to be dropped until the next upgrade, leaving
    a new server with no report and no gate; FreeBSD 15, 2026-12-10)."""
    snippet = _run_preflight(
        tmp_path, monkeypatch, f'[ -f "{tmp_path}/etc/server.crt" ] || exit 1; exit 0'
    )
    assert "X-SysManage-TLS-Group" in snippet.read_text()


@pytest.mark.skipif(sys.platform == "win32", reason="runs the generated shell")
def test_a_snippet_nginx_rejects_is_still_removed(tmp_path, monkeypatch):
    """With the snippet present nginx fails, without it nginx passes: the
    snippet is the cause, so it goes (no previous copy to restore)."""
    snippet = _run_preflight(
        tmp_path, monkeypatch, '[ -f "$SNIPPET" ] && exit 1; exit 0'
    )
    assert not snippet.exists()
