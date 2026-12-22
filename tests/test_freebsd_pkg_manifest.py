# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The FreeBSD server package lists every file and installable dependencies.

Until 2026-11-05 the package had no ``files`` section (so ``pkg`` installed
nothing), depended on ``py311-*`` packages FreeBSD no longer builds, and its
nginx config carried the port's literal ``%%PREFIX%%`` tokens (found by
installing it on a fresh FreeBSD 14.5 VM).  Since ROADMAP 28.18 it carries
its own Python (OpenSSL 3.5) where the release's own cannot do post-quantum
key exchange (FreeBSD 14), and depends on the release's python312 and the
port's py312-* modules where it can (FreeBSD 15).
"""

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "installer" / "freebsd" / "build_pkg_manifest.py"
RUNTIME = "usr/local/lib/sysmanage/python/bin/python3.12"

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="POSIX file modes; the package is built on Linux"
)


def _load():
    spec = importlib.util.spec_from_file_location("build_pkg_manifest", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _stage(root: Path) -> Path:
    lib = root / "usr/local/lib/sysmanage/backend"
    lib.mkdir(parents=True)
    (lib / "main.py").write_text("print('server')\n")
    rc = root / "usr/local/etc/rc.d/sysmanage"
    rc.parent.mkdir(parents=True)
    rc.write_text("#!/bin/sh\n")
    rc.chmod(0o775)
    hcl = root / "usr/local/etc/openbao/openbao.hcl"
    hcl.parent.mkdir(parents=True)
    hcl.write_text("storage {}\n")
    python = root / RUNTIME
    python.parent.mkdir(parents=True)
    python.write_text("ELF\n")
    python.chmod(0o755)
    (python.parent.parent / "SYSMANAGE-OS-PACKAGES").write_text(
        "postgresql18-client databases/postgresql18-client\n"
        "jpeg-turbo graphics/jpeg-turbo\n"
    )
    return root


def _build(tmp_path, monkeypatch) -> dict:
    staging = _stage(tmp_path / "staging")
    monkeypatch.setattr(sys, "argv", ["x", str(staging), "3.12.1.99"])
    assert _load().main() == 0
    return json.loads((staging / "+MANIFEST").read_text())


def test_every_file_is_listed_with_its_checksum_and_mode(tmp_path, monkeypatch):
    files = _build(tmp_path, monkeypatch)["files"]
    main = "/usr/local/lib/sysmanage/backend/main.py"
    assert set(files) == {
        main,
        "/usr/local/etc/rc.d/sysmanage",
        "/usr/local/etc/openbao/openbao.hcl",
        "/" + RUNTIME,
        "/usr/local/lib/sysmanage/python/SYSMANAGE-OS-PACKAGES",
    }
    staged = tmp_path / "staging" / main.lstrip("/")
    assert files[main]["sum"] == f"1${hashlib.sha256(staged.read_bytes()).hexdigest()}"
    assert files[main]["perm"] == "0644"
    assert files["/usr/local/etc/rc.d/sysmanage"]["perm"] == "0755"
    assert files["/usr/local/etc/openbao/openbao.hcl"]["perm"] == "0640"
    # The archive carries the staged modes, so they must match the manifest.
    rc = tmp_path / "staging/usr/local/etc/rc.d/sysmanage"
    assert oct(rc.stat().st_mode & 0o777) == "0o755"


def test_no_freebsd_python_only_the_runtimes_libraries_and_nginx(tmp_path, monkeypatch):
    deps = _build(tmp_path, monkeypatch)["deps"]
    assert not [name for name in deps if name.startswith(("py3", "python3"))]
    assert deps["postgresql18-client"]["origin"] == "databases/postgresql18-client"
    assert deps["jpeg-turbo"]["origin"] == "graphics/jpeg-turbo"
    assert deps["nginx"]["origin"] == "www/nginx"
    # Origins are plain category/port, without the port's @flavor suffix.
    assert not [d for d in deps.values() if "@" in d["origin"]]


def test_post_install_compiles_nothing_and_starts_no_daemon(tmp_path, monkeypatch):
    script = _build(tmp_path, monkeypatch)["scripts"]["post-install"]
    assert "pip install" not in script and "python3.11" not in script
    assert "--system-site-packages" in script
    # The venv is made on the package's own Python, and one an older
    # package made on FreeBSD's python3.12 is made again.
    assert '"$RUNTIME_HOME/python3.12" -m venv' in script
    assert "home = $RUNTIME_HOME" in script
    # pkg reaps processes a package script leaves running.
    assert "service openbao start >" not in script
    assert "service sysmanage_openbao start >" not in script


def test_an_empty_staging_tree_is_refused(tmp_path, monkeypatch):
    (tmp_path / "staging" / "usr").mkdir(parents=True)
    monkeypatch.setattr(sys, "argv", ["x", str(tmp_path / "staging"), "1.0"])
    assert _load().main() == 1


def test_a_package_without_its_python_is_refused(tmp_path, monkeypatch):
    staging = _stage(tmp_path / "staging")
    (staging / RUNTIME).unlink()
    monkeypatch.setattr(sys, "argv", ["x", str(staging), "1.0"])
    assert _load().main() == 1


def test_a_package_without_the_runtimes_os_packages_is_refused(tmp_path, monkeypatch):
    staging = _stage(tmp_path / "staging")
    (staging / RUNTIME).parent.parent.joinpath("SYSMANAGE-OS-PACKAGES").unlink()
    monkeypatch.setattr(sys, "argv", ["x", str(staging), "1.0"])
    assert _load().main() == 1


def test_every_bsd_script_runs_the_private_python():
    for path, python in (
        (
            "installer/freebsd/sysmanage_openbao.rc",
            "/usr/local/lib/sysmanage/python/bin/python3.12",
        ),
        ("installer/netbsd/openbao.rc", "/usr/pkg/lib/sysmanage/python/bin/python3.12"),
        (
            "canary/bin/sysmanage-canary",
            "/usr/local/lib/sysmanage/python/bin/python3.12",
        ),
        ("canary/bin/sysmanage-canary", "/usr/pkg/lib/sysmanage/python/bin/python3.12"),
    ):
        text = (ROOT / path).read_text(encoding="utf-8")
        assert python in text, path
        assert "/usr/local/bin/python3.12 " not in text, path
        assert "/usr/pkg/bin/python3.12 " not in text, path


def _system(tmp_path, monkeypatch, runtime=False, major="15"):
    staging = _stage(tmp_path / "staging")
    if not runtime:
        import shutil  # noqa: PLC0415

        shutil.rmtree(staging / "usr/local/lib/sysmanage/python")
    monkeypatch.setattr(
        sys, "argv", ["x", str(staging), "3.16.0.9", "--system-python", major]
    )
    return staging, _load().main()


def test_the_system_python_form_depends_on_the_releases_python(tmp_path, monkeypatch):
    """FreeBSD 15: base OpenSSL 3.5, so the port's own dependencies."""
    staging, result = _system(tmp_path, monkeypatch)
    assert result == 0
    manifest = json.loads((staging / "+MANIFEST").read_text())
    deps = manifest["deps"]
    assert deps["python312"] == {"origin": "lang/python312"}
    assert "nginx" in deps and "postgresql18-client" in deps
    python_deps = [name for name in deps if name.startswith("py312-")]
    # Every ${PYTHON_PKGNAMEPREFIX} dependency of the port, as py312-*.
    port = (ROOT / "packaging/freebsd-ports/sysutils/sysmanage/Makefile").read_text()
    assert len(python_deps) == port.count("${PYTHON_PKGNAMEPREFIX}")
    assert manifest["arch"] == "FreeBSD:15:amd64"


