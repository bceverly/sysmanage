# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The upgrade adds the proxy-secret lines to a kept (admin-edited) site file:
only what is missing, only in the packaged site file, and a second run changes
nothing (scripts/nginx_proxy_auth.py SITE_PATCH_SHELL)."""

import importlib.util
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
PACKAGED = REPO / "installer" / "ubuntu" / "sysmanage-nginx.conf"
HEADER = "proxy_set_header X-SysManage-Proxy-Auth $sysmanage_proxy_auth;"
SET_LINE = 'set $sysmanage_proxy_auth "";'

pytestmark = pytest.mark.skipif(
    shutil.which("sh") is None or shutil.which("awk") is None,
    reason="needs a POSIX shell and awk",
)


def _module(name):
    path = REPO / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_tsp_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _old_site():
    """The packaged site as it was before the proxy secret."""
    lines = PACKAGED.read_text(encoding="utf-8").splitlines(keepends=True)
    return "".join(
        line
        for line in lines
        if "X-SysManage-Proxy-Auth" not in line
        and "set $sysmanage_proxy_auth" not in line
    )


def _patch(tmp_path, site, nginx=None):
    """Run the generated shell against ``site``; ``nginx`` fakes `nginx -t`."""
    module = _module("nginx_proxy_auth")
    prefix = "sm_have_nginx=0\n"
    if nginx:
        prefix = f"sm_have_nginx=1\nsm_nginx='{nginx}'\n"
    prefix += f"sm_pa='{tmp_path / 'snip' / 'agent-mtls-proxy-auth.conf'}'\n"
    script = tmp_path / "patch.sh"
    script.write_text(
        prefix + module.SITE_PATCH_SHELL.replace("@CONF_PATH@", str(site)),
        encoding="utf-8",
    )
    return subprocess.run(
        ["sh", "-e", str(script)], check=True, capture_output=True, text=True
    )


def _backups(tmp_path):
    folder = tmp_path / "snip" / "site-backups"
    return sorted(p.name for p in folder.glob("*")) if folder.is_dir() else []


def test_old_site_gets_the_lines_and_a_second_run_changes_nothing(tmp_path):
    site = tmp_path / "sysmanage-nginx.conf"
    site.write_text(_old_site(), encoding="utf-8")
    site.chmod(0o640)
    first = _patch(tmp_path, site)
    assert "now sends the proxy secret" in first.stdout
    text = site.read_text(encoding="utf-8")
    assert text.count(HEADER) == 2  # /api/ and /ws
    assert text.count(SET_LINE) == 1
    assert text.index(SET_LINE) < text.index("agent-mtls*.conf;")
    assert site.stat().st_mode & 0o777 == 0o640
    assert len(_backups(tmp_path)) == 1

    second = _patch(tmp_path, site)
    assert second.stdout == ""
    assert site.read_text(encoding="utf-8") == text
    assert len(_backups(tmp_path)) == 1


def test_each_header_lands_in_the_block_that_sends_the_certificate(tmp_path):
    site = tmp_path / "sysmanage-nginx.conf"
    site.write_text(_old_site(), encoding="utf-8")
    _patch(tmp_path, site)
    for block in site.read_text(encoding="utf-8").split("location ")[1:]:
        body = block.split("\n    }\n")[0]
        assert ("X-SSL-Client-Cert" in body) == (HEADER in body)


def test_packaged_site_is_left_alone(tmp_path):
    site = tmp_path / "sysmanage-nginx.conf"
    shutil.copy(PACKAGED, site)
    assert _patch(tmp_path, site).stdout == ""
    assert site.read_bytes() == PACKAGED.read_bytes()
    assert not _backups(tmp_path)


def test_a_half_done_hand_edit_is_only_completed(tmp_path):
    """The admin added the set line and one header: only the other header is
    added."""
    old = _old_site()
    head, tail = old.split("location /ws", 1)
    head = head.replace(
        "proxy_set_header X-SSL-Client-Cert $ssl_client_escaped_cert;",
        "proxy_set_header X-SSL-Client-Cert $ssl_client_escaped_cert;\n        "
        + HEADER,
        1,
    )
    head = head.replace(
        "    include /etc/sysmanage/nginx/agent-mtls*.conf;",
        "    " + SET_LINE + "\n    include /etc/sysmanage/nginx/agent-mtls*.conf;",
        1,
    )
    site = tmp_path / "sysmanage-nginx.conf"
    site.write_text(head + "location /ws" + tail, encoding="utf-8")
    _patch(tmp_path, site)
    text = site.read_text(encoding="utf-8")
    assert text.count(HEADER) == 2
    assert text.count(SET_LINE) == 1


def test_site_without_the_agent_include_is_not_touched(tmp_path):
    """Without the include the secret is never loaded: the warning, not a
    patch, covers it."""
    old = "".join(
        line
        for line in _old_site().splitlines(keepends=True)
        if "agent-mtls*.conf" not in line
    )
    site = tmp_path / "sysmanage-nginx.conf"
    site.write_text(old, encoding="utf-8")
    assert _patch(tmp_path, site).stdout == ""
    assert site.read_text(encoding="utf-8") == old


def test_backups_beside_the_site_are_never_patched(tmp_path):
    site = tmp_path / "sysmanage-nginx.conf"
    site.write_text(_old_site(), encoding="utf-8")
    kept = tmp_path / "sysmanage-nginx.conf.bak-20261211-pq"
    kept.write_text(_old_site(), encoding="utf-8")
    _patch(tmp_path, site)
    assert HEADER not in kept.read_text(encoding="utf-8")


def test_nginx_refusing_the_result_puts_the_file_back(tmp_path):
    fake = tmp_path / "fake-nginx"
    site = tmp_path / "sysmanage-nginx.conf"
    # Accepts the old file, refuses one that sends the secret.
    fake.write_text(
        f"#!/bin/sh\n! grep -q X-SysManage-Proxy-Auth '{site}'\n", encoding="utf-8"
    )
    fake.chmod(0o755)
    site.write_text(_old_site(), encoding="utf-8")
    out = _patch(tmp_path, site, nginx=str(fake))
    assert "put back as it was" in out.stdout
    assert site.read_text(encoding="utf-8") == _old_site()


def test_every_packaged_preflight_patches_its_own_site():
    render = _module("render_nginx_configs")
    for platform in ("ubuntu", "centos", "opensuse", "alpine", "macos"):
        block = render.preflight_block(platform)
        conf = render.PLATFORMS[platform]["CONF_PATH"]
        assert f"sm_site='{conf}'" in block, platform
        assert block.index("sm_site=") < block.index("does not send the proxy secret")
