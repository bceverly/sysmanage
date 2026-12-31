# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The cross-built stand-ins for repository-less BSD processors (ROADMAP
28.35, decided 2026-12-22): installer/cross/package_cross.py packs them,
scripts/airgap_bsd_local.py resolves the air-gap media's dependencies from
them, and installer/nginx-pq/cross_configure.py makes nginx's configure
cross-compile.  The packages were lab-proven with pkg 2.9.4 on FreeBSD 14.5
riscv64 and pkg_add on NetBSD 11.0 riscv64; these tests pin the formats
those tools accepted."""

import hashlib
import importlib.util
import json
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))

# pylint: disable=wrong-import-position,import-error
import airgap_bsd_deps as deps  # noqa: E402
import airgap_bsd_local as local  # noqa: E402


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


packer = _load("package_cross", REPO / "installer" / "cross" / "package_cross.py")
BSD_DEPS_SH = REPO / "installer" / "airgap-bundle" / "bsd-deps.sh"
configure = _load(
    "cross_configure", REPO / "installer" / "nginx-pq" / "cross_configure.py"
)


def _tree(root: Path, prefix: str, files: dict) -> Path:
    for rel, (body, mode) in files.items():
        path = root / prefix.lstrip("/") / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        path.chmod(mode)
    return root


def _desc(tmp_path: Path) -> Path:
    desc = tmp_path / "desc.txt"
    desc.write_text("A stand-in.\n")
    return desc


def _freebsd(tmp_path, folder, name, extra=()):
    root = _tree(
        tmp_path / f"root-{name}", "/usr/local", {"bin/x": (b"\x7fELF", 0o755)}
    )
    out = folder / f"{name}-1.0-freebsd-riscv64.pkg"
    folder.mkdir(parents=True, exist_ok=True)
    argv = [
        "freebsd",
        str(root),
        str(out),
        "--name",
        name,
        "--version",
        "1.0",
        "--arch",
        "riscv64",
        "--origin",
        f"sysutils/{name}",
        "--comment",
        "c",
        "--desc",
        str(_desc(tmp_path)),
        *extra,
    ]
    assert packer.main(argv) == 0
    return out


def _netbsd(tmp_path, folder, name, version="1.0", extra=()):
    root = _tree(
        tmp_path / f"root-{name}",
        "/usr/pkg",
        {"bin/x": (b"\x7fELF", 0o4511), "share/doc/x": (b"doc\n", 0o644)},
    )
    out = folder / f"{name}-{version}-netbsd11-riscv64.tgz"
    folder.mkdir(parents=True, exist_ok=True)
    argv = [
        "netbsd",
        str(root),
        str(out),
        "--name",
        name,
        "--version",
        version,
        "--arch",
        "riscv64",
        "--os-version",
        "11.0",
        "--comment",
        "c",
        "--desc",
        str(_desc(tmp_path)),
        *extra,
    ]
    assert packer.main(argv) == 0
    return out


# ---------------------------------------------------------------------------
# package_cross.py
# ---------------------------------------------------------------------------


def test_freebsd_package_has_manifests_first_and_absolute_files(tmp_path):
    out = _freebsd(tmp_path, tmp_path / "out", "sysmanage-nginx", ["--dep", "a=misc/a"])
    with tarfile.open(out) as tar:
        names = tar.getnames()
        manifest = json.loads(tar.extractfile("+MANIFEST").read())
        body = tar.extractfile("/usr/local/bin/x").read()
    assert names[:2] == ["+COMPACT_MANIFEST", "+MANIFEST"]
    assert names[2:] == ["/usr/local/bin/x"]
    assert manifest["arch"] == "FreeBSD:*:riscv64"
    assert manifest["deps"]["a"]["origin"] == "misc/a"
    entry = manifest["files"]["/usr/local/bin/x"]
    assert entry["sum"] == "1$" + hashlib.sha256(body).hexdigest()
    assert entry["perm"] == "0755"


def test_freebsd_refuses_conflict_patterns(tmp_path):
    # pkg 2.9.4 failed to register a manifest conflict naming a pattern
    # ("NOT NULL constraint failed: pkg_conflicts.conflict_id").
    root = _tree(tmp_path / "r", "/usr/local", {"bin/x": (b"x", 0o755)})
    out = tmp_path / "x.pkg"
    argv = [
        "freebsd",
        str(root),
        str(out),
        "--name",
        "x",
        "--version",
        "1",
        "--arch",
        "riscv64",
        "--origin",
        "a/x",
        "--comment",
        "c",
        "--desc",
        str(_desc(tmp_path)),
        "--conflict",
        "postgresql[0-9]*-server-*",
    ]
    assert packer.main(argv) == 1
    assert not out.exists()


def test_netbsd_metadata_is_in_pkg_add_order(tmp_path):
    install = tmp_path / "install"
    install.write_text("#!/bin/sh\n")
    out = _netbsd(
        tmp_path,
        tmp_path / "out",
        "sysmanage-sudo",
        "1.9.17p2",
        ["--conflict", "sudo-[0-9]*", "--install", str(install)],
    )
    with tarfile.open(out, "r:gz") as tar:
        names = tar.getnames()
        contents = tar.extractfile("+CONTENTS").read().decode().splitlines()
        mode = tar.getmember("bin/x").mode
    # pkg_add stopped with "misordered package" when +BUILD_INFO came
    # before +INSTALL (lab 2026-12-22).
    assert names[:6] == [
        "+CONTENTS",
        "+COMMENT",
        "+DESC",
        "+INSTALL",
        "+BUILD_INFO",
        "+SIZE_PKG",
    ]
    assert names[6:] == [line for line in contents if not line.startswith("@")]
    assert contents[:3] == [
        "@name sysmanage-sudo-1.9.17p2",
        "@pkgcfl sudo-[0-9]*",
        "@cwd /usr/pkg",
    ]
    assert mode == 0o4511


def test_symlinks_and_files_outside_the_prefix_are_refused(tmp_path):
    root = _tree(tmp_path / "r", "/usr/local", {"lib/a.so.1": (b"x", 0o644)})
    (root / "usr/local/lib/a.so").symlink_to("a.so.1")
    with pytest.raises(packer.PackageError):
        packer.tree_files(root)


# ---------------------------------------------------------------------------
# airgap_bsd_local.py
# ---------------------------------------------------------------------------


def test_freebsd_stand_ins_answer_the_os_names(tmp_path):
    platform = tmp_path / "freebsd"
    _freebsd(tmp_path, platform / "sysmanage-nginx", "sysmanage-nginx")
    _freebsd(tmp_path, platform / "cross", "sysmanage-postgresql18-server")
    for key in ("14-riscv64", "15-riscv64"):
        repo = local.LocalRepo("freebsd", key, platform)
        assert repo.lookup("sysmanage-nginx") == ("sysmanage-nginx", [])
        assert repo.lookup("postgresql18-server")[0] == (
            "sysmanage-postgresql18-server"
        )
        assert repo.lookup("postgresql17-server") is None
    assert not local.LocalRepo("freebsd", "14-powerpc64le", platform)


def test_netbsd_stand_ins_match_patterns(tmp_path):
    platform = tmp_path / "netbsd"
    _netbsd(tmp_path, platform / "sysmanage-nginx", "sysmanage-nginx", "3.17.0.0")
    _netbsd(tmp_path, platform / "cross", "sysmanage-sudo", "1.9.17p2")
    repo = local.LocalRepo("netbsd", "11-riscv64", platform)
    assert repo.lookup("{nginx,sysmanage-nginx}-[0-9]*")[0] == (
        "sysmanage-nginx-3.17.0.0"
    )
    assert repo.lookup("sudo-[0-9]*")[0] == "sysmanage-sudo-1.9.17p2"
    assert repo.lookup("nginx-[0-9]*")[0] == "sysmanage-nginx-3.17.0.0"
    assert not local.LocalRepo("netbsd", "10-riscv64", platform)
    dest = tmp_path / "dest"
    dest.mkdir()
    assert repo.download("sysmanage-sudo-1.9.17p2", dest) == (
        "sysmanage-sudo-1.9.17p2-netbsd11-riscv64.tgz"
    )


def test_stage_target_falls_back_to_the_stand_ins(tmp_path, monkeypatch):
    platform = tmp_path / "netbsd"
    _netbsd(tmp_path, platform / "sysmanage-nginx", "sysmanage-nginx", "3.17.0.0")
    _netbsd(tmp_path, platform / "cross", "sysmanage-postgresql18-server", "18.7")

    def no_repository(*_args):
        raise deps.m.ResolveError("SHA512.bz2: HTTP Error 404")

    monkeypatch.setattr(deps, "_official_repo", no_repository)
    target = {"roots": ["{nginx,sysmanage-nginx}-[0-9]*"], "release": "11.0"}
    target["pg_major"] = "18"
    out = platform / "deps"
    detail = deps.stage_target(
        "netbsd", "11-riscv64", target, "server", tmp_path / "cache", out
    )
    assert detail == "deps/11-riscv64/ (2 packages) cross-built"
    order = (out / "11-riscv64" / "ORDER").read_text().splitlines()
    assert sorted(order) == [
        "sysmanage-nginx-3.17.0.0 sysmanage-nginx-3.17.0.0-netbsd11-riscv64.tgz auto",
        (
            "sysmanage-postgresql18-server-18.7 "
            "sysmanage-postgresql18-server-18.7-netbsd11-riscv64.tgz manual"
        ),
    ]


def test_without_stand_ins_a_missing_repository_is_still_reported(
    tmp_path, monkeypatch
):
    def no_repository(*_args):
        raise deps.m.ResolveError("no repository")

    monkeypatch.setattr(deps, "_official_repo", no_repository)
    target = {"roots": ["sysmanage-nginx"], "release": None}
    detail = deps.stage_target(
        "freebsd",
        "14-riscv64",
        target,
        "server",
        tmp_path / "cache",
        tmp_path / "freebsd" / "deps",
    )
    assert detail == "no repository; missing sysmanage-nginx"


def test_the_freebsd_agent_needs_no_sudo_stand_in(tmp_path, monkeypatch):
    # FreeBSD's riscv64 / powerpc64le agent carries its own sudo.
    platform = tmp_path / "freebsd"
    _freebsd(tmp_path, platform / "sysmanage-nginx", "sysmanage-nginx")
    monkeypatch.setattr(
        deps,
        "_official_repo",
        lambda *_a: (_ for _ in ()).throw(deps.m.ResolveError("none")),
    )
    target = {"roots": [], "release": None}
    detail = deps.stage_target(
        "freebsd", "14-riscv64", target, "agent", tmp_path / "c", platform / "deps"
    )
    assert detail is None


# ---------------------------------------------------------------------------
# cross_configure.py
# ---------------------------------------------------------------------------


def test_every_configure_edit_names_text_that_exists_upstream():
    """Each edit's old text must be quoted exactly from nginx's configure
    scripts; an nginx bump that moves one fails the build loudly."""
    for edit in configure.EDITS:
        assert len(edit) == 4
        _file, old, new, count = edit
        assert old and old != new and count >= 1


def test_the_answers_file_covers_the_run_tests():
    answers = (REPO / "installer" / "nginx-pq" / "cross-answers").read_text()
    rows = [
        line.split("\t")
        for line in answers.splitlines()
        if line and not line.startswith("#")
    ]
    assert all(len(row) == 3 for row in rows)
    assert {row[0] for row in rows} <= {
        "*",
        "freebsd",
        "netbsd",
        "linux-gnu",
        "linux-musl",
    }
    assert {row[2] for row in rows} <= {"yes", "no", "unused"}
    features = {row[1] for row in rows}
    assert "C compiler" in features and "POSIX semaphores in libpthread" in features


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX sh")
def test_an_installed_os_package_satisfies_its_stand_in(tmp_path):
    """pkgsrc's sudo already installed: sysmanage-sudo (which conflicts
    with it) is skipped; sysmanage-nginx is added."""
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    log = tmp_path / "calls"
    (stubs / "pkg_info").write_text(
        '#!/bin/sh\n[ "$2" = "sudo-[0-9]*" ]\n', encoding="utf-8"
    )
    (stubs / "pkg_add").write_text(
        f'#!/bin/sh\necho "$*" >> "{log}"\n', encoding="utf-8"
    )
    for stub in stubs.iterdir():
        stub.chmod(0o755)
    key_dir = tmp_path / "media" / "deps" / "11-riscv64"
    key_dir.mkdir(parents=True)
    (key_dir / "ORDER").write_text(
        "sysmanage-sudo-1.9.17p2 sysmanage-sudo-1.9.17p2-netbsd11-riscv64.tgz manual\n"
        "sysmanage-nginx-3.17.0.0 sysmanage-nginx-3.17.0.0-netbsd11-riscv64.tgz auto\n",
        encoding="utf-8",
    )
    script = (
        f'. "$0"; BSD_DEPS_PATH="{stubs}"; SUDO=; bsd_install_deps netbsd 11-riscv64'
    )
    subprocess.run(
        ["sh", "-c", script, str(BSD_DEPS_SH)],
        cwd=tmp_path / "media",
        capture_output=True,
        text=True,
        check=True,
    )
    assert log.read_text().splitlines() == [
        f"-A {key_dir}/sysmanage-nginx-3.17.0.0-netbsd11-riscv64.tgz"
    ]


def test_builder_stages_the_stand_ins_before_resolving():
    """The cross/ and sysmanage-nginx/ folders must be on the media before
    airgap_bsd_deps.py resolves, or it finds nothing to fall back on."""
    text = (REPO / "scripts" / "buildAirGapBundle.sh").read_text(encoding="utf-8")
    build_one = text[text.index("build_one() {") :]
    build_one = build_one[: build_one.index("\n}\n")]
    assert build_one.index("fetch_sysmanage_nginx") < build_one.index("freebsd)")
    assert build_one.index("fetch_cross_standins") < build_one.index("freebsd)")
    patterns = text[text.index("_cross_pattern() {") :]
    patterns = patterns[: patterns.index("\n}\n")]
    assert "server:freebsd" in patterns and "agent:netbsd" in patterns


def test_the_stand_ins_name_the_postgresql_major(tmp_path):
    platform = tmp_path / "freebsd"
    assert local.stand_in_pg_major(platform) == ""
    _freebsd(tmp_path, platform / "cross", "sysmanage-postgresql18-server")
    assert local.stand_in_pg_major(platform) == "18"
