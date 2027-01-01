# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
"""install-nginx.ps1 must store nginx's -p argument with its quotes.

Windows PowerShell 5.1 drops the quotes inside an argument passed to a native
program, so `nssm set SysManageNginx AppParameters "-p `"$NginxDir`""` stored
the path unquoted; with the default "C:\\Program Files\\SysManage Server" nginx
got three arguments, exited 1 and the service never started (Windows Server
2025 lab, 2026-12-10).
"""

import re
from pathlib import Path

SCRIPT = (
    Path(__file__).resolve().parent.parent
    / "installer"
    / "windows"
    / "install-nginx.ps1"
)


def _code_lines():
    return [
        line
        for line in SCRIPT.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
    ]


def test_app_parameters_not_passed_through_nssm_set():
    offenders = [
        line
        for line in _code_lines()
        if re.search(r"nssm\s+set\b.*AppParameters", line)
    ]
    assert not offenders, offenders


def test_app_parameters_written_to_registry_quoted():
    text = "\n".join(_code_lines())
    assert "Services\\$ServiceName\\Parameters" in text
    assert re.search(r'-Name AppParameters -Value "-p `"\$NginxDir`""', text)


def _main_block():
    text = SCRIPT.read_text(encoding="utf-8")
    return text[text.index('Write-Log "=== SysManage nginx setup ==="') :]


def test_upgrade_stops_nginx_before_replacing_its_files():
    """Windows cannot delete a running nginx.exe: an upgrade (the MSI runs this
    script again) failed and rolled back while SysManageNginx served."""
    main = _main_block()
    stop = main.index("$wasRunning = Stop-NginxForUpgrade")
    assert stop < main.index("Install-NginxFiles -Zip $zip")
    assert main.index("Register-NginxService") < main.index(
        "Start-NginxAfterUpgrade -WasRunning $wasRunning"
    )


def test_upgrade_starts_nginx_only_after_a_passing_config_test():
    """Restart Manager stops SysManageNginx during an MSI upgrade (its nssm.exe
    is an old-product file), so the start must not depend on it having been
    running; a fresh install has no certificate and fails the test."""
    text = "\n".join(_code_lines())
    body = text[text.index("function Start-NginxAfterUpgrade") :]
    body = body[: body.index("function Install-NginxFiles")]
    assert "if (-not (Test-NginxConfig)) {" in body
    assert body.index("Test-NginxConfig") < body.index("Start-Service")
    assert "if (-not $WasRunning) { return }" not in body


def test_upgrade_keeps_the_logs():
    text = "\n".join(_code_lines())
    body = text[text.index("function Install-NginxFiles") :]
    assert '$item.Name -eq "logs" -and (Test-Path $dest)' in body
