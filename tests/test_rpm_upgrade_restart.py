# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""An RPM upgrade of a running server restarts it onto the new version.

Rocky 9.9 lab, 2026-12-26: the released RPMs are built by rpmbuild on Ubuntu,
which has no systemd-rpm-macros, so ``%systemd_postun_with_restart`` and its
siblings went into every package as literal shell lines that fail.  An
upgrade migrated the databases and rebuilt .venv (on a different interpreter
when the server moves to the pinned Python) under the old process, and never
restarted it.  The specs now define portable fallbacks where the macros are
missing, and %posttrans restarts a server %post saw running unless that was
already done.

The %posttrans block runs here with a fake systemctl.
"""

import re
import shutil
import subprocess  # nosec B404
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPECS = [
    ROOT / "installer" / "centos" / "sysmanage.spec",
    ROOT / "installer" / "opensuse" / "sysmanage.spec",
]
FALLBACKS = (
    "systemd_post",
    "systemd_preun",
    "systemd_postun",
    "systemd_postun_with_restart",
)

needs_sh = pytest.mark.skipif(
    sys.platform == "win32" or not shutil.which("sh"), reason="runs a shell script"
)


@pytest.mark.parametrize("spec", SPECS, ids=lambda p: p.parent.name)
def test_missing_systemd_macros_get_portable_fallbacks(spec):
    """Each fallback is defined only where the build host lacks the macro,
    so a native build (Copr, OBS, an EL builder) keeps its own."""
    text = spec.read_text(encoding="utf-8")
    for name in FALLBACKS:
        guarded = re.search(
            rf"^%if 0%{{!\?{name}:1}}\n%define {name}\(\) (.+)\n%endif$", text, re.M
        )
        assert guarded, name
        # %systemd_postun only reloads systemd; the others act on the units.
        if name != "systemd_postun":
            assert "%{?*}" in guarded.group(1), name


@pytest.mark.parametrize("spec", SPECS, ids=lambda p: p.parent.name)
def test_post_records_the_running_server_for_posttrans(spec):
    text = spec.read_text(encoding="utf-8")
    post = text[text.index("\n%post\n") : text.index("\n%posttrans\n")]
    record = post.index("> /run/sysmanage-rpm-upgrade.pid")
    assert post.rindex('if [ "$1" -ge 2 ] && systemctl is-active', 0, record) > 0
    # The opt-out leaves the server alone, as the Debian postinst does.
    opt_out = post.index("if [ -f /etc/sysmanage/no-auto-migrate ]; then", record)
    assert post.index("rm -f /run/sysmanage-rpm-upgrade.pid", opt_out) < post.index(
        "elif /usr/bin/sysmanage-migrate", opt_out
    )


def _posttrans_block(spec: Path, pid_file: Path) -> str:
    text = spec.read_text(encoding="utf-8")
    start = text.index("if [ -f /run/sysmanage-rpm-upgrade.pid ]; then")
    end = text.index("\nfi\n", start) + len("\nfi\n")
    return text[start:end].replace("/run/sysmanage-rpm-upgrade.pid", str(pid_file))


def _run(tmp_path, spec, recorded, current, markers=""):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "log"
    (bin_dir / "systemctl").write_text(
        "#!/bin/sh\n"
        f'echo "systemctl $*" >> "{log}"\n'
        'case "$*" in\n'
        f'  *"-p MainPID"*) echo "{current}" ;;\n'
        f'  *"-p Markers"*) echo "{markers}" ;;\n'
        "esac\n"
        "exit 0\n",
        encoding="utf-8",
    )
    (bin_dir / "systemctl").chmod(0o755)
    pid_file = tmp_path / "upgrade.pid"
    if recorded is not None:
        pid_file.write_text(f"{recorded}\n", encoding="utf-8")
    done = subprocess.run(  # nosec B603 B607
        [shutil.which("sh"), "-c", _posttrans_block(spec, pid_file)],
        env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert not pid_file.exists()
    return (log.read_text(encoding="utf-8") if log.exists() else ""), done.stdout


@needs_sh
@pytest.mark.parametrize("spec", SPECS, ids=lambda p: p.parent.name)
def test_a_server_still_on_the_old_process_is_restarted(tmp_path, spec):
    log, out = _run(tmp_path, spec, recorded=4242, current=4242)
    assert "systemctl daemon-reload" in log
    assert "systemctl restart sysmanage.service" in log
    assert "restarted on the new version" in out


@needs_sh
@pytest.mark.parametrize("spec", SPECS, ids=lambda p: p.parent.name)
def test_a_restart_already_made_is_not_repeated(tmp_path, spec):
    log, _ = _run(tmp_path, spec, recorded=4242, current=5151)
    assert "restart sysmanage.service" not in log


@needs_sh
@pytest.mark.parametrize("spec", SPECS, ids=lambda p: p.parent.name)
def test_a_restart_systemd_has_queued_is_left_to_it(tmp_path, spec):
    log, _ = _run(tmp_path, spec, recorded=4242, current=4242, markers="needs-restart")
    assert "restart sysmanage.service" not in log


@needs_sh
@pytest.mark.parametrize("spec", SPECS, ids=lambda p: p.parent.name)
def test_nothing_happens_without_a_record(tmp_path, spec):
    log, _ = _run(tmp_path, spec, recorded=None, current=4242)
    assert log == ""


@needs_sh
@pytest.mark.parametrize("spec", SPECS, ids=lambda p: p.parent.name)
def test_opensuse_no_restart_on_update_is_honored(tmp_path, spec):
    """DISABLE_RESTART_ON_UPDATE=yes in /etc/sysconfig/services: no restart."""
    services = tmp_path / "services"
    services.write_text('DISABLE_RESTART_ON_UPDATE="yes"\n', encoding="utf-8")
    original = _posttrans_block

    def patched(spec_path, pid_file):
        return original(spec_path, pid_file).replace(
            "/etc/sysconfig/services", str(services)
        )

    globals()["_posttrans_block"] = patched
    try:
        log, out = _run(tmp_path, spec, recorded=4242, current=4242)
    finally:
        globals()["_posttrans_block"] = original
    assert "restart sysmanage.service" not in log
    assert "DISABLE_RESTART_ON_UPDATE=yes" in out
