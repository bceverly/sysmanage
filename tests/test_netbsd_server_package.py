# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The NetBSD server package is one pkg_add accepts and that works once
installed (installer/netbsd/make_package.py).

The Makefile recipe it replaced sorted +CONTENTS and gave it no @name or
@cwd, its +INSTALL read $STAGE (pkg_add passes the stage as $2) so no step
ran, and it pip-installed the requirements on the target -- the agent
package's defects of 2026-11-30.  Since ROADMAP 28.18 it carries its own
Python (OpenSSL 3.5) and depends on no pkgsrc Python packages."""

import importlib.util
import io
import tarfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "server_make_package", REPO / "installer" / "netbsd" / "make_package.py"
)
mp = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mp)

PRIVATE = "usr/pkg/lib/sysmanage/python"
OS_PACKAGES = b"postgresql18-client databases/postgresql18-client\njpeg graphics/jpeg\n"


def _runtime(tmp_path, extra=(), os_packages=True):
    """A stand-in for a build-runtime.sh archive (rooted at /, no slash)."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    archive = tmp_path / "runtime.tar.gz"
    members = [(f"{PRIVATE}/bin/python3.12", b"\x7fELF"), *extra]
    if os_packages:
        members.append((f"{PRIVATE}/SYSMANAGE-OS-PACKAGES", OS_PACKAGES))
    with tarfile.open(archive, "w:gz") as tar:
        for name in (PRIVATE, f"{PRIVATE}/bin"):
            info = tarfile.TarInfo(name)
            info.type, info.mode = tarfile.DIRTYPE, 0o755
            tar.addfile(info)
        for name, body in members:
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(body), 0o755
            tar.addfile(info, io.BytesIO(body))
    return archive


@pytest.fixture(name="repo")
def _repo(tmp_path, monkeypatch):
    """A small stand-in for the source tree (the real one has no built
    frontend in a test run); the package's own installer files are real."""
    fake = tmp_path / "repo"
    for rel in (
        "backend/main.py",
        "alembic/env.py",
        "config/x.yaml",
        "scripts/sysmanage_migrate.py",
        "scripts/sysmanage-migrate",
        "frontend/dist/index.html",
        "frontend/public/favicon.ico",
        "alembic.ini",
        "requirements.txt",
        "installer/openbao/openbao.hcl",
        "canary/service/netbsd-sysmanage_canary.rc",
        "canary/sysmanage-canary.yaml.example",
        "canary/sysmanage_canary/__init__.py",
        "canary/bin/sysmanage-canary",
        "installer/restart-helper/sysmanage-restart-helper.sh",
        "backend/__pycache__/main.cpython-312.pyc",
    ):
        (fake / rel).parent.mkdir(parents=True, exist_ok=True)
        (fake / rel).write_text("x\n")
    monkeypatch.setattr(mp, "REPO", fake)
    return fake


def _build(tmp_path):
    target = mp.build("9.9.9.9", tmp_path / "out", _runtime(tmp_path))
    with tarfile.open(target) as tar:
        names = tar.getnames()
        plist = tar.extractfile("+CONTENTS").read().decode().splitlines()
    return names, plist


def test_metadata_comes_first_and_files_follow_the_plist(tmp_path, repo):
    assert repo
    names, plist = _build(tmp_path)
    assert names[:5] == list(mp.METADATA)
    assert names[5:] == [line for line in plist if not line.startswith("@")]


def test_plist_header_and_dependencies(tmp_path, repo):
    assert repo
    _names, plist = _build(tmp_path)
    assert plist[0] == "@name sysmanage-9.9.9.9"
    cwd = plist.index("@cwd /usr/pkg")
    depends = plist[1:cwd]
    # The libraries the runtime links, and nginx; no pkgsrc Python.
    assert depends == [
        "@pkgdep postgresql18-client-[0-9]*",
        "@pkgdep jpeg-[0-9]*",
        "@pkgdep nginx-[0-9]*",
    ]


@pytest.mark.parametrize(
    "machine_arch,nginx",
    [
        ("x86_64", "@pkgdep nginx-[0-9]*"),
        ("aarch64", "@pkgdep nginx-[0-9]*"),
        # 2026-12-22: no checksum list for pkgsrc's riscv64 binaries, so the
        # air-gap media carry the cross-built sysmanage-nginx instead.
        ("riscv64", "@pkgdep {nginx,sysmanage-nginx}-[0-9]*"),
    ],
)
def test_nginx_dependency_per_processor(tmp_path, repo, machine_arch, nginx):
    assert repo
    target = mp.build(
        "9.9.9.9", tmp_path / "out", _runtime(tmp_path), machine_arch, "11.0"
    )
    with tarfile.open(target) as tar:
        plist = tar.extractfile("+CONTENTS").read().decode().splitlines()
    assert nginx in plist
    assert len([line for line in plist if "nginx" in line and "@pkgdep" in line]) == 1


