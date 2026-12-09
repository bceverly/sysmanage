# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Which hosts use post-quantum key exchange (28.18)."""

from types import SimpleNamespace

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
        cert = render_nginx_configs.PLATFORMS[platform]["TLS_CERT"]
        assert f"if [ -x '{takeover}' ] && [ -f '{cert}' ]; then" in block, platform
