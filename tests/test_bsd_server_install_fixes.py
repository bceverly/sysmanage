# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Rough edges of the BSD server packages found in the air-gap lab
(2026-12-22), kept fixed:

* NetBSD: the install message told every operator to `pkgin install
  postgresql18-server`, also when the installation media had already
  installed it with no network for pkgin to use;
* NetBSD: the site went to /usr/pkg/etc/nginx/conf.d, which did not exist
  and which pkgsrc's nginx.conf never includes, so nginx served its stock
  page;
* NetBSD: `/etc/rc.d/openbao status` said "not running" when bao came from
  the media (/usr/local/bin) while the rc script looked for /usr/pkg/bin/bao;
* OpenBSD: no sysmanage-migrate, and the README said `alembic upgrade head`,
  which finds neither the bundled modules nor the tenant databases.
"""

import os
import shutil
import stat
import subprocess  # nosec B404  # runs the repository's own shell code
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
NETBSD = REPO / "installer" / "netbsd"
OPENBSD = REPO / "installer" / "openbsd"
MIGRATE = REPO / "scripts" / "sysmanage-migrate"

NEEDS_SH = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("sh") is None,
    reason="needs a POSIX shell",
)

STOCK_NGINX_CONF = """worker_processes  1;

events {
    worker_connections  1024;
}

http {
    include       mime.types;
    default_type  application/octet-stream;

    server {
        listen       80;
        server_name  localhost;
    }
}
"""


def _block(name: str) -> str:
    """The lines of +INSTALL between ``# BEGIN name`` and ``# END name``."""
    text = (NETBSD / "+INSTALL").read_text(encoding="utf-8")
    start = text.index(f"# BEGIN {name}")
    end = text.index(f"# END {name}", start)
    return text[start:end]


