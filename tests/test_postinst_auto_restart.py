# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The Debian postinst migrates and starts a server that was running.

Production, 2026-12-13: 3.16.0.16 -> 3.16.0.18 left the server stopped.  On
an upgrade dpkg runs the OLD package's prerm, and 3.16.0.16's predates the
"was running" flag, so the new postinst thought the server had been down.
Without the flag it now goes by whether the service is enabled.

These run the block itself, cut from the postinst, with a fake systemctl and
a fake sysmanage-migrate.
"""

import shutil
import subprocess  # nosec B404
import sys
from pathlib import Path

import pytest

POSTINST = Path(__file__).resolve().parents[1] / "installer/ubuntu/debian/postinst"

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or not shutil.which("sh"), reason="runs a shell script"
)


def _block(tmp_path):
    text = POSTINST.read_text(encoding="utf-8")
    start = text.index('\twas_running=""')
    end = text.index("\nfi\n\n#DEBHELPER#")
    return (
        text[start:end]
        .replace("/run/sysmanage-upgrade.was-active", str(tmp_path / "was-active"))
        .replace("/etc/sysmanage/no-auto-migrate", str(tmp_path / "no-auto-migrate"))
        .replace("/usr/bin/sysmanage-migrate", str(tmp_path / "bin/sysmanage-migrate"))
    )


def _run(tmp_path, enabled, flag=False, previous="3.16.0.16"):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "log"
    (bin_dir / "systemctl").write_text(
        f'#!/bin/sh\necho "systemctl $*" >> "{log}"\n'
        f'[ "$1" = is-enabled ] && exit {0 if enabled else 1}\nexit 0\n',
        encoding="utf-8",
    )
    (bin_dir / "sysmanage-migrate").write_text(
        f'#!/bin/sh\necho migrate >> "{log}"\n', encoding="utf-8"
    )
    for tool in bin_dir.iterdir():
        tool.chmod(0o755)
    if flag:
        (tmp_path / "was-active").write_text("", encoding="utf-8")
    script = f'set -- configure "{previous}"\n{_block(tmp_path)}\n'
    subprocess.run(  # nosec B603 B607
        [shutil.which("sh"), "-c", script],
        env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
        check=True,
        capture_output=True,
        timeout=30,
    )
    return log.read_text(encoding="utf-8") if log.exists() else ""


def test_an_old_prerm_left_no_flag_but_the_service_is_enabled(tmp_path):
    log = _run(tmp_path, enabled=True)
    assert "migrate" in log
    assert "systemctl start sysmanage.service" in log


def test_the_flag_alone_is_enough(tmp_path):
    log = _run(tmp_path, enabled=False, flag=True)
    assert "migrate" in log and "systemctl start sysmanage.service" in log
    assert not (tmp_path / "was-active").exists()


def test_a_disabled_server_without_the_flag_stays_down(tmp_path):
    log = _run(tmp_path, enabled=False)
    assert "migrate" not in log and "start" not in log


def test_a_fresh_install_starts_nothing_here(tmp_path):
    log = _run(tmp_path, enabled=True, previous="")
    assert "migrate" not in log and "systemctl start" not in log


def test_the_opt_out_still_wins(tmp_path):
    (tmp_path / "no-auto-migrate").write_text("", encoding="utf-8")
    log = _run(tmp_path, enabled=True)
    assert "migrate" not in log and "systemctl start" not in log
