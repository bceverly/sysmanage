# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""nginx's proxy secret (2026-12-22): the backend believes X-SSL-Client-Cert
and the address headers only from requests carrying it.

* the secret file: where each platform keeps it (held to the nginx table),
  what is believed in it;
* the middleware: a forged certificate header without the secret is treated
  as no certificate; with it the certificate passes; the address headers
  follow the same rule, with the allowance for an nginx site that predates
  the secret; the secret header never reaches the app;
* the installers: every rendered site sends the header from the variable
  the snippet sets, and the generated shell makes the file once and keeps it.
"""

# pylint: disable=missing-function-docstring,redefined-outer-name,protected-access

import asyncio
import importlib.util
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from backend.security import proxy_auth
from backend.startup import proxy_auth_middleware
from backend.startup.proxy_auth_middleware import ProxyAuthMiddleware

REPO = Path(__file__).resolve().parent.parent
SECRET = "ab" * 32
OTHER = "cd" * 32
CERT = b"-----BEGIN%20CERTIFICATE-----%0Aforged%0A-----END%20CERTIFICATE-----%0A"


def _load(name):
    path = REPO / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_t_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def secret_file(tmp_path, monkeypatch):
    path = tmp_path / proxy_auth.SNIPPET_NAME
    path.write_text(
        f'# test\nset $sysmanage_proxy_auth "{SECRET}";\n', encoding="ascii"
    )
    monkeypatch.setenv(proxy_auth.ENV_VAR, str(path))
    proxy_auth.reset_for_tests()
    yield path
    proxy_auth.reset_for_tests()


@pytest.fixture
def no_secret(tmp_path, monkeypatch):
    monkeypatch.setenv(proxy_auth.ENV_VAR, str(tmp_path / "absent.conf"))
    proxy_auth.reset_for_tests()
    yield
    proxy_auth.reset_for_tests()


def _run(headers, peer="127.0.0.1", kind="http"):
    """The scope the app sees after the middleware."""
    seen = {}

    async def app(scope, _receive, _send):
        seen.update(scope)

    scope = {
        "type": kind,
        "headers": headers,
        "client": (peer, 40000),
        "scheme": "http",
    }
    asyncio.run(ProxyAuthMiddleware(app)(scope, None, None))
    return seen


def _names(scope):
    return [name for name, _value in scope["headers"]]


# --- the secret file -------------------------------------------------------


def test_secret_path_per_platform():
    env = {}
    assert proxy_auth.secret_path({}, "Linux", env) == (
        "/etc/sysmanage/nginx/agent-mtls-proxy-auth.conf"
    )
    assert proxy_auth.secret_path({}, "FreeBSD", env).startswith("/usr/local/etc/")
    assert proxy_auth.secret_path({}, "Darwin", env).startswith("/usr/local/etc/")
    assert proxy_auth.secret_path({}, "NetBSD", env).startswith("/usr/pkg/etc/")
    assert proxy_auth.secret_path({}, "OpenBSD", env).startswith("/etc/sysmanage/")
    assert proxy_auth.secret_path({}, "Windows", env).startswith("C:/ProgramData/")
    snap = {"SNAP_DATA": "/var/snap/sysmanage/x1/", "SNAP_NAME": "sysmanage"}
    assert proxy_auth.secret_path({}, "Linux", snap) == (
        "/var/snap/sysmanage/x1/nginx/agent-mtls-proxy-auth.conf"
    )
    configured = {"security": {"proxy_auth_file": " /srv/secret.conf "}}
    assert proxy_auth.secret_path(configured, "Linux", {}) == "/srv/secret.conf"
    assert (
        proxy_auth.secret_path(configured, "Linux", {proxy_auth.ENV_VAR: "/e"}) == "/e"
    )


def test_secret_path_matches_the_nginx_table():
    """The backend reads the file the packages write and nginx includes."""
    render = _load("render_nginx_configs")
    systems = {
        "centos": "Linux",
        "ubuntu": "Linux",
        "opensuse": "Linux",
        "alpine": "Linux",
        "openbsd": "OpenBSD",
        "netbsd": "NetBSD",
        "macos": "Darwin",
        "windows": "Windows",
    }
    for platform, system in systems.items():
        expected = render.nginx_proxy_auth.snippet_path(render.PLATFORMS[platform])
        assert proxy_auth.secret_path({}, system, {}) == expected, platform
    freebsd = render.nginx_proxy_auth.snippet_path(render.PLATFORMS["freebsd"])
    assert freebsd.replace("%%PREFIX%%", "/usr/local") == proxy_auth.secret_path(
        {}, "FreeBSD", {}
    )
    snap = render.nginx_proxy_auth.snippet_path(render.PLATFORMS["snap"])
    assert snap.replace("%%SNAP_DATA%%", "/d") == proxy_auth.secret_path(
        {}, "Linux", {"SNAP_DATA": "/d"}
    )


@pytest.mark.parametrize(
    "text,expected",
    [
        (f'set $sysmanage_proxy_auth "{SECRET}";', SECRET),
        (f'# c\n  set  $sysmanage_proxy_auth   "{SECRET}" ;  \n', SECRET),
        (f'set $sysmanage_proxy_auth "{SECRET[:-2]}";', None),
        (f'set $sysmanage_proxy_auth "{SECRET.upper()}";', None),
        ('set $sysmanage_proxy_auth "";', None),
        (f'set $other "{SECRET}";', None),
        ("", None),
    ],
)
def test_parse_secret(text, expected):
    assert proxy_auth.parse_secret(text) == expected


def test_read_secret_reasons(tmp_path):
    assert proxy_auth.read_secret(str(tmp_path / "nope")) == (None, "absent")
    bad = tmp_path / "bad.conf"
    bad.write_text('set $sysmanage_proxy_auth "x";\n')
    assert proxy_auth.read_secret(str(bad)) == (None, "malformed")


# --- the middleware -----------------------------------------------------------


def test_forged_certificate_without_the_secret_is_no_certificate(secret_file):
    scope = _run([(b"x-ssl-client-cert", CERT), (b"host", b"x")])
    assert b"x-ssl-client-cert" not in _names(scope)
    assert b"host" in _names(scope)
    assert scope[proxy_auth_middleware.SCOPE_KEY] == proxy_auth.MISSING


def test_forged_certificate_with_a_wrong_secret_is_no_certificate(secret_file):
    scope = _run(
        [
            (b"x-ssl-client-cert", CERT),
            (b"x-sysmanage-proxy-auth", OTHER.encode()),
            (b"x-forwarded-for", b"203.0.113.9"),
            (b"x-real-ip", b"203.0.113.9"),
        ]
    )
    names = _names(scope)
    assert b"x-ssl-client-cert" not in names
    assert b"x-forwarded-for" not in names and b"x-real-ip" not in names
    assert b"x-sysmanage-proxy-auth" not in names
    assert scope["client"][0] == "127.0.0.1"
    assert scope[proxy_auth_middleware.SCOPE_KEY] == proxy_auth.WRONG


def test_two_secret_headers_are_wrong(secret_file):
    scope = _run(
        [
            (b"x-sysmanage-proxy-auth", SECRET.encode()),
            (b"x-sysmanage-proxy-auth", SECRET.encode()),
            (b"x-ssl-client-cert", CERT),
        ]
    )
    assert scope[proxy_auth_middleware.SCOPE_KEY] == proxy_auth.WRONG
    assert b"x-ssl-client-cert" not in _names(scope)


def test_nginx_with_the_secret_passes_certificate_and_address(secret_file):
    scope = _run(
        [
            (b"x-ssl-client-cert", CERT),
            (b"x-sysmanage-proxy-auth", SECRET.encode()),
            (b"x-forwarded-for", b"198.51.100.1, 203.0.113.9"),
            (b"x-forwarded-proto", b"https"),
        ]
    )
    names = _names(scope)
    assert b"x-ssl-client-cert" in names
    assert b"x-sysmanage-proxy-auth" not in names  # never reaches the app
    assert scope["client"][0] == "203.0.113.9"  # right-most hop, not the left
    assert scope["scheme"] == "https"
    assert scope[proxy_auth_middleware.SCOPE_KEY] == proxy_auth.VERIFIED


def test_websocket_scheme(secret_file):
    scope = _run(
        [
            (b"x-sysmanage-proxy-auth", SECRET.encode()),
            (b"x-forwarded-proto", b"https"),
        ],
        kind="websocket",
    )
    assert scope["scheme"] == "wss"


def test_forwarded_for_from_an_untrusted_peer_is_not_applied(secret_file):
    scope = _run(
        [
            (b"x-sysmanage-proxy-auth", SECRET.encode()),
            (b"x-forwarded-for", b"203.0.113.9"),
        ],
        peer="192.0.2.50",
    )
    assert scope["client"][0] == "192.0.2.50"


def test_old_nginx_site_keeps_addresses_until_the_secret_is_seen(secret_file):
    """A site that predates the secret: addresses believed as before, the
    certificate never; once nginx has sent the secret, a request without it
    is someone else's."""
    before = _run([(b"x-forwarded-for", b"203.0.113.9"), (b"x-ssl-client-cert", CERT)])
    assert before["client"][0] == "203.0.113.9"
    assert b"x-ssl-client-cert" not in _names(before)
    _run([(b"x-sysmanage-proxy-auth", SECRET.encode())])
    after = _run([(b"x-forwarded-for", b"203.0.113.9")])
    assert after["client"][0] == "127.0.0.1"
    assert b"x-forwarded-for" not in _names(after)