def _sh(script: str, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(  # nosec B603 B607  # the repository's own script
        ["sh", "-c", script],
        env={"PATH": os.environ["PATH"], **env},
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture(name="nginx")
def _nginx(tmp_path):
    """A pkgsrc-like nginx etc directory (no conf.d) and the package's site."""
    etc = tmp_path / "etc" / "nginx"
    etc.mkdir(parents=True)
    (etc / "nginx.conf").write_text(STOCK_NGINX_CONF, encoding="utf-8")
    (etc / "nginx.conf").chmod(0o640)
    src = tmp_path / "examples" / "sysmanage-nginx.conf"
    src.parent.mkdir()
    src.write_text("server { listen 80; }\n", encoding="utf-8")
    env = {
        "SM_NGINX_ETC": str(etc),
        "SM_SITE_SRC": str(src),
        "SM_SITE_SEEN": str(tmp_path / "sysmanage" / "nginx" / "site.conf"),
    }
    return etc, src, env


def _run_site(env: dict) -> subprocess.CompletedProcess:
    return _sh(_block("NGINX SITE"), env)


@NEEDS_SH
def test_a_fresh_install_creates_conf_d_and_includes_the_site(nginx):
    etc, src, env = nginx
    result = _run_site(env)
    assert result.returncode == 0, result.stderr
    site = etc / "conf.d" / "sysmanage-nginx.conf"
    assert site.read_text(encoding="utf-8") == src.read_text(encoding="utf-8")
    conf = (etc / "nginx.conf").read_text(encoding="utf-8").splitlines()
    # First in the http block, so its servers are the defaults for 80/443.
    assert conf[conf.index("http {") + 1] == f"    include {site};"
    assert (etc / "nginx.conf.before-sysmanage").read_text(
        encoding="utf-8"
    ) == STOCK_NGINX_CONF
    # Rewritten in place: the administrator's mode is kept.
    assert stat.S_IMODE((etc / "nginx.conf").stat().st_mode) == 0o640
    assert "now includes" in result.stdout


@NEEDS_SH
def test_running_it_again_adds_nothing(nginx):
    etc, _src, env = nginx
    _run_site(env)
    first = (etc / "nginx.conf").read_text(encoding="utf-8")
    result = _run_site(env)
    assert result.returncode == 0, result.stderr
    assert (etc / "nginx.conf").read_text(encoding="utf-8") == first
    assert first.count("sysmanage-nginx.conf;") == 1
    assert result.stdout == ""


@NEEDS_SH
def test_an_nginx_conf_that_already_names_the_site_is_left_alone(nginx):
    etc, _src, env = nginx
    own = STOCK_NGINX_CONF.replace(
        "http {\n", "http {\n    include /elsewhere/sysmanage-nginx.conf;\n"
    )
    (etc / "nginx.conf").write_text(own, encoding="utf-8")
    _run_site(env)
    assert (etc / "nginx.conf").read_text(encoding="utf-8") == own
    assert not (etc / "nginx.conf.before-sysmanage").exists()


@NEEDS_SH
def test_an_nginx_conf_without_an_http_block_is_not_changed(nginx):
    etc, _src, env = nginx
    (etc / "nginx.conf").write_text("events {}\n", encoding="utf-8")
    result = _run_site(env)
    assert (etc / "nginx.conf").read_text(encoding="utf-8") == "events {}\n"
    assert "No http block" in result.stdout
    assert not (etc / "nginx.conf.sysmanage-new").exists()


@NEEDS_SH
def test_an_upgrade_replaces_an_unchanged_site(nginx):
    etc, src, env = nginx
    _run_site(env)
    src.write_text("server { listen 80; } # new release\n", encoding="utf-8")
    _run_site(env)
    site = etc / "conf.d" / "sysmanage-nginx.conf"
    assert "new release" in site.read_text(encoding="utf-8")
    assert not Path(f"{site}.new").exists()


@NEEDS_SH
def test_an_upgrade_keeps_a_site_the_administrator_changed(nginx):
    etc, src, env = nginx
    _run_site(env)
    site = etc / "conf.d" / "sysmanage-nginx.conf"
    site.write_text("server { listen 80; } # mine\n", encoding="utf-8")
    src.write_text("server { listen 80; } # new release\n", encoding="utf-8")
    result = _run_site(env)
    assert "mine" in site.read_text(encoding="utf-8")
    assert "new release" in Path(f"{site}.new").read_text(encoding="utf-8")
    assert "was changed here" in result.stdout


def test_the_site_block_runs_before_the_nginx_preflight():
    """The preflight tests and reloads nginx: the include must be there."""
    text = (NETBSD / "+INSTALL").read_text(encoding="utf-8")
    assert text.index("# END NGINX SITE") < text.index(
        "# BEGIN GENERATED TLS PREFLIGHT"
    )
    assert "cp /usr/pkg/share/examples/sysmanage/sysmanage-nginx.conf" not in text


@NEEDS_SH
@pytest.mark.parametrize(
    "installed, expected",
    [
        (
            "postgresql18-server-18.7",
            "(postgresql18-server-18.7 is already installed.)",
        ),
        (
            "sysmanage-postgresql18-server-18.7",
            "(sysmanage-postgresql18-server-18.7 is already installed.)",
        ),
        ("", "pkgin install postgresql18-server"),
    ],
)
def test_the_postgresql_hint_matches_what_is_installed(tmp_path, installed, expected):
    # The fake answers a pattern only for a package of its own kind: the
    # cross-built stand-in (sysmanage-...) or pkgsrc's.
    fake = tmp_path / "pkg_info"
    fake.write_text(
        "#!/bin/sh\n"
        f"case '{installed}' in sysmanage-*) ours=1 ;; '') exit 1 ;; *) ours=0 ;; esac\n"
        'case "$2" in sysmanage-*) want=1 ;; *) want=0 ;; esac\n'
        f'[ "$ours" = "$want" ] && echo \'{installed}\'\n',
        encoding="utf-8",
    )
    fake.chmod(0o755)
    result = _sh(_block("PG SERVER HINT"), {"SM_PKG_INFO": str(fake)})
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == expected


def test_openbao_status_looks_for_the_binary_that_was_started():
    """The binary is chosen once, at the top, for start, status and stop."""
    rc = (NETBSD / "openbao.rc").read_text(encoding="utf-8")
    top, start = rc.split("openbao_start()", 1)
    assert 'command="/usr/pkg/bin/bao"' in top
    assert 'command="/usr/local/bin/bao"' in top
    assert "command=" not in start.split("openbao_stop()", 1)[0]
    # One pid, bao's own (the su that started it matches 'bao server' too).
    assert 'pgrep -f "^$command server"' in rc
    assert "pgrep -f 'bao server'" not in rc


@NEEDS_SH
def test_openbao_rc_picks_local_bin_only_when_pkg_bin_is_missing(tmp_path):
    rc = (NETBSD / "openbao.rc").read_text(encoding="utf-8")
    line = next(x for x in rc.splitlines() if x.startswith('[ -x "$command" ] ||'))
    script = f'command=/nonexistent/bao\n{line}\necho "$command"\n'
    # /usr/local/bin/bao is very unlikely on a test host: then it stays.
    result = _sh(script, {})
    expected = (
        "/usr/local/bin/bao"
        if os.access("/usr/local/bin/bao", os.X_OK)
        else "/nonexistent/bao"
    )
    assert result.stdout.strip() == expected


# --------------------------------------------------------------------------
# sysmanage-migrate
# --------------------------------------------------------------------------


def _echo_python(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        '#!/bin/sh\necho "cwd=$(pwd)"\necho "config=$SYSMANAGE_CONFIG"\n'
        'echo "pythonpath=${PYTHONPATH:-}"\necho "args=$*"\n',
        encoding="utf-8",
    )
    path.chmod(0o755)


def _migrate(env: dict, *args) -> subprocess.CompletedProcess:
    me = subprocess.run(  # nosec B603 B607  # id(1)
        ["id", "-un"], capture_output=True, text=True, check=True
    ).stdout.strip()
    return subprocess.run(  # nosec B603  # the repository's own script
        ["sh", str(MIGRATE), *args],
        env={"PATH": os.environ["PATH"], "SYSMANAGE_USER": me, **env},
        capture_output=True,
        text=True,
        check=False,
    )


@NEEDS_SH
def test_migrate_runs_openbsds_bundle_with_its_pythonpath(tmp_path):
    home = tmp_path / "libexec" / "sysmanage"
    (home / "pip-packages").mkdir(parents=True)
    python = tmp_path / "bin" / "python3"
    _echo_python(python)
    config = tmp_path / "sysmanage.yaml"
    config.write_text("x: 1\n", encoding="utf-8")
    result = _migrate(
        {
            "SYSMANAGE_HOME": str(home),
            "SYSMANAGE_PYTHON": str(python),
            "SYSMANAGE_CONFIG": str(config),
        },
        "--status",
    )
    assert result.returncode == 0, result.stderr
    out = dict(line.split("=", 1) for line in result.stdout.splitlines())
    assert out["cwd"] == str(home)
    assert out["config"] == str(config)
    assert out["pythonpath"] == f"{home}:{home}/pip-packages"
    assert out["args"] == f"{home}/scripts/sysmanage_migrate.py --status"


@NEEDS_SH
def test_migrate_prefers_a_venv_and_sets_no_pythonpath(tmp_path):
    home = tmp_path / "lib" / "sysmanage"
    (home / "pip-packages").mkdir(parents=True)
    _echo_python(home / ".venv" / "bin" / "python")
    result = _migrate({"SYSMANAGE_HOME": str(home), "SYSMANAGE_CONFIG": "/c.yaml"})
    assert result.returncode == 0, result.stderr
    assert "pythonpath=\n" in result.stdout
    assert f"args={home}/scripts/sysmanage_migrate.py" in result.stdout


def test_migrate_on_openbsd_runs_as_root_like_its_server():
    text = MIGRATE.read_text(encoding="utf-8")
    assert "/usr/local/libexec/sysmanage" in text
    assert 'SERVICE_USER="${SYSMANAGE_USER:-root}"' in text
    # Never run with a found install's path left unset: nothing found, stop.
    assert "no SysManage install found" in text
    rc = (OPENBSD / "files" / "sysmanage.rc").read_text(encoding="utf-8")
    assert "daemon_user" not in rc


def test_the_openbsd_package_ships_sysmanage_migrate():
    makefile = (OPENBSD / "Makefile").read_text(encoding="utf-8")
    assert "${WRKSRC}/scripts/sysmanage-migrate" in makefile
    assert "${PREFIX}/bin/sysmanage-migrate" in makefile
    plist = (OPENBSD / "pkg" / "PLIST").read_text(encoding="utf-8")
    assert "\nbin/sysmanage-migrate\n" in plist
    build = (REPO / "installer" / "bsd-lab" / "openbsd-package.sh").read_text(
        encoding="utf-8"
    )
    assert "bin/sysmanage-migrate" in build


def test_openbsd_instructions_name_sysmanage_migrate():
    readme = (OPENBSD / "README.md").read_text(encoding="utf-8")
    assert "doas sysmanage-migrate" in readme
    assert "doas python3 -m alembic upgrade head" not in readme
    rc = (OPENBSD / "files" / "sysmanage.rc").read_text(encoding="utf-8")
    assert "doas sysmanage-migrate" in rc
    assert "python3 scripts/sysmanage_migrate.py" not in rc
    notes = (REPO / ".github" / "workflows" / "build-and-release.yml").read_text(
        encoding="utf-8"
    )
    assert "doas sysmanage-migrate" in notes
    assert "doas env PYTHONPATH=/usr/local/libexec/sysmanage" not in notes
    assert "/usr/pkg/etc/nginx/sites-enabled/" not in notes
