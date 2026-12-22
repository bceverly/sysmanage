# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The FreeBSD server package's "Start the Services" step names only the
nginx that is there (installer/freebsd/post-install.sh).  On riscv64 and
powerpc64le FreeBSD has no package repository, so there is no www/nginx and
the package depends on sysmanage-nginx: "service nginx start" would fail."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "installer/freebsd/post-install.sh"
TAKEOVER = "/usr/local/lib/sysmanage-nginx/libexec/takeover.sh"

pytestmark = pytest.mark.skipif(shutil.which("sh") is None, reason="needs sh")


def _block() -> str:
    text = SCRIPT.read_text(encoding="utf-8")
    start = text.index("# BEGIN START SERVICES")
    return text[start : text.index("# END START SERVICES", start)]


def _message(root: Path, system_nginx: bool, sysmanage_nginx: bool) -> str:
    for present, path in (
        (system_nginx, "usr/local/sbin/nginx"),
        (sysmanage_nginx, TAKEOVER.lstrip("/")),
    ):
        if present:
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text("#!/bin/sh\n")
            (root / path).chmod(0o755)
    result = subprocess.run(  # nosec B603 B607  # the repository's own script
        ["sh", "-c", _block()],
        env={"PATH": os.environ["PATH"], "SM_ROOT": str(root)},
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout


def test_without_www_nginx_only_sysmanage_nginx_is_named(tmp_path):
    out = _message(tmp_path, system_nginx=False, sysmanage_nginx=True)
    assert "service nginx start" not in out
    assert "nginx_enable" not in out
    assert f"{TAKEOVER} start" in out
    assert "service sysmanage start" in out


def test_the_system_nginx_alone_keeps_the_nginx_lines(tmp_path):
    out = _message(tmp_path, system_nginx=True, sysmanage_nginx=False)
    assert "sysrc nginx_enable=YES" in out and "service nginx start" in out
    assert "takeover.sh" not in out


def test_both_name_nginx_and_the_takeover(tmp_path):
    out = _message(tmp_path, system_nginx=True, sysmanage_nginx=True)
    assert "service nginx start" in out
    assert f"{TAKEOVER} start" in out


def test_no_nginx_yet_says_to_install_one(tmp_path):
    out = _message(tmp_path, system_nginx=False, sysmanage_nginx=False)
    assert "pkg install nginx" in out