def test_no_secret_file_ignores_certificates(no_secret):
    scope = _run(
        [
            (b"x-ssl-client-cert", CERT),
            (b"x-sysmanage-proxy-auth", SECRET.encode()),
            (b"x-forwarded-for", b"203.0.113.9"),
        ]
    )
    assert b"x-ssl-client-cert" not in _names(scope)
    assert scope[proxy_auth_middleware.SCOPE_KEY] == proxy_auth.NO_SECRET
    assert scope["client"][0] == "203.0.113.9"


def test_refusals_are_logged_once_per_cause(secret_file, caplog):
    caplog.set_level("WARNING", logger="backend.security.proxy_auth")
    for _attempt in range(3):
        _run([(b"x-ssl-client-cert", CERT)])
        _run([(b"x-ssl-client-cert", CERT), (b"x-sysmanage-proxy-auth", b"nope")])
    messages = [r.getMessage() for r in caplog.records]
    assert len(messages) == 2
    assert any("without nginx's proxy secret" in m for m in messages)
    assert any("not this server's" in m for m in messages)
    assert all(SECRET not in m for m in messages)


def test_lifespan_passes_through(secret_file):
    seen = {}

    async def app(scope, _receive, _send):
        seen.update(scope)

    asyncio.run(ProxyAuthMiddleware(app)({"type": "lifespan"}, None, None))
    assert seen == {"type": "lifespan"}


