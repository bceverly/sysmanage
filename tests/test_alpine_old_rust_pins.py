# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
"""installer/alpine/APKBUILD on an old Rust (Alpine 3.22: rustc 1.87).

Where pydantic-core has no musllinux wheel (ppc64le, riscv64, s390x) pip
compiles it.  pydantic-core 2.46+ (pydantic 2.13+) needs rustc 1.88, and
2.50+ (pydantic 2.14+) needs maturin 1.16, which needs rustc 1.89.  The
APKBUILD therefore holds pydantic and maturin back on an old Rust, and drops
requirements-prod.txt's pydantic floor from the constraints, or the two
conflict (v3.16.1.25: "Cannot install maturin<2 and >=1.16.0").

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


def _block():
    """From the constraints sed through `unset PIP_CONSTRAINT`."""
    start = APKBUILD.index("\tsed -e 's/#.*//'")
    end = APKBUILD.index("\tunset PIP_CONSTRAINT")
    block = APKBUILD[start:end]
    # Everything but the pip install itself (no network in a unit test).
    return re.sub(r"\tpip3 install .*?uvicorn fastapi\n", "", block, flags=re.S)


def _run(tmp_path, rustc_version):
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    rustc = fake_bin / "rustc"
    rustc.write_text(f"#!/bin/sh\necho 'rustc {rustc_version} (abc 2026-01-01)'\n")
    rustc.chmod(0o755)
    srcdir = tmp_path / "src"
    srcdir.mkdir()
    script = (
        _block()
        + '\nprintf "PIP_CONSTRAINT=%s\\n" "${PIP_CONSTRAINT:-}" > "$srcdir/env.txt"\n'
    )
    env = dict(os.environ, PATH=f"{fake_bin}{os.pathsep}{os.environ['PATH']}")
    env["srcdir"] = str(srcdir)
    subprocess.run(  # nosec B603  # fixed sh with a test-built script
        [SH, "-euc", script], cwd=ROOT, env=env, check=True, timeout=60
    )
    constraints = (srcdir / "pip-constraints.txt").read_text(encoding="utf-8")
    build = srcdir / "build-constraints.txt"
    exported = (srcdir / "env.txt").read_text(encoding="utf-8").strip()
    return (
        constraints,
        build.read_text(encoding="utf-8") if build.exists() else "",
        exported,
    )


pytestmark = pytest.mark.skipif(SH is None, reason="needs a POSIX sh")


def _pydantic_lines(text):
    return [ln for ln in text.splitlines() if re.match(r"pydantic[<>=!~ ]", ln)]


def test_rust_1_87_holds_pydantic_and_maturin(tmp_path):
    constraints, build, exported = _run(tmp_path, "1.87.0")
    assert build.split() == ["maturin<1.12", "pydantic<2.13"]
    assert not _pydantic_lines(constraints), constraints  # the floor is gone
    assert "pydantic-settings" in constraints  # only pydantic itself
    assert exported.endswith("build-constraints.txt")


def test_rust_1_88_holds_pydantic_below_the_maturin_1_16_line(tmp_path):
    constraints, build, _ = _run(tmp_path, "1.88.0")
    assert build.split() == ["maturin<1.16", "pydantic<2.14"]
    assert not _pydantic_lines(constraints)


def test_a_current_rust_keeps_the_tested_pins(tmp_path):
    constraints, build, exported = _run(tmp_path, "1.91.1")
    assert build == ""
    assert exported == "PIP_CONSTRAINT="
    assert _pydantic_lines(constraints)  # requirements-prod.txt's floor stays


def test_the_floor_it_drops_is_above_what_old_rust_can_build():
    """If requirements-prod.txt's pydantic floor ever drops below 2.13 the
    hold is no longer needed: revisit the APKBUILD then."""
    prod = (ROOT / "requirements-prod.txt").read_text(encoding="utf-8")
    floor = re.search(r"^pydantic>=(\d+)\.(\d+)", prod, re.M)
    assert floor and (int(floor.group(1)), int(floor.group(2))) >= (2, 13)
