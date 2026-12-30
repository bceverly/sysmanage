# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""sysmanage-nginx (ROADMAP 28.18, decided 2026-12-09): nginx with OpenSSL 3.5
linked in, a separate package that takes ports 80 and 443 from a system nginx
which cannot offer post-quantum key exchange.  Lab-proven 2026-12-09 on
Ubuntu 24.04, Rocky 9 and Alpine 3.20 (classical before, X25519MLKEM768
after, classical again once removed).  These tests keep the pieces agreeing:
the paths the server's install steps use are the ones the package installs,
and each package hands the ports over and back at the right moments.
"""

import importlib.util
import os
import shutil
import subprocess  # nosec B404  # runs the repository's own shell function
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
PQ = REPO / "installer" / "nginx-pq"
FILES = PQ / "files"


def _render():
    spec = importlib.util.spec_from_file_location(
        "render_nginx_configs", REPO / "scripts" / "render_nginx_configs.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _pins(path):
    pins = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.startswith("#"):
            name, value = line.split("=", 1)
            pins[name.strip()] = value.strip()
    return pins


def test_sources_are_pinned_and_openssl_has_one_pin():
    pins = _pins(PQ / "pins")
    for name in ("NGINX", "PCRE2", "ZLIB"):
        assert re.fullmatch(r"[0-9a-f]{64}", pins[f"{name}_SHA256"]), name
        assert pins[f"{name}_URL"].startswith("https://"), name
        assert pins[f"{name}_VERSION"] in pins[f"{name}_URL"], name
    # The private Python and this nginx carry the same OpenSSL, kept current
    # by one refresh workflow.
    assert not any(k.startswith("OPENSSL") for k in pins)
    build = (PQ / "build-nginx.sh").read_text(encoding="utf-8")
    assert '. "$HERE/../bsd-python/pins"' in build
    assert _pins(REPO / "installer" / "bsd-python" / "pins")[
        "OPENSSL_VERSION"
    ].startswith("3.5")


def test_the_build_links_statically_and_proves_post_quantum():
    build = (PQ / "build-nginx.sh").read_text(encoding="utf-8")
    # The configure flags the native and the cross build share
    # (build-nginx-cross.sh, 2026-12-22) live in configure-args.sh.
    assert "configure-args.sh" in build
    assert "configure-args.sh" in (PQ / "build-nginx-cross.sh").read_text(
        encoding="utf-8"
    )
    build += (PQ / "configure-args.sh").read_text(encoding="utf-8")
    for flag in (
        "--with-http_ssl_module",
        "--with-http_v2_module",
        "--without-http_auth_basic_module",
        "--with-pcre-opt=-fPIC",
        "--with-zlib-opt=-fPIC",
        "no-shared no-module",
    ):
        assert flag in build, flag
    # OpenSSL's configuration directory is its own: the OS's openssl.cnf (a
    # Red Hat crypto policy) would take ML-KEM out of its default groups.
    assert "--openssldir=$PREFIX/ssl" in build
    # Every build proves the handshake both ways and checks what it links.
    assert "ask X25519MLKEM768" in build and "ask X25519)" in build
    assert '[ "$PQ" = X25519MLKEM768 ]' in build
    assert '[ "$CLASSICAL" = X25519 ]' in build
    assert "(NEEDED)" in build


def test_server_install_steps_and_the_package_agree_on_paths():
    render = _render()
    unit = (FILES / "sysmanage-nginx.service").read_text(encoding="utf-8")
    initd = (FILES / "sysmanage-nginx.initd").read_text(encoding="utf-8")
    takeover = (FILES / "takeover.sh").read_text(encoding="utf-8")
    packager = (PQ / "package-linux.sh").read_text(encoding="utf-8")
    for platform in ("ubuntu", "centos", "opensuse", "alpine"):
        binary, conf, reload_cmd = render.SM_NGINX[platform]
        assert binary == "/usr/lib/sysmanage-nginx/sbin/nginx", platform
        assert conf == "/etc/sysmanage-nginx/nginx.conf", platform
        assert "sysmanage-nginx" in reload_cmd and "reload" in reload_cmd, platform
    assert f"ExecStart={binary} -c {conf}" in unit
    assert f'command="{binary}"' in initd and f'cfgfile="{conf}"' in initd
    assert "BIN=$PREFIX/sbin/nginx" in takeover
    bsd = (PQ / "package-bsd.sh").read_text(encoding="utf-8")
    for platform, (binary, conf, reload_cmd) in render.SM_NGINX.items():
        prefix = binary[: -len("/sbin/nginx")]
        assert f"PREFIX={prefix}" in takeover, platform
        assert f"CONF={conf}" in takeover, platform
        if platform in ("freebsd", "netbsd"):
            # The package's prefix and configuration directory, and the rc
            # script it installs, are the ones the server's steps use.
            local = prefix[: -len("/lib/sysmanage-nginx")]
            assert f"LOCAL={local}" in bsd, platform
            assert f"ETC={conf[: -len('/nginx.conf')]}" in bsd, platform
            assert "sysmanage_nginx reload" in reload_cmd, platform
    assert "PREFIX=/usr/lib/sysmanage-nginx" in packager
    # The pid file the build compiles in is the one the services watch.
    assert "PIDFile=/var/lib/sysmanage-nginx/nginx.pid" in unit
    assert 'pidfile="/var/lib/sysmanage-nginx/nginx.pid"' in initd
    assert "STATE=${NGINX_STATE:-/var/lib/sysmanage-nginx}" in (
        PQ / "build-nginx.sh"
    ).read_text(encoding="utf-8")


def test_each_package_serves_the_site_the_server_installs():
    render = _render()
    packager = (PQ / "package-linux.sh").read_text(encoding="utf-8")
    apkbuild = (PQ / "alpine" / "APKBUILD").read_text(encoding="utf-8")
    assert f"SITE={render.PLATFORMS['ubuntu']['CONF_PATH']}" in packager
    assert f"SITE={render.PLATFORMS['centos']['CONF_PATH']}" in packager
    assert render.PLATFORMS["centos"]["CONF_PATH"] == (
        render.PLATFORMS["opensuse"]["CONF_PATH"]
    )
    assert f"s|@SITE@|{render.PLATFORMS['alpine']['CONF_PATH']}|" in apkbuild
    template = (FILES / "nginx.conf.in").read_text(encoding="utf-8")
    assert set(re.findall(r"@[A-Z]+@", template)) == {"@USER@", "@PREFIX@", "@SITE@"}


def test_ports_are_handed_over_and_back_at_the_right_moments():
    packager = (PQ / "package-linux.sh").read_text(encoding="utf-8")
    # deb: take on configure (install and upgrade), give back on remove only
    # (not on an upgrade's prerm).
    assert 'if [ "\\$1" = configure ]; then' in packager
    assert 'if [ "\\$1" = remove ]; then' in packager
    # rpm: give back only when the last copy goes ($1 is 0), not on upgrade.
    assert "if [ \\$1 -eq 0 ]; then $PREFIX/libexec/takeover.sh stop" in packager
    alpine = PQ / "alpine"
    assert "takeover.sh start" in (alpine / "sysmanage-nginx.post-install").read_text()
    assert "takeover.sh start" in (alpine / "sysmanage-nginx.post-upgrade").read_text()
    assert "takeover.sh stop" in (alpine / "sysmanage-nginx.pre-deinstall").read_text()
    # A configuration edit survives upgrades.
    assert (
        "/etc/sysmanage-nginx/nginx.conf /etc/logrotate.d/sysmanage-nginx" in packager
    )
    assert "%config(noreplace) /etc/sysmanage-nginx/nginx.conf" in packager


def test_takeover_never_strands_a_working_nginx():
    takeover = (FILES / "takeover.sh").read_text(encoding="utf-8")
    start = takeover.split("\ndo_start() {", 1)[1].split("\n}\n", 1)[0]
    # Other sites: refuse before touching anything.
    assert start.index("other_sites") < start.index("svc_stop nginx")
    # A configuration that fails its test: leave the system nginx alone.
    assert start.index('"$BIN" -t -q -c "$CONF"') < start.index("svc_stop nginx")
    # A failed start gives the ports back.
    assert "giving the ports back" in start
    # Only what this script disabled is re-enabled on removal.
    stop = takeover.split("\ndo_stop() {", 1)[1].split("\n}\n", 1)[0]
    assert 'if [ -f "$MARK" ]; then' in stop


def test_ci_builds_and_publishes_every_processor():
    workflow = (REPO / ".github" / "workflows" / "build-and-release.yml").read_text(
        encoding="utf-8"
    )
    job = workflow.split("  build-sysmanage-nginx:", 1)[1].split("\n  release:", 1)[0]
    for name in (
        "linux-x86_64",
        "linux-aarch64",
        "linux-riscv64",
        "linux-ppc64le",
        "linux-s390x",
        "alpine-x86_64",
        "alpine-aarch64",
    ):
        assert f"name: {name}" in job, name
    # The oldest C libraries served.
    assert "image: almalinux:8" in job and "image: alpine:3.22" in job
    release_needs = workflow.split("\n  release:", 1)[1].split("steps:", 1)[0]
    needed = {
        name.strip()
        for name in release_needs.split("needs:", 1)[1]
        .split("[", 1)[1]
        .split("]", 1)[0]
        .split(",")
    }
    assert {"build-sysmanage-nginx", "build-sysmanage-nginx-bsd",
            "build-sysmanage-nginx-openbsd"} <= needed  # fmt: skip
    # The BSDs build and package in a VM of the release; NetBSD's file is
    # named like the server's, which the publish step's pattern expects.
    bsd = workflow.split("  build-sysmanage-nginx-bsd:", 1)[1].split("\n  release:", 1)[
        0
    ]
    assert "release: '14.5'" in bsd and "release: '10.1'" in bsd
    assert "package-bsd.sh" in bsd and "suffix: '-netbsd'" in bsd
    assert 'cp "$RF"/sysmanage-*-netbsd*.tgz "repo/server/netbsd/$VERSION/"' in workflow
    assert 'cp "$RF"/sysmanage-*.pkg "repo/server/freebsd/$VERSION/"' in workflow
    assert 'APT_REPO_ARCHES="amd64 arm64 riscv64 ppc64el s390x"' in workflow
    assert "sysmanage-nginx_*.deb" in workflow and "sysmanage-nginx-*.rpm" in workflow


def test_freebsd_package_scripts_never_start_a_daemon():
    """FreeBSD's pkg kills whatever a package script leaves running: a
    sysmanage-nginx started from post-install died as the script ended, and
    so did the system nginx restarted on removal (lab, 2026-12-09).  From a
    package script the switch is made in rc.conf and the command that
    completes it is printed; removal leaves ours serving until then."""
    takeover = (FILES / "takeover.sh").read_text(encoding="utf-8")
    assert (
        '[ "$(uname -s)" = FreeBSD ] && [ "${SYSMANAGE_NGINX_FROM_PKG:-0}" = 1 ]'
        in takeover
    )
    start = takeover.split("\ndo_start() {", 1)[1].split("\n}\n", 1)[0]
    deferred = start.split('if [ "$DEFER" = 1 ]; then', 1)[1].split("\n\tfi\n", 1)[0]
    assert "svc_start" not in deferred and "svc_stop" not in deferred
    assert "service nginx onestop; service $OURS start" in deferred
    stop = takeover.split("\ndo_stop() {", 1)[1].split("\n}\n", 1)[0]
    deferred = stop.split('if [ "$DEFER" = 1 ]; then', 1)[1].split("\n\tfi\n", 1)[0]
    assert "svc_start" not in deferred and "svc_stop" not in deferred
    bsd = (PQ / "package-bsd.sh").read_text(encoding="utf-8")
    assert "SYSMANAGE_NGINX_FROM_PKG=1 $PREFIX/libexec/takeover.sh start" in bsd
    assert "SYSMANAGE_NGINX_FROM_PKG=1 $PREFIX/libexec/takeover.sh stop" in bsd
    server = (REPO / "installer" / "freebsd" / "post-install.sh").read_text()
    # The generated preflight (render_nginx_configs.py) starts it this way.
    assert (
        "SYSMANAGE_NGINX_FROM_PKG=1 '/usr/local/lib/sysmanage-nginx/libexec/takeover.sh' start"
        in server
    )


def _fips_override_function() -> str:
    text = (FILES / "takeover.sh").read_text(encoding="utf-8")
    start = text.index("fips_override() {")
    return text[start : text.index("\n}\n", start) + 3]


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX shell")
@pytest.mark.parametrize(
    "yaml_text, allowed",
    [
        ("security:\n  post_quantum_in_fips: true\n", True),
        ("security:\n  jwt_secret: x\n  post_quantum_in_fips: yes  # ok\n", True),
        ("security:\n  post_quantum_in_fips: 'true'\n", True),
        ("security:\n  post_quantum_in_fips: false\n", False),
        ("security:\n  # post_quantum_in_fips: true\n", False),
        ("server:\n  post_quantum_in_fips: true\n", False),
        ("post_quantum_in_fips: true\n", False),
    ],
)
def test_takeover_reads_the_fips_override_from_sysmanage_yaml(
    tmp_path, yaml_text, allowed
):
    """A FIPS host keeps the system nginx unless sysmanage.yaml allows
    post-quantum anyway (security.post_quantum_in_fips, 2026-12-10)."""
    config = tmp_path / "sysmanage.yaml"
    config.write_text(yaml_text)
    script = _fips_override_function() + "fips_override\n"
    done = subprocess.run(  # nosec B603 B607  # the repository's own script
        ["sh", "-c", script],
        env={"PATH": os.environ["PATH"], "SYSMANAGE_CONFIG": str(config)},
        check=False,
    )
    assert (done.returncode == 0) is allowed


def test_takeover_warns_when_the_fips_override_is_used():
    text = (FILES / "takeover.sh").read_text(encoding="utf-8")
    assert "if fips_mode && fips_override; then" in text
    assert "outside the FIPS boundary" in text


def test_apkbuild_packs_on_every_alpine_processor_ci_builds():
    # abuild skips a processor its arch= does not name and still exits 0
    # (v3.16.1.3: ppc64le, riscv64 and s390x built the tree, then packed
    # nothing).
    workflow = (REPO / ".github" / "workflows" / "build-and-release.yml").read_text(
        encoding="utf-8"
    )
    job = workflow.split("  build-sysmanage-nginx:", 1)[1].split("\n  release:", 1)[0]
    legs = set(re.findall(r"name: alpine-([a-z0-9_]+)", job))
    assert legs, "no alpine-* legs found in build-sysmanage-nginx"
    apkbuild = (PQ / "alpine" / "APKBUILD").read_text(encoding="utf-8")
    arches = set(re.search(r'^arch="([^"]*)"', apkbuild, re.M).group(1).split())
    assert legs <= arches or "all" in arches, legs - arches


def test_the_container_build_gets_every_file_the_recipe_sources():
    """build-nginx.sh sources files beside it.  The container image's
    nginx-build stage copies only what the Dockerfile names and the
    dockerignore lets through, so a sourced file missing from either broke
    the v3.16.1.67 container image ("cannot open .../configure-args.sh").
    The release cache key must hash them too, or a change is never rebuilt.
    """
    recipe = (PQ / "build-nginx.sh").read_text(encoding="utf-8")
    sourced = set(re.findall(r'^\. "\$HERE/([^"]+)"', recipe, re.MULTILINE))
    assert "configure-args.sh" in sourced and "pins" in sourced
    dockerfile = (REPO / "container" / "Dockerfile").read_text(encoding="utf-8")
    ignore = (REPO / "container" / "Dockerfile.dockerignore").read_text(
        encoding="utf-8"
    )
    workflow = (REPO / ".github" / "workflows" / "build-and-release.yml").read_text(
        encoding="utf-8"
    )
    cache_key = next(
        line for line in workflow.splitlines() if "key: sysmanage-nginx-" in line
    )
    for name in sourced:
        path = os.path.normpath(f"installer/nginx-pq/{name}")
        assert path in dockerfile, f"container/Dockerfile does not COPY {path}"
        assert f"!{path}\n" in ignore, f"the dockerignore drops {path}"
        assert f"'{path}'" in cache_key, f"the nginx cache key skips {path}"
