# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
"""installer/alpine/APKBUILD on an old Rust (Alpine 3.22: rustc 1.87).

Where pydantic-core has no musllinux wheel (ppc64le, riscv64, s390x) pip
compiles it.  pydantic-core 2.46+ (pydantic 2.13+) needs rustc 1.88, and
2.50+ (pydantic 2.14+) needs maturin 1.16, which needs rustc 1.89.  The
APKBUILD installs hash-pinned locks derived from requirements-lock.txt
(ROADMAP 28.28): requirements-lock-alpine.txt, or on an old Rust
requirements-lock-alpine-old-rust.txt (pydantic capped below 2.13), with
the build environment's maturin from a hash-pinned build lock that holds it
back (requirements-lock-alpine-build-old-rust.txt; v3.16.1.25: "Cannot
install maturin<2 and >=1.16.0").

This runs the APKBUILD's own block with a fake rustc.
"""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
APKBUILD = (ROOT / "installer/alpine/APKBUILD").read_text(encoding="utf-8")
SH = shutil.which("sh")
ALPINE_LOCK = "installer/alpine/requirements-lock-alpine.txt"
OLD_RUST_LOCK = "installer/alpine/requirements-lock-alpine-old-rust.txt"
BUILD_LOCK = "requirements-lock-build.txt"
OLD_RUST_BUILD_LOCK = "installer/alpine/requirements-lock-alpine-build-old-rust.txt"


def _block():
    """From the lock choice to the downloads."""
    start = APKBUILD.index("\t_lock=installer/alpine/requirements-lock-alpine.txt")
    end = APKBUILD.index("\t# pip itself from requirements-lock-pip.txt")
    block = APKBUILD[start:end]
    # Everything but the download, verify and install (no network in a unit
    # test).
    return re.sub(
        r"\t(pip3 download|python3 -I|pip3 install) .*?\n(\t\t.*\n)*",
        "",
        block,
    )


def _run(tmp_path, rustc_version, carch="x86_64"):
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    rustc = fake_bin / "rustc"
    rustc.write_text(f"#!/bin/sh\necho 'rustc {rustc_version} (abc 2026-01-01)'\n")
    rustc.chmod(0o755)
    srcdir = tmp_path / "src"
    srcdir.mkdir()
    script = (
        _block()
        + 'printf "%s\\n%s\\n%s\\n" "$_lock" "$_build_lock" "$_no_index"'
        + ' > "$srcdir/env.txt"\n'
    )
    env = dict(os.environ, PATH=f"{fake_bin}{os.pathsep}{os.environ['PATH']}")
    env["srcdir"] = str(srcdir)
    env["CARCH"] = carch
    subprocess.run(  # nosec B603  # fixed sh with a test-built script
        [SH, "-euc", script], cwd=ROOT, env=env, check=True, timeout=60
    )
    chosen, build_lock, no_index = (
        (srcdir / "env.txt").read_text(encoding="utf-8").split("\n")[:3]
    )
    return chosen, build_lock, no_index


pytestmark = pytest.mark.skipif(SH is None, reason="needs a POSIX sh")


def _pins(path):
    text = (ROOT / path).read_text(encoding="utf-8")
    return dict(re.findall(r"^([a-z0-9][a-z0-9_.-]*)==(\S+?)[ \\]", text, re.M))


def test_rust_1_87_takes_the_old_rust_lock_and_holds_maturin(tmp_path):
    chosen, build_lock, _ = _run(tmp_path, "1.87.0")
    assert chosen == OLD_RUST_LOCK
    assert build_lock == OLD_RUST_BUILD_LOCK
    # maturin 1.12+ needs rustc 1.88; 1.11.5 needs 1.85.
    assert _pins(OLD_RUST_BUILD_LOCK)["maturin"] == "1.11.5"


def test_rust_1_88_takes_the_old_rust_lock_below_the_maturin_1_16_line(tmp_path):
    chosen, build_lock, _ = _run(tmp_path, "1.88.0")
    assert chosen == OLD_RUST_LOCK
    assert build_lock == OLD_RUST_BUILD_LOCK


def test_a_current_rust_takes_the_tested_pins(tmp_path):
    chosen, build_lock, _ = _run(tmp_path, "1.91.1")
    assert chosen == ALPINE_LOCK
    assert build_lock == BUILD_LOCK
    major, minor = (int(part) for part in _pins(BUILD_LOCK)["maturin"].split(".")[:2])
    assert (major, minor) >= (1, 16)  # pydantic-core 2.50+


def test_offline_except_where_pydantic_core_is_built(tmp_path):
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
    assert _run(tmp_path / "a", "1.91.1", "aarch64")[2] == "--no-index"
    assert _run(tmp_path / "b", "1.87.0", "s390x")[2] == ""


def test_the_install_is_hash_pinned_and_verified():
    assert (
        '--require-hashes \\\n\t\t--build-constraint "$_build_lock" $_find_prebuilt'
        ' $_pip_target -d "$srcdir"/pinned -r "$_lock"' in APKBUILD
    )
    assert "PIP_CONSTRAINT" not in APKBUILD
    assert (
        'python3 -I scripts/requirements_lock.py verify "$srcdir"/pinned "$_lock"'
        in APKBUILD
    )
    assert '--require-hashes $_no_index --build-constraint "$_build_lock"' in APKBUILD
    assert "requirements-prod.txt" not in APKBUILD


def test_the_old_rust_lock_holds_pydantic_below_2_13():
    pins = _pins(OLD_RUST_LOCK)
    major, minor = (int(part) for part in pins["pydantic"].split(".")[:2])
    assert (major, minor) < (2, 13)
    core = tuple(int(part) for part in pins["pydantic-core"].split(".")[:2])
    assert core < (2, 46)  # the first pydantic-core that needs rustc 1.88


def test_both_locks_keep_the_main_locks_versions_elsewhere():
    main = _pins("requirements-lock.txt")
    for path in (ALPINE_LOCK, OLD_RUST_LOCK):
        pins = _pins(path)
        assert {"fastapi", "uvicorn", "starlette"} <= set(pins), path
        for name, version in pins.items():
            if path == OLD_RUST_LOCK and name in ("pydantic", "pydantic-core"):
                continue
            assert main.get(name) == version, (path, name, version)


def test_the_floor_it_caps_is_above_what_old_rust_can_build():
    """If requirements-prod.txt's pydantic floor ever drops below 2.13 the
    old-Rust lock is no longer needed: revisit the APKBUILD then."""
    prod = (ROOT / "requirements-prod.txt").read_text(encoding="utf-8")
    floor = re.search(r"^pydantic>=(\d+)\.(\d+)", prod, re.M)
    assert floor and (int(floor.group(1)), int(floor.group(2))) >= (2, 13)
