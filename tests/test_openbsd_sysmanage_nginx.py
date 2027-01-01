# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""sysmanage-nginx on OpenBSD (ROADMAP 28.18, decided 2026-12-10).

OpenBSD's own nginx links LibreSSL, whose $ssl_curve is empty for every
group, and chroots its workers to /var/www, where the post-quantum flag is
out of reach: with it the server can neither measure nor enforce
post-quantum key exchange (lab, OpenBSD 8.0, 2026-12-10).  These tests keep
the OpenBSD package, the server's rc script and the takeover agreeing.
"""

import importlib.util
import os
import re
import shutil
import subprocess  # nosec B404  # runs the repository's own shell functions
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
PQ = REPO / "installer" / "nginx-pq"
FILES = PQ / "files"
OPENBSD = REPO / "installer" / "openbsd"
# A POSIX shell with stub tools on PATH: not Windows, whose Git sh never finds
# them (PATH there is ";"-separated; CI windows leg, 2026-12-11).
NEEDS_SH = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("sh") is None,
    reason="needs a POSIX shell",
)


def _render():
    spec = importlib.util.spec_from_file_location(
        "render_nginx_configs", REPO / "scripts" / "render_nginx_configs.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _function(text: str, name: str) -> str:
    start = text.index(f"\n{name}() {{") + 1
    return text[start : text.index("\n}\n", start) + 3]


def _run(script: str, tmp_path: Path, env=None) -> subprocess.CompletedProcess:
    return subprocess.run(  # nosec B603 B607  # the repository's own script
        ["sh", "-c", script],
        env={"PATH": f"{tmp_path}/bin:{os.environ['PATH']}", **(env or {})},
        capture_output=True,
        text=True,
        check=False,
    )


def _fake(tmp_path: Path, name: str, body: str) -> None:
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    tool = bindir / name
    tool.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    tool.chmod(0o755)


def test_paths_agree_across_renderer_package_takeover_and_rc():
    binary, conf, reload_cmd = _render().SM_NGINX["openbsd"]
    assert binary == "/usr/local/lib/sysmanage-nginx/sbin/nginx"
    assert conf == "/etc/sysmanage-nginx/nginx.conf"
    assert reload_cmd == "rcctl reload sysmanage_nginx"
    bsd = (PQ / "package-bsd.sh").read_text(encoding="utf-8")
    block = bsd.split("\tOpenBSD)\n", 1)[1].split(";;", 1)[0]
    assert "LOCAL=/usr/local" in block and "ETC=/etc/sysmanage-nginx" in block
    assert "RCDIR=/etc/rc.d" in block
    rc = (OPENBSD / "files" / "sysmanage.rc").read_text(encoding="utf-8")
    assert f"SM_NGINX_BIN={binary}" in rc
    assert f"SM_NGINX_CONF={conf}" in rc
    takeover = (FILES / "takeover.sh").read_text(encoding="utf-8")
    block = takeover.split("\tOpenBSD)\n", 1)[1].split(";;", 1)[0]
    assert f"CONF={conf}" in block and "OURS=sysmanage_nginx" in block


def test_ours_serves_the_site_file_the_server_package_installs():
    site = _render().PLATFORMS["openbsd"]["CONF_PATH"]
    assert site == "/etc/nginx/conf.d/sysmanage-nginx.conf"
    bsd = (PQ / "package-bsd.sh").read_text(encoding="utf-8")
    assert f"SITE={site}" in bsd.split("\tOpenBSD)\n", 1)[1].split(";;", 1)[0]
    plist = (OPENBSD / "pkg" / "PLIST").read_text(encoding="utf-8")
    assert "share/examples/sysmanage/sysmanage-nginx.conf\n" in plist
    assert f"@sample {site}\n" in plist
    makefile = (OPENBSD / "Makefile").read_text(encoding="utf-8")
    assert "installer/openbsd/sysmanage-nginx.conf" in makefile


def test_the_site_serves_the_frontend_the_package_installs():
    """No chroot: the web UI is served where the package puts it, not from a
    copy under /var/www that nothing installs."""
    conf = (OPENBSD / "sysmanage-nginx.conf").read_text(encoding="utf-8")
    assert "root /usr/local/share/sysmanage/frontend;" in conf
    assert "/var/www/" not in conf
    plist = (OPENBSD / "pkg" / "PLIST").read_text(encoding="utf-8")
    assert "share/sysmanage/frontend/" in plist


def test_the_rc_script_is_openbsd_style():
    rc = (FILES / "sysmanage_nginx.openbsd.rc.in").read_text(encoding="utf-8")
    assert rc.startswith("#!/bin/ksh\n")
    assert 'daemon="@PREFIX@/sbin/nginx"' in rc
    assert 'daemon_flags="-c @CONF@"' in rc
    assert ". /etc/rc.d/rc.subr" in rc and rc.rstrip().endswith("rc_cmd $1")
    assert "rc_stop_signal=QUIT" in rc
    # A broken configuration is refused before the master starts.
    assert "${daemon} ${daemon_flags} -t -q" in _function(rc, "rc_pre")


def test_openbsd_package_hands_the_ports_over_with_plist_commands():
    """OpenBSD packages run no scripts: @exec takes the ports at install,
    @unexec-delete gives them back at removal (not at an update)."""
    bsd = (PQ / "package-bsd.sh").read_text(encoding="utf-8")
    block = bsd.split("\nOpenBSD)\n", 1)[1].split(";;", 1)[0]
    assert '"@unexec-delete env SYSMANAGE_NGINX_FROM_PKG=1 $PREFIX' in block
    assert '"@exec env SYSMANAGE_NGINX_FROM_PKG=1 $PREFIX' in block
    assert '"@rcscript $RCDIR/sysmanage_nginx"' in block
    assert '"@sample $ETC/nginx.conf"' in block
    assert "pkg_create" in block


def test_openbsd_package_never_lists_the_directories_it_fills():
    """pkg_delete printed "Directory not empty" for the state and log
    directories: they are made at install (and by rc_pre) instead, kept at
    removal like any port's logs, and removed by pkg_delete -c."""
    bsd = (PQ / "package-bsd.sh").read_text(encoding="utf-8")
    block = bsd.split("\nOpenBSD)\n", 1)[1].split(";;", 1)[0]
    assert "@sample $STATE" not in block
    assert "@sample /var/log/sysmanage-nginx" not in block
    # made before the takeover's nginx -t, which opens the error log
    made = block.index('"@exec install -d -m 0750 /var/log/sysmanage-nginx"')
    assert made < block.index('"@exec env SYSMANAGE_NGINX_FROM_PKG=1')
    assert '"@exec install -d -m 0755 $STATE"' in block
    assert '"@extraunexec rm -rf $STATE /var/log/sysmanage-nginx"' in block