def test_secret_file_written_later_is_picked_up(tmp_path, monkeypatch):
    path = tmp_path / proxy_auth.SNIPPET_NAME
    monkeypatch.setenv(proxy_auth.ENV_VAR, str(path))
    monkeypatch.setattr(proxy_auth, "_RECHECK_SECONDS", 0.0)
    proxy_auth.reset_for_tests()
    assert proxy_auth.check([SECRET.encode()]) == proxy_auth.NO_SECRET
    path.write_text(f'set $sysmanage_proxy_auth "{SECRET}";\n')
    assert proxy_auth.check([SECRET.encode()]) == proxy_auth.VERIFIED
    proxy_auth.reset_for_tests()


def test_status_for_the_settings_card():
    assert proxy_auth.status(proxy_auth.VERIFIED) == "ok"
    assert proxy_auth.status(proxy_auth.NO_SECRET) == "not_configured"
    assert proxy_auth.status(proxy_auth.MISSING) == "not_sent"
    assert proxy_auth.status(proxy_auth.WRONG) == "not_sent"


# --- the installers -------------------------------------------------------------


def test_every_rendered_site_sends_the_secret():
    render = _load("render_nginx_configs")
    for platform in render.PLATFORMS:
        text = render.render(platform)
        assert text.count(
            "proxy_set_header X-SysManage-Proxy-Auth $sysmanage_proxy_auth;"
        ) == text.count("proxy_pass "), platform
        default = text.index('set $sysmanage_proxy_auth "";')
        include = text.index("agent-mtls*.conf;")
        assert default < include, platform  # the snippet, included after, wins