def test_the_payload(tmp_path, repo):
    assert repo
    _names, plist = _build(tmp_path)
    for path in (
        "lib/sysmanage/python/bin/python3.12",
        "lib/sysmanage/backend/main.py",
        "lib/sysmanage/frontend/dist/index.html",
        "lib/sysmanage/scripts/sysmanage_migrate.py",
        "bin/sysmanage-migrate",
        "bin/sysmanage-canary",
        "sbin/sysmanage-restart-helper",
        "lib/sysmanage-canary/sysmanage_canary/__init__.py",
        "share/examples/rc.d/sysmanage",
        "share/examples/rc.d/openbao",
        "share/examples/rc.d/sysmanage_canary",
        "etc/sysmanage/sysmanage.yaml.example",
        "etc/openbao/openbao.hcl",
    ):
        assert path in plist, path
    assert not [line for line in plist if "__pycache__" in line]


def test_a_runtime_reaching_outside_its_directory_is_refused(tmp_path, repo):
    assert repo
    for i, name in enumerate(("usr/pkg/etc/evil", f"{PRIVATE}/../../../etc/evil")):
        bad = _runtime(tmp_path / str(i), extra=((name, b"x"),))
        with pytest.raises(ValueError, match="outside"):
            mp.build("9.9.9.9", tmp_path / "out", bad)


def test_a_runtime_without_its_os_package_list_is_refused(tmp_path, repo):
    assert repo
    with pytest.raises(ValueError, match="SYSMANAGE-OS-PACKAGES"):
        mp.build("9.9.9.9", tmp_path / "out", _runtime(tmp_path, os_packages=False))


def test_install_script_reads_the_stage_and_downloads_nothing():
    netbsd = REPO / "installer" / "netbsd"
    script = (netbsd / "+INSTALL").read_text(encoding="utf-8")
    assert "STAGE=${STAGE:-$2}" in script
    assert "pip install" not in script
    assert '"$RUNTIME_HOME/python3.12" -m venv --system-site-packages' in script
    # A .venv an older package made on pkgsrc's Python is made again.
    assert "home = $RUNTIME_HOME" in script
    # The service account reads the config it creates.
    assert "chown root:sysmanage /usr/pkg/etc/sysmanage/config.yaml" in script
    rc = (netbsd / "sysmanage.rc").read_text(encoding="utf-8")
    assert "pip install" not in rc and "-m alembic" not in rc
    assert "/usr/pkg/lib/sysmanage/python/bin/python3.12 -m venv" in rc
    # The server finds the config the package writes.
    assert 'export SYSMANAGE_CONFIG="${sysmanage_config}"' in rc


def test_openbao_logs_where_openbao_may_write():
    """OpenBAO runs as openbao: a log in /var/log itself could not be
    created, and OpenBAO never started (lab, NetBSD 10.1, 2026-12-09)."""
    rc = (REPO / "installer" / "netbsd" / "openbao.rc").read_text(encoding="utf-8")
    assert 'logfile="/var/log/openbao/openbao.log"' in rc
    assert ">> /var/log/openbao.log" not in rc
    assert "-o openbao -g openbao" in rc and "/var/log/openbao\n" in rc


def test_upgrade_refreshes_an_installed_rc_script():
    """pkg_add -u leaves /etc/rc.d alone; the old sysmanage rc logged into
    the now read-only tree (lab, NetBSD 10.1, 2026-12-09)."""
    script = (REPO / "installer" / "netbsd" / "+INSTALL").read_text(encoding="utf-8")
    assert "for rc in sysmanage sysmanage_canary; do" in script
    assert 'cp "/usr/pkg/share/examples/rc.d/$rc" "/etc/rc.d/$rc"' in script


def test_nginx_serves_the_console_from_where_the_package_puts_it():
    """The NetBSD site pointed at /opt/sysmanage/frontend/dist, a Linux
    path, while the package installs the console under its prefix: every
    console page was a 404 (found 2026-12-09)."""
    spec = importlib.util.spec_from_file_location(
        "render_nginx_configs", REPO / "scripts" / "render_nginx_configs.py"
    )
    render = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(render)
    maker = (REPO / "installer" / "netbsd" / "make_package.py").read_text()
    assert 'lib / "frontend" / "dist"' in maker
    assert 'PREFIX = "/usr/pkg"' in maker
    root = render.PLATFORMS["netbsd"]["FRONTEND_ROOT"]
    assert root == "/usr/pkg/lib/sysmanage/frontend/dist"
    site = (REPO / "installer" / "netbsd" / "sysmanage-nginx.conf").read_text()
    assert f"root {root};" in site


def test_another_processor_records_its_machine_arch(tmp_path, repo):
    """28.25: +BUILD_INFO names the processor and release the runtime was
    built on, or pkg_add warns the package is for another platform."""
    assert repo
    target = mp.build(
        "9.9.9.9",
        tmp_path / "out",
        _runtime(tmp_path),
        machine_arch="aarch64",
        os_version="11.0",
    )
    with tarfile.open(target) as tar:
        info = tar.extractfile("+BUILD_INFO").read().decode()
    values = dict(line.split("=", 1) for line in info.splitlines() if "=" in line)
    assert values["MACHINE_ARCH"] == "aarch64"
    assert values["OS_VERSION"] == "11.0"
    assert values["OPSYS"] == "NetBSD"


def test_the_default_build_info_is_the_checked_in_one():
    info = mp.build_info().decode()
    assert "MACHINE_ARCH=x86_64" in info.splitlines()


def test_an_unknown_machine_arch_is_refused():
    with pytest.raises(ValueError):
        mp.build_info(machine_arch="evbarm")