def test_the_system_python_form_refuses_a_staged_private_python(tmp_path, monkeypatch):
    staging, result = _system(tmp_path, monkeypatch, runtime=True)
    assert result == 1
    assert not (staging / "+MANIFEST").exists()


def test_the_bundled_form_runs_on_any_major(tmp_path, monkeypatch):
    assert _build(tmp_path, monkeypatch)["arch"] == "FreeBSD:*:amd64"


def test_scripts_fall_back_to_the_releases_python():
    """The bundled Python first, the release's where the package has none."""
    rc = (ROOT / "installer/freebsd/sysmanage_openbao.rc").read_text()
    assert rc.index("/usr/local/lib/sysmanage/python/bin/python3.12") < rc.index(
        '[ -x "$_python" ] || _python=/usr/local/bin/python3.12'
    )
    post = (ROOT / "installer/freebsd/post-install.sh").read_text()
    assert '[ -x "$RUNTIME_HOME/python3.12" ] || RUNTIME_HOME=/usr/local/bin' in post


def test_every_directory_the_package_creates_is_listed(tmp_path, monkeypatch):
    dirs = _build(tmp_path, monkeypatch)["directories"]
    assert "/usr/local/lib/sysmanage/backend" in dirs
    assert "/usr/local/lib/sysmanage/python/bin" in dirs
    # Never the system's own, so deinstalling never tries to remove them.
    assert "/usr/local/lib" not in dirs and "/usr/local/etc/rc.d" not in dirs


