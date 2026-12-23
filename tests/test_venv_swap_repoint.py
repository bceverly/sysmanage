# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The server installers build the venv as .venv.new and move it to .venv.

A venv records its own path in every console script's #! line and in its
activate scripts, so after the move pip, alembic and uvicorn still pointed
at .venv.new and did not run (found on an air-gapped Ubuntu 24.04 lab
server, 2026-12-22).  Each installer now rewrites those paths after the
move; this runs that exact shell code on a fake venv.

Also: the air-gap media carry the wheels the package's hash lock pins
(requirements-lock.txt), not a fresh resolution the lock would refuse."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
INSTALLERS = [
    "installer/ubuntu/debian/postinst",
    "installer/centos/sysmanage.spec",
    "installer/macos/postinstall.sh",
]
LOOP = re.compile(r"^([ \t]*)for f in \.venv/bin/\*; do\n.*?^\1done\n", re.M | re.S)


def _repoint_block(rel):
    text = (REPO / rel).read_text(encoding="utf-8")
    swap = text.index("mv .venv.new .venv")
    match = LOOP.search(text, swap)
    assert match, f"{rel}: no .venv/bin path rewrite after the .venv.new move"
    # Right after the move, not somewhere later in the script.
    assert text.count("\n", swap, match.start()) <= 6, rel
    return match.group(0)


@pytest.mark.parametrize("rel", INSTALLERS)
@pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX shell")
def test_moved_venv_scripts_name_the_new_path(rel, tmp_path):
    root = tmp_path / "opt"
    bindir = root / ".venv" / "bin"
    bindir.mkdir(parents=True)
    old = f"{root}/.venv.new"
    (bindir / "pip").write_text(f"#!{old}/bin/python3\nimport sys\n", encoding="utf-8")
    (bindir / "activate").write_text(
        f"VIRTUAL_ENV={old}\nexport VIRTUAL_ENV\n", encoding="utf-8"
    )
    (bindir / "python3").write_bytes(b"\x7fELF\x00binary " + old.encode())
    (bindir / "python").symlink_to("python3")
    (bindir / "pip").chmod(0o755)

    subprocess.run(["sh", "-c", _repoint_block(rel)], cwd=root, check=True, timeout=60)

    assert (
        (bindir / "pip")
        .read_text(encoding="utf-8")
        .startswith(f"#!{root}/.venv/bin/python3\n")
    )
    assert (bindir / "pip").stat().st_mode & 0o111, "kept executable"
    assert f"VIRTUAL_ENV={root}/.venv\n" in (bindir / "activate").read_text(
        encoding="utf-8"
    )
    # Binaries and links are left alone.
    assert old.encode() in (bindir / "python3").read_bytes()
    assert (bindir / "python").is_symlink()


def test_airgap_media_carry_the_locked_wheels():
    builder = (REPO / "scripts" / "buildAirGapBundle.sh").read_text(encoding="utf-8")
    # Debian/Ubuntu (2 builders) and the three RPM builders, through the
    # hash-pinned helper (scripts/airgap_pinned_wheels.sh, 2026-12-22).
    locked = builder.count("sh /hashpin/airgap_pinned_wheels.sh ")
    assert locked == 5
    assert builder.count('"$LOCK" wheels "$PIPLOCK"') == 5
