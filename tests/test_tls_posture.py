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
        assert f"{reload_cmd} >/dev/null 2>&1 || true" in block, platform