def test_the_openbao_service_does_not_collide_with_freebsds_package():
    """FreeBSD's openbao package owns rc.d/openbao and openbao_enable; with
    ours the same, the two packages refused to install together (FreeBSD
    15.0, 2026-12-10).  Ours is sysmanage_openbao, and an older package's
    openbao_enable=YES is moved across on upgrade."""
    rc = (ROOT / "installer/freebsd/sysmanage_openbao.rc").read_text()
    assert 'name="sysmanage_openbao"' in rc
    assert 'rcvar="sysmanage_openbao_enable"' in rc
    assert "# PROVIDE: sysmanage_openbao" in rc
    makefile = (ROOT / "Makefile").read_text()
    assert "usr/local/etc/rc.d/sysmanage_openbao" in makefile
    assert 'usr/local/etc/rc.d/openbao"' not in makefile
    post = (ROOT / "installer/freebsd/post-install.sh").read_text()
    assert "sysrc sysmanage_openbao_enable=YES" in post
    assert "sysrc -x openbao_enable" in post
    assert "sysrc openbao_enable=YES" not in post


def test_an_upgrade_says_the_server_must_be_started_again():
    """pkg kills what a package script starts, so an upgraded server stays
    stopped: the post-install says so and how to finish (2026-12-10)."""
    post = (ROOT / "installer/freebsd/post-install.sh").read_text()
    check = '[ "$(sysrc -n sysmanage_enable 2>/dev/null)" = YES ] && ! service sysmanage status'
    assert check in post
    tail = post[post.index(check) :]
    assert tail.index("sysmanage-migrate") < tail.index("service sysmanage start")


def test_the_data_directory_the_post_quantum_flag_lives_in_exists():
    """The server writes <data dir>/tls/post-quantum-required; nginx reads it."""
    import importlib.util  # pylint: disable=import-outside-toplevel

    spec = importlib.util.spec_from_file_location(
        "_render", ROOT / "scripts" / "render_nginx_configs.py"
    )
    render = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(render)
    flag_dir = render.pq_flag("freebsd").rsplit("/", 1)[0]
    post = (ROOT / "installer/freebsd/post-install.sh").read_text()
    assert (
        f"install -d -o sysmanage -g sysmanage -m 0755 /var/db/sysmanage {flag_dir}"
        in post
    )