@NEEDS_SH
@pytest.mark.parametrize(
    "lib, ok",
    [
        ("libc.so.104.0", True),
        ("libpthread.so.28.1", True),
        ("libm.so.10.1", True),
        ("libssl.so.60.2", False),
        ("libcrypto.so.57.2", False),
        ("libz.so.7.2", False),
    ],
)
def test_openbsd_build_links_only_base_libraries(tmp_path, lib, ok):
    build = (PQ / "build-nginx.sh").read_text(encoding="utf-8")
    allowed = build.split("\tOpenBSD)\n", 1)[1].split(";;", 1)[0]
    allowed = allowed.split('ALLOWED="', 1)[1].split('"', 1)[0]
    script = f"ALLOWED='{allowed}'\nset -f\n" + _function(build, "allowed")
    done = _run(script + f"allowed '{lib}'\n", tmp_path)
    assert (done.returncode == 0) is ok


@NEEDS_SH
@pytest.mark.parametrize("installed", [True, False])
def test_the_server_tests_and_reloads_the_nginx_that_serves_it(tmp_path, installed):
    rc = (OPENBSD / "files" / "sysmanage.rc").read_text(encoding="utf-8")
    ours = tmp_path / "sm-nginx"
    if installed:
        ours.write_text('#!/bin/sh\necho "ours $*" >> $LOG\n', encoding="utf-8")
        ours.chmod(0o755)
    log = tmp_path / "log"
    _fake(tmp_path, "nginx", 'echo "system $*" >> $LOG')
    _fake(tmp_path, "rcctl", 'echo "rcctl $*" >> $LOG')
    script = (
        f"SM_NGINX_BIN={ours}\nSM_NGINX_CONF=/c\n"
        + _function(rc, "sysmanage_nginx_test")
        + _function(rc, "sysmanage_nginx_reload").replace("local _svc", "_svc")
        + "sysmanage_nginx_test && sysmanage_nginx_reload\n"
    )
    done = _run(script, tmp_path, {"LOG": str(log)})
    assert done.returncode == 0, done.stderr
    calls = log.read_text(encoding="utf-8").splitlines()
    if installed:
        assert calls == [
            "ours -t -q -c /c",
            "rcctl check sysmanage_nginx",
            "rcctl reload sysmanage_nginx",
        ]
    else:
        assert calls == ["system -t", "rcctl check nginx", "rcctl reload nginx"]


