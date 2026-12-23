# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The step a Windows ClamAV plan runs before freshclam (av_plan_builder)."""

from typing import Any, Dict

# freshclam on Windows checks the mirror's certificate against the Windows
# root store through OpenSSL, which never fetches a missing root; Windows adds
# one only when its own TLS stack needs it.  A new install lacked GlobalSign
# Root CA (where database.clamav.net's chain ends), so the deploy's first
# download failed with "SSL peer certificate or SSH remote key was not OK"
# (lab 2026-12-23).  One handshake through Windows' own stack, no HTTP request
# (the CDN refuses and rate-limits clients that are not freshclam), makes
# Windows fetch it first.  The agent does the same before each refresh.
WINDOWS_MIRROR = "database.clamav.net"


def windows_prime_roots_command() -> Dict[str, Any]:
    script = (
        f"$h = '{WINDOWS_MIRROR}'; $c = New-Object Net.Sockets.TcpClient; "
        "$c.Connect($h, 443); $s = New-Object Net.Security.SslStream($c.GetStream()); "
        "try { $s.AuthenticateAsClient($h) } finally { $s.Dispose(); $c.Dispose() }"
    )
    return {
        "argv": ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        "sudo": False,
        "elevated": True,
        "timeout": 60,
        "ignore_errors": True,
        "description": "let Windows fetch the ClamAV mirror's root certificate",
    }