@pytest.mark.parametrize("arch", ["aarch64", "riscv64", "powerpc64le"])
def test_other_processors_name_their_abi(tmp_path, monkeypatch, arch):
    """28.25: a package built on another processor says so in its ABI, or
    pkg would install the amd64 runtime there (and refuse ours on amd64)."""
    monkeypatch.setenv("FREEBSD_ABI_ARCH", arch)
    assert _build(tmp_path, monkeypatch)["arch"] == f"FreeBSD:*:{arch}"


def test_the_system_python_form_names_major_and_processor(tmp_path, monkeypatch):
    monkeypatch.setenv("FREEBSD_ABI_ARCH", "aarch64")
    staging, result = _system(tmp_path, monkeypatch)
    assert result == 0
    manifest = json.loads((staging / "+MANIFEST").read_text())
    assert manifest["arch"] == "FreeBSD:15:aarch64"


def test_an_unknown_processor_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("FREEBSD_ABI_ARCH", "sparc64")
    staging = _stage(tmp_path / "staging")
    monkeypatch.setattr(sys, "argv", ["x", str(staging), "1.0"])
    assert _load().main() == 2


def _stage_cross_built(root: Path, description: str) -> Path:
    """A runtime as installer/cross/assemble.sh writes it: no OS packages,
    and its description says what it links in statically."""
    staging = _stage(root)
    prefix = (staging / RUNTIME).parent.parent
    (prefix / "SYSMANAGE-OS-PACKAGES").write_text("")
    (prefix / "SYSMANAGE-RUNTIME").write_text(description)
    return staging


def test_a_cross_built_runtime_with_libpq_built_in_needs_no_client(
    tmp_path, monkeypatch
):
    # 2026-12-16: the FreeBSD 14 aarch64, riscv64 and powerpc64le packages
    # were refused for want of a PostgreSQL client their runtime does not use.
    staging = _stage_cross_built(
        tmp_path / "staging",
        "SysManage private Python, cross-built\n"
        "static: libpq (PostgreSQL 18.1), libjpeg-turbo 3.1.2, c-ares 1.34.5\n",
    )
    monkeypatch.setattr(sys, "argv", ["x", str(staging), "3.16.1.9"])
    assert _load().main() == 0
    deps = json.loads((staging / "+MANIFEST").read_text())["deps"]
    assert "nginx" in deps
    assert not [name for name in deps if name.startswith("postgresql")]


def test_a_runtime_without_libpq_or_a_client_is_still_refused(tmp_path, monkeypatch):
    staging = _stage_cross_built(
        tmp_path / "staging", "SysManage private Python, cross-built\n"
    )
    monkeypatch.setattr(sys, "argv", ["x", str(staging), "3.16.1.9"])
    assert _load().main() == 1


@pytest.mark.parametrize(
    "arch,nginx",
    [
        ("amd64", "nginx"),
        ("aarch64", "nginx"),
        ("riscv64", "sysmanage-nginx"),
        ("powerpc64le", "sysmanage-nginx"),
    ],
)
def test_processors_without_a_repository_depend_on_sysmanage_nginx(
    tmp_path, monkeypatch, arch, nginx
):
    # 2026-12-22: pkg.FreeBSD.org has no riscv64 / powerpc64le repository,
    # so www/nginx could never be installed there; the release cross-builds
    # sysmanage-nginx for them instead.
    monkeypatch.setenv("FREEBSD_ABI_ARCH", arch)
    staging = _stage_cross_built(
        tmp_path / "staging",
        "SysManage private Python, cross-built\nstatic: libpq (PostgreSQL 18.7)\n",
    )
    monkeypatch.setattr(sys, "argv", ["x", str(staging), "3.17.0.0"])
    assert _load().main() == 0
    deps = json.loads((staging / "+MANIFEST").read_text())["deps"]
    assert nginx in deps
    other = {"nginx", "sysmanage-nginx"} - {nginx}
    assert not other & set(deps)
    if nginx == "sysmanage-nginx":
        assert deps[nginx]["origin"] == "sysutils/sysmanage-nginx"