def test_the_server_finishes_a_takeover_once_its_certificate_is_there():
    rc = (OPENBSD / "files" / "sysmanage.rc").read_text(encoding="utf-8")
    write = _function(rc, "sysmanage_pq_write")
    assert "${SM_NGINX_TAKEOVER} start || true" in write
    assert "[ -f /etc/sysmanage/tls/server.crt ]" in write
    assert "SM_NGINX_TAKEOVER=/usr/local/lib/sysmanage-nginx/libexec/takeover.sh" in rc


def test_the_flag_directory_is_reachable_by_nginx_workers():
    """`-f` on the flag needs search permission on every directory above it:
    0750 root kept www out, so the flag was never seen."""
    rc = (OPENBSD / "files" / "sysmanage.rc").read_text(encoding="utf-8")
    pre = _function(rc, "rc_pre")
    assert "install -d -m 0751 ${SYSMANAGE_DB_DIR}" in pre
    assert "install -d -m 0750 ${SYSMANAGE_DB_DIR}" not in pre
    assert "export SYSMANAGE_DB_DIR=/var/db/sysmanage\n" in rc
    flag = _render().pq_flag("openbsd")
    assert flag == "/var/db/sysmanage/tls/post-quantum-required"


@NEEDS_SH
@pytest.mark.parametrize(
    "dump, system_on, safe",
    [
        # The system nginx reads the file ours serves: safe.
        ("# configuration file /etc/nginx/conf.d/sysmanage-nginx.conf:\n", True, True),
        # An older server's hand-copied site elsewhere: taking over would
        # serve the package's file instead and drop the administrator's edits.
        ("# configuration file /etc/nginx/sysmanage-nginx.conf:\n", True, False),
        # The system nginx serves no SysManage site: nothing to lose.
        ("# configuration file /etc/nginx/nginx.conf:\n", True, True),
        # The system nginx is off: nothing to lose.
        ("# configuration file /etc/nginx/sysmanage-nginx.conf:\n", False, True),
    ],
)
def test_takeover_keeps_an_older_servers_hand_copied_site(
    tmp_path, dump, system_on, safe
):
    takeover = (FILES / "takeover.sh").read_text(encoding="utf-8")
    (tmp_path / "dump").write_text(dump, encoding="utf-8")
    _fake(tmp_path, "nginx", f"cat {tmp_path}/dump")
    on = "true" if system_on else "false"
    script = (
        "SITE=/etc/nginx/conf.d/sysmanage-nginx.conf\n"
        f"svc_enabled() {{ {on}; }}\nsvc_active() {{ {on}; }}\n"
        + _function(takeover, "serves_our_site")
        + "serves_our_site\n"
    )
    assert (_run(script, tmp_path).returncode == 0) is safe


def test_takeover_checks_the_site_before_touching_the_system_nginx():
    takeover = (FILES / "takeover.sh").read_text(encoding="utf-8")
    start = takeover.split("\ndo_start() {", 1)[1].split("\n}\n", 1)[0]
    assert start.index("serves_our_site") < start.index("svc_stop nginx")
    # Elsewhere the check is a no-op.
    assert "\nSITE=\n" in takeover


def test_ci_builds_one_package_per_openbsd_release():
    workflow = (REPO / ".github" / "workflows" / "build-and-release.yml").read_text(
        encoding="utf-8"
    )
    job = workflow.split("  build-sysmanage-nginx-openbsd:", 1)[1].split(
        "\n  release:", 1
    )[0]
    assert "openbsd-version: ['7.9', '8.0']" in job
    assert "vmactions/openbsd-vm@" in job
    assert "build-nginx.sh" in job and "package-bsd.sh" in job
    assert "sysmanage-nginx-$VERSION-openbsd$NODOT.tgz" in job
    # The publish step's pattern carries it beside the server's packages.
    assert (
        'cp "$RF"/sysmanage-*-openbsd*.tgz "repo/server/openbsd/packages/' in workflow
    )


