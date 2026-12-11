# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The site file's listen lines and certificate live in two included files
(scripts/nginx_site_tls.py).

Production, 2026-12-11: every Ubuntu upgrade asked about sysmanage-nginx.conf
because it held the site's own certificate paths and an HTTP/2 form the site
never chose.  Now the packaged file only includes tls-listen.conf (rewritten
for the installed nginx on every upgrade) and tls-certificate.conf (written
once, then the admin's).
"""

import importlib.util
import os
import subprocess  # nosec B404  # runs the generated shell with a fake nginx
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "render_nginx_configs", REPO / "scripts" / "render_nginx_configs.py"
)
render_nginx_configs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(render_nginx_configs)

LE_CERT = "/etc/letsencrypt/live/example.org/fullchain.pem"
LE_KEY = "/etc/letsencrypt/live/example.org/privkey.pem"


def test_conffile_platforms_include_both_files():
    for platform in render_nginx_configs.POST_INSTALL_SCRIPTS:
        text = render_nginx_configs.render(platform)
        assert "tls-listen.conf;" in text and "tls-certificate.conf;" in text
        assert "ssl_certificate " not in text and "listen 443" not in text


@pytest.mark.parametrize("platform", ["openbsd", "snap", "windows"])
def test_platforms_without_the_generated_block_keep_them_inline(platform):
    text = render_nginx_configs.render(platform)
    assert "listen 443 ssl http2;" in text and "ssl_certificate " in text
    assert "tls-listen.conf" not in text


def test_the_freebsd_port_copy_keeps_them_inline():
    """The port installs no generated post-install block to write the files."""
    text = render_nginx_configs.render("freebsd", includes=False)
    assert "listen 443 ssl http2;" in text and "tls-certificate.conf" not in text


def _run(tmp_path, monkeypatch, version, site_text=None):
    etc = tmp_path / "etc"
    (etc / "nginx").mkdir(parents=True, exist_ok=True)
    site = etc / "site.conf"
    if site_text is not None:
        site.write_text(site_text)
    table = dict(render_nginx_configs.PLATFORMS["ubuntu"])
    table.update(
        RELOAD_CMD="true",
        CONF_PATH=str(site),
        TLS_CERT=str(etc / "server.crt"),
        TLS_KEY=str(etc / "server.key"),
        MTLS_INCLUDE=str(etc / "nginx" / "agent-mtls*.conf"),
        MTLS_SNIPPET=str(etc / "nginx" / "agent-mtls.conf"),
        CA_CERT=str(etc / "ca.crt"),
        AIRGAP_ROOT=str(tmp_path / "data" / "airgap-repo") + "/",
    )
    monkeypatch.setitem(render_nginx_configs.PLATFORMS, "lab", table)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    fake = bin_dir / "nginx"
    fake.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = -t ]; then exit 0; fi\n'
        f'echo "nginx version: nginx/{version}" >&2\n'
    )
    fake.chmod(0o755)
    subprocess.run(  # nosec B603 B607  # the generated script, fake nginx
        ["sh", "-c", render_nginx_configs.preflight_block("lab")],
        env={"PATH": f"{bin_dir}:{os.environ['PATH']}"},
        check=False,
        capture_output=True,
    )
    return (etc / "nginx" / "tls-listen.conf", etc / "nginx" / "tls-certificate.conf")


pytestmark_shell = pytest.mark.skipif(
    sys.platform == "win32", reason="runs the generated shell"
)


@pytestmark_shell
@pytest.mark.parametrize(
    "version, http2_on",
    [("1.28.3", True), ("1.25.1", True), ("1.24.0", False), ("1.18.0", False)],
)
def test_http2_takes_the_form_the_installed_nginx_reads(
    tmp_path, monkeypatch, version, http2_on
):
    listen, _cert = _run(tmp_path, monkeypatch, version)
    text = listen.read_text()
    assert ("http2 on;" in text) is http2_on
    assert ("listen 443 ssl http2;" in text) is not http2_on
    assert "[::]:443" in text


@pytestmark_shell
def test_an_upgrade_starts_from_the_certificate_the_site_names(tmp_path, monkeypatch):
    site = (
        "server {\n"
        f"    ssl_certificate     {LE_CERT};\n"
        f"    ssl_certificate_key {LE_KEY};\n"
        "}\n"
    )
    _listen, cert = _run(tmp_path, monkeypatch, "1.28.3", site)
    text = cert.read_text()
    assert f"ssl_certificate     {LE_CERT};" in text
    assert f"ssl_certificate_key {LE_KEY};" in text


@pytestmark_shell
def test_a_fresh_install_names_the_packaged_paths(tmp_path, monkeypatch):
    _listen, cert = _run(tmp_path, monkeypatch, "1.28.3", "server {}\n")
    assert f"ssl_certificate     {tmp_path}/etc/server.crt;" in cert.read_text()


@pytestmark_shell
def test_the_certificate_file_is_never_rewritten(tmp_path, monkeypatch):
    _listen, cert = _run(tmp_path, monkeypatch, "1.28.3", "server {}\n")
    cert.write_text(f"ssl_certificate {LE_CERT};\nssl_certificate_key {LE_KEY};\n")
    _run(tmp_path, monkeypatch, "1.30.0", "server {}\n")
    assert cert.read_text().startswith(f"ssl_certificate {LE_CERT};")