def test_every_packaged_preflight_makes_the_secret():
    render = _load("render_nginx_configs")
    for platform in render.POST_INSTALL_SCRIPTS:
        block = render.preflight_block(platform)
        expected = render.nginx_proxy_auth.snippet_path(render.PLATFORMS[platform])
        expected = expected.replace("%%PREFIX%%", "/usr/local")
        assert f"sm_pa='{expected}'" in block, platform
        # Before nginx is tested and reloaded.
        assert block.index("sm_pa=") < block.index("$sm_nginx -t"), platform
    for script in render.nginx_proxy_auth.FUNCTION_SCRIPTS:
        text = script.read_text(encoding="utf-8")
        assert "sysmanage_proxy_secret() {" in text
        assert text.count("sysmanage_proxy_secret") >= 2, script  # defined and called


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX shell")
def test_generated_shell_makes_the_secret_once(tmp_path):
    module = _load("nginx_proxy_auth")
    target = tmp_path / "nginx" / module.SNIPPET_NAME
    script = tmp_path / "make.sh"
    script.write_text(
        "set -e\n"
        + module.function_block(str(target), "no-such-group-sysmanage-test", "")
        + "sysmanage_proxy_secret\n",
        encoding="utf-8",
    )
    subprocess.run(["sh", str(script)], check=True, capture_output=True, timeout=60)
    first = target.read_text(encoding="ascii")
    secret = proxy_auth.parse_secret(first)
    assert secret and len(secret) == 64
    assert oct(os.stat(target).st_mode & 0o777) == "0o600"
    subprocess.run(["sh", str(script)], check=True, capture_output=True, timeout=60)
    assert target.read_text(encoding="ascii") == first  # kept
    target.write_text("garbage\n")
    subprocess.run(["sh", str(script)], check=True, capture_output=True, timeout=60)
    assert proxy_auth.parse_secret(target.read_text(encoding="ascii")) not in (
        None,
        secret,
    )


def test_windows_installer_writes_the_same_file():
    text = (REPO / "installer" / "windows" / "install-nginx.ps1").read_text(
        encoding="utf-8"
    )
    assert "agent-mtls-proxy-auth.conf" in text
    assert (
        "Set-ProxySecret" in text.split('Write-Log "=== SysManage nginx setup ==="')[1]
    )
    assert '"*S-1-5-18:F" "*S-1-5-32-544:F"' in text


def test_container_shares_the_secret_with_the_server():
    dockerfile = (REPO / "container" / "Dockerfile").read_text(encoding="utf-8")
    assert (
        "SYSMANAGE_PROXY_AUTH_FILE=/run/sysmanage-nginx/agent-mtls-proxy-auth.conf"
        in dockerfile
    )
    assert "scripts/nginx_proxy_auth.py" in dockerfile
    entry = (REPO / "container" / "nginx" / "entrypoint.sh").read_text(encoding="utf-8")
    assert "\nproxy_secret\n" in entry
    compose = (REPO / "container" / "compose.yaml").read_text(encoding="utf-8")
    assert '- "10101"' in compose


def test_preflight_warns_when_a_kept_site_does_not_send_the_secret(tmp_path):
    """An admin's edited site file survives the upgrade: the package says
    that agent certificates are now ignored, and what to add."""
    render = _load("render_nginx_configs")
    block = render.preflight_block("ubuntu")
    assert "/etc/nginx/sites-available/sysmanage-nginx.conf' ] && ! grep -q" in block
    module = _load("nginx_proxy_auth")
    site = tmp_path / "site.conf"
    script = tmp_path / "check.sh"
    script.write_text(module.SITE_CHECK_SHELL.replace("@CONF_PATH@", str(site)))
    site.write_text("proxy_set_header X-SSL-Client-Cert $ssl_client_escaped_cert;\n")
    old = subprocess.run(
        ["sh", str(script)], check=True, capture_output=True, text=True
    )
    assert "IGNORES agent certificates" in old.stdout
    site.write_text("proxy_set_header X-SysManage-Proxy-Auth $sysmanage_proxy_auth;\n")
    new = subprocess.run(
        ["sh", str(script)], check=True, capture_output=True, text=True
    )
    assert new.stdout == ""