def test_release_publishes_each_openbsd_package_under_its_declared_name():
    """pkg_add refuses a file whose name is not its +CONTENTS @name, so the
    flat -openbsd80.tgz copies never installed as downloaded.  The release
    also publishes packages/<v>/<release>/<declared name>.tgz (+ .sha256),
    and stops if a package declares anything else (the agent's layout)."""
    workflow = (REPO / ".github" / "workflows" / "build-and-release.yml").read_text(
        encoding="utf-8"
    )
    step = workflow.split("  release:", 1)[1]
    loop = step.split(
        'for PKG in "$RF"/sysmanage-"$VERSION"-openbsd*.tgz "$RF"/sysmanage-nginx-"$VERSION"-openbsd*.tgz; do',
        1,
    )[1].split("\n          done\n", 1)[0]
    assert 'WANT="sysmanage-nginx-$VERSION"' in loop
    assert 'WANT="sysmanage-${VERSION}p0"' in loop
    assert 'line.startswith("@name ")' in loop
    assert 'if [ "$NAME" != "$WANT" ]; then' in loop and "exit 1" in loop
    assert 'DIR="repo/server/openbsd/packages/$VERSION/$REL$ARCH"' in loop
    assert 'cp "$PKG" "$DIR/$NAME.tgz"' in loop
    assert 'sha256sum "$NAME.tgz" > "$NAME.tgz.sha256"' in loop


@pytest.mark.parametrize(
    "name, folder",
    [
        ("sysmanage-9.9.9.9-openbsd80.tgz", "8.0"),
        ("sysmanage-9.9.9.9-openbsd79.tgz", "7.9"),
        ("sysmanage-9.9.9.9-openbsd80-arm64.tgz", "8.0/arm64"),
        ("sysmanage-9.9.9.9-openbsd79-riscv64.tgz", "7.9/riscv64"),
        ("sysmanage-nginx-9.9.9.9-openbsd80.tgz", "8.0"),
    ],
)
def test_each_processor_goes_to_its_own_release_folder(name, folder):
    """28.25: -openbsd80-arm64.tgz lands in packages/<v>/8.0/arm64/, as
    OpenBSD's own mirrors lay processors out; amd64 stays in 8.0/."""
    import shutil
    import subprocess  # nosec B404 - runs the workflow's own shell lines

    workflow = (REPO / ".github" / "workflows" / "build-and-release.yml").read_text(
        encoding="utf-8"
    )
    loop = workflow.split("  release:", 1)[1].split(
        'for PKG in "$RF"/sysmanage-"$VERSION"-openbsd*.tgz "$RF"/sysmanage-nginx-"$VERSION"-openbsd*.tgz; do',
        1,
    )[1]
    lines = loop.split('            REL="', 1)[0].split("\n")[2:]
    script = "\n".join(line.strip() for line in lines)
    script += '\nREL="${NODOT%?}.${NODOT#"${NODOT%?}"}"\necho "$REL$ARCH"\n'
    out = subprocess.run(  # nosec B603 - fixed argv, no shell=True
        [shutil.which("sh") or "/bin/sh", "-c", script],
        env={"PKG": f"/rf/{name}"},
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert out == folder


@pytest.mark.parametrize(
    "script",
    [
        FILES / "takeover.sh",
        FILES / "sysmanage_nginx.openbsd.rc.in",
        OPENBSD / "files" / "sysmanage.rc",
    ],
    ids=lambda p: p.name,
)
def test_no_function_is_named_after_a_ksh_alias(script):
    """OpenBSD's sh is ksh, whose built-in aliases expand where a function is
    defined: `stop() {` became `kill -STOP() {`, a syntax error that broke
    the package's takeover (lab, OpenBSD 8.0, 2026-12-10)."""
    aliases = {
        "autoload", "functions", "hash", "history", "integer",
        "login", "nohup", "r", "stop", "suspend", "type",
    }  # fmt: skip
    text = script.read_text(encoding="utf-8")
    defined = set(re.findall(r"^([A-Za-z_][A-Za-z0-9_]*)\(\) \{", text, re.M))
    assert not defined & aliases
