# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""First-boot enrollment snippets for customers' own images (28.27).

Three renderers, one install body:

* :func:`render_shell_script` -- a POSIX ``sh`` script for images without
  cloud-init (the BSDs, macOS, kickstart / preseed ``%post``).  It writes the
  agent configuration, works out the OS from ``uname`` and ``/etc/os-release``,
  runs that OS's install recipe and starts the agent.
* :func:`render_cloud_config` -- ``#cloud-config`` user-data: ``write_files``
  puts the configuration in place and the same install script runs once from
  ``runcmd``, then deletes itself.  One snippet serves every Linux
  distribution (and FreeBSD cloud images, which run cloud-init too), so an
  admin does not have to pick a distribution per image.
* :func:`render_powershell` -- a Windows first-logon / unattend script that
  writes the configuration with an administrators-only ACL, downloads the MSI,
  checks its published SHA-256 and installs it silently.

Every value interpolated into these scripts (server URL, credential,
fingerprint) is checked against a narrow allow-list first: the scripts run as
root / SYSTEM on machines the admin has not seen yet, so nothing that could
close a quote or start a command may reach them.  The recipes themselves come
from :mod:`backend.services.first_boot_recipes`.
"""

import re
from typing import Dict, List, Optional, Sequence
from urllib.parse import urlsplit

from backend.services.first_boot_recipes import (
    BSD_FAMILIES,
    LINUX_FAMILIES,
    OS_RELEASE_IDS,
    UNAME_FAMILIES,
    WINDOWS_MSI_BASE,
    service_commands,
)

UNIX_CONFIG_PATH = "/etc/sysmanage-agent.yaml"
# Under /var/lib/cloud: present wherever cloud-init runs (Linux and FreeBSD)
# and readable by root only.  The script deletes itself after it runs.
CLOUD_INIT_SCRIPT_PATH = "/var/lib/cloud/sysmanage-agent-firstboot.sh"

_CREDENTIAL_RE = re.compile(r"^[A-Za-z0-9_.\-]{8,512}\Z")
_FINGERPRINT_RE = re.compile(r"^[0-9a-f]{64}\Z")
_HOST_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-[]:"
)
_HEREDOC_END = "SYSMANAGE_AGENT_CONFIG"


class SnippetInputError(ValueError):
    """A value that may not be written into a first-boot script."""


def normalize_server_url(url: str) -> str:
    """``scheme://host[:port]`` for an http(s) URL, or :class:`SnippetInputError`.

    Agents take one origin (``server.url``); a path, query, credentials or any
    character outside a host name is refused rather than escaped."""
    text = (url or "").strip().rstrip("/")
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError as exc:
        raise SnippetInputError("server URL is not a valid URL") from exc
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise SnippetInputError("server URL must start with https:// or http://")
    if parts.path or parts.query or parts.fragment or "@" in parts.netloc:
        raise SnippetInputError("server URL must be only scheme, host and port")
    if set(parts.netloc) - _HOST_CHARS:
        raise SnippetInputError("server URL contains characters a host cannot")
    host = parts.netloc.rsplit(":", 1)[0] if port is not None else parts.netloc
    if port is None or port == {"http": 80, "https": 443}[parts.scheme]:
        return f"{parts.scheme}://{host}"
    return f"{parts.scheme}://{host}:{port}"


def check_credential(value: Optional[str]) -> Optional[str]:
    """The credential unchanged if it is safe to write, else the error."""
    if value is None or value == "":
        return None
    if not _CREDENTIAL_RE.match(value):
        raise SnippetInputError(
            "credential may contain only letters, digits, '.', '_' and '-'"
        )
    return value


def render_agent_config(
    server_url: str,
    *,
    enrollment_token: Optional[str] = None,
    registration_key: Optional[str] = None,
    pq_key_sha256: Optional[str] = None,
) -> str:
    """The agent's YAML configuration (keys as the agent's config.py reads them).

    ``security.server_pq_key_sha256`` is the post-quantum identity key agents
    trust before anything learned over the network (28.23), so a new host
    never has to trust a key on first sight.  mTLS needs no setting: the agent
    requests its certificate itself once enrolled."""
    url = normalize_server_url(server_url)
    lines = ["server:", f'  url: "{url}"']
    if url.startswith("https://"):
        lines.append("  verify_ssl: true")
    security = []
    token = check_credential(enrollment_token)
    if token:
        security.append(f'  enrollment_token: "{token}"')
    key = check_credential(registration_key)
    if key:
        security.append(f'  registration_key: "{key}"')
    if pq_key_sha256:
        if not _FINGERPRINT_RE.match(pq_key_sha256):
            raise SnippetInputError("post-quantum key fingerprint is not SHA-256 hex")
        security.append(f'  server_pq_key_sha256: "{pq_key_sha256}"')
    if security:
        lines.append("security:")
        lines.extend(security)
    return "\n".join(lines) + "\n"


_SECRET_NOTICE = [
    "This file contains a secret: the credential that lets a machine join",
    "your SysManage server.  Keep it out of public images, version control",
    "and tickets, and prefer a short-lived or use-limited token.",
]


def _shell_function_name(family: str) -> str:
    return "sm_install_" + family.replace("-", "_")


def _detect_lines(families: Sequence[str]) -> List[str]:
    """``sm_detect``: sets ``sm_family`` from uname, then os-release."""
    lines = ["sm_detect() {", '  case "$(uname -s)" in']
    for uname, family in UNAME_FAMILIES.items():
        if family in families:
            lines.append(f"    {uname}) sm_family={family} ;;")
    lines += [
        "    Linux)",
        "      [ -r /etc/os-release ] || return 0",
        "      # shellcheck disable=SC1091",
        "      . /etc/os-release",
        '      for sm_id in "${ID:-}" ${ID_LIKE:-}; do',
        '        case "$sm_id" in',
    ]
    for os_id, family in OS_RELEASE_IDS.items():
        if family in families:
            lines.append(f"          {os_id}) sm_family={family} ;;")
    lines += [
        "        esac",
        '        [ -n "$sm_family" ] && return 0',
        "      done",
        "      ;;",
        "  esac",
        "}",
    ]
    return lines


def _install_function_lines(family: str, commands: Sequence[str]) -> List[str]:
    """One recipe as a function whose body is a subshell with ``set -e``.

    A subshell because several table entries begin ``set -eu; cd /tmp`` (they
    were written to run each in its own shell); ``set -e`` so a failing step
    stops the recipe and the script reports it."""
    lines = [
        "# shellcheck disable=SC2046,SC2086  # the install table's lines, unquoted",
        f"{_shell_function_name(family)}() (",
        "  set -e",
    ]
    lines += ["  " + c for c in commands]
    lines += ["  " + c for c in service_commands(family)]
    lines.append(")")
    return lines


def _config_lines(agent_yaml: str) -> List[str]:
    if _HEREDOC_END in agent_yaml:
        raise SnippetInputError("configuration contains the here-document marker")
    return [
        "(",
        "  umask 077",
        f"  cat > {UNIX_CONFIG_PATH} <<'{_HEREDOC_END}'",
        *agent_yaml.rstrip("\n").split("\n"),
        _HEREDOC_END,
        ")",
    ]


def _install_script(
    recipes: Dict[str, List[str]],
    agent_yaml: Optional[str],
    header: Sequence[str],
) -> str:
    families = [f for f in (*LINUX_FAMILIES, *BSD_FAMILIES, "macos") if recipes.get(f)]
    lines = ["#!/bin/sh", *("# " + h if h else "#" for h in header), "set -u", ""]
    if agent_yaml is not None:
        lines += ["# The agent configuration, written before the package is"]
        lines += ["# installed so the agent's first start already has it."]
        lines += _config_lines(agent_yaml) + [""]
    lines += ["sm_family=", *_detect_lines(families), ""]
    for family in families:
        lines += _install_function_lines(family, recipes[family]) + [""]
    lines += [
        "sm_detect",
        'case "$sm_family" in',
        *(f"  {f}) {_shell_function_name(f)} ;;" for f in families),
        "  *)",
        (
            '    echo "sysmanage: no agent install recipe for this system;'
            ' see https://sysmanage.org/download/" >&2'
        ),
        "    exit 1",
        "    ;;",
        "esac",
        "sm_status=$?",
        'if [ "$sm_status" -ne 0 ]; then',
        '  echo "sysmanage: agent install failed ($sm_family, exit $sm_status)" >&2',
        '  exit "$sm_status"',
        "fi",
        f"chmod 0640 {UNIX_CONFIG_PATH}",
        f"chgrp sysmanage-agent {UNIX_CONFIG_PATH} 2>/dev/null || true",
        'echo "sysmanage: agent installed and started ($sm_family)"',
    ]
    return "\n".join(lines) + "\n"


def render_shell_script(
    recipes: Dict[str, List[str]], agent_yaml: str, server_url: str
) -> str:
    """The standalone POSIX shell script (writes the config itself)."""
    header = [
        f"SysManage agent first-boot enrollment for {normalize_server_url(server_url)}",
        "Run as root once, on first boot: from kickstart or preseed %post,",
        "a FreeBSD/OpenBSD/NetBSD install hook, or a macOS deployment tool.",
        "",
        *_SECRET_NOTICE,
    ]
    return _install_script(recipes, agent_yaml, header)


def _yaml_block(text: str, indent: int) -> List[str]:
    pad = " " * indent
    return [pad + line if line else "" for line in text.rstrip("\n").split("\n")]


def render_cloud_config(
    recipes: Dict[str, List[str]], agent_yaml: str, server_url: str
) -> str:
    """``#cloud-config`` user-data: write_files for the config and the install
    script, runcmd to run the script once and delete it."""
    script = _install_script(
        recipes,
        None,
        [
            "SysManage agent install, run once by cloud-init and then deleted.",
            "The configuration is written by write_files.",
        ],
    )
    runner = (
        f"sh {CLOUD_INIT_SCRIPT_PATH}; rc=$?; rm -f {CLOUD_INIT_SCRIPT_PATH}; exit $rc"
    )
    lines = [
        "#cloud-config",
        f"# SysManage agent first-boot enrollment for {normalize_server_url(server_url)}",
        *("# " + line for line in _SECRET_NOTICE),
        "write_files:",
        f"  - path: {UNIX_CONFIG_PATH}",
        "    permissions: '0640'",
        "    content: |",
        *_yaml_block(agent_yaml, 6),
        f"  - path: {CLOUD_INIT_SCRIPT_PATH}",
        "    permissions: '0700'",
        "    content: |",
        *_yaml_block(script, 6),
        "runcmd:",
        f"  - [sh, -c, '{runner}']",
    ]
    return "\n".join(lines) + "\n"


def render_powershell(agent_yaml: str, server_url: str) -> str:
    """Windows first-logon / unattend script: config, MSI, checksum, install."""
    if "'@" in agent_yaml:
        raise SnippetInputError("configuration contains the here-string marker")
    lines = [
        f"# SysManage agent first-boot enrollment for {normalize_server_url(server_url)}",
        *("# " + line for line in _SECRET_NOTICE),
        "#",
        "# Run once as an administrator or SYSTEM, for example saved as",
        "# C:\\Windows\\Setup\\Scripts\\sysmanage-agent.ps1 and started from",
        "# SetupComplete.cmd or an unattend.xml FirstLogonCommands entry:",
        (
            "#   powershell.exe -NoProfile -ExecutionPolicy Bypass -File "
            "C:\\Windows\\Setup\\Scripts\\sysmanage-agent.ps1"
        ),
        "$ErrorActionPreference = 'Stop'",
        (
            "[Net.ServicePointManager]::SecurityProtocol = "
            "[Net.ServicePointManager]::SecurityProtocol -bor "
            "[Net.SecurityProtocolType]::Tls12"
        ),
        f"$smBase = '{WINDOWS_MSI_BASE}'",
        (
            "$smArch = if ($env:PROCESSOR_ARCHITECTURE -eq 'ARM64') "
            "{ 'arm64' } else { 'x64' }"
        ),
        "$smDir = Join-Path $env:ProgramData 'SysManage'",
        "$smConfig = Join-Path $smDir 'sysmanage-agent.yaml'",
        "New-Item -ItemType Directory -Force -Path $smDir | Out-Null",
        "",
        "# The agent configuration, written before the MSI is installed so the",
        "# agent's first start already has it.",
        "$smYaml = @'",
        *agent_yaml.rstrip("\n").split("\n"),
        "'@",
        "Set-Content -LiteralPath $smConfig -Value $smYaml -Encoding ASCII",
        "# SYSTEM and Administrators only (SIDs, so any display language works).",
        (
            "icacls.exe $smConfig /inheritance:r /grant:r '*S-1-5-18:(F)' "
            "'*S-1-5-32-544:(F)' | Out-Null"
        ),
        "",
        "$smWeb = New-Object System.Net.WebClient",
        '$smVersion = $smWeb.DownloadString("$smBase/latest.txt").Trim()',
        '$smFile = "sysmanage-agent-$smVersion-windows-$smArch.msi"',
        "$smMsi = Join-Path $env:TEMP $smFile",
        '$smWeb.DownloadFile("$smBase/packages/$smVersion/$smFile", $smMsi)',
        "# Each published checksum (.sha512 and .sha256) must match; one the",
        "# mirror does not have (404) is skipped, but at least one must exist.",
        "function Get-SmSum([string]$Url) {",
        (
            "    try { return ($smWeb.DownloadString($Url).Trim() -split '\\s+')[0]"
            ".ToLowerInvariant() }"
        ),
        "    catch {",
        "        $e = $_.Exception",
        (
            "        while ($e -and -not ($e -is [System.Net.WebException])) "
            "{ $e = $e.InnerException }"
        ),
        (
            "        if ($e -and $e.Response -and [int]$e.Response.StatusCode -eq 404) "
            "{ return $null }"
        ),
        "        throw",
        "    }",
        "}",
        "$smChecked = 0",
        "foreach ($smAlg in @('SHA512', 'SHA256')) {",
        (
            '    $smExpected = Get-SmSum "$smBase/packages/$smVersion/$smFile.'
            '$($smAlg.ToLowerInvariant())"'
        ),
        "    if ($null -eq $smExpected) { continue }",
        (
            "    $smActual = (Get-FileHash -Algorithm $smAlg -LiteralPath $smMsi)"
            ".Hash.ToLowerInvariant()"
        ),
        "    if ($smActual -ne $smExpected) {",
        "        Remove-Item -LiteralPath $smMsi -Force",
        "        throw 'sysmanage-agent: checksum mismatch, not installed'",
        "    }",
        "    $smChecked++",
        "}",
        "if ($smChecked -eq 0) {",
        "    Remove-Item -LiteralPath $smMsi -Force",
        "    throw 'sysmanage-agent: no published checksum, not installed'",
        "}",
        (
            "$smProc = Start-Process -FilePath msiexec.exe -Wait -PassThru "
            "-ArgumentList @('/i', \"`\"$smMsi`\"\", '/qn', '/norestart')"
        ),
        "Remove-Item -LiteralPath $smMsi -Force",
        "if (@(0, 3010) -notcontains $smProc.ExitCode) {",
        '    throw "sysmanage-agent: msiexec failed with exit code $($smProc.ExitCode)"',
        "}",
        "# A re-run on a machine that already had the agent: pick up the config.",
        "if (Get-Service -Name SysManageAgent -ErrorAction SilentlyContinue) {",
        "    Restart-Service -Name SysManageAgent -ErrorAction SilentlyContinue",
        "}",
        "Write-Output 'sysmanage: agent installed'",
        "# This script holds the credential: remove it once it has run.",
        "if ($PSCommandPath) { Remove-Item -LiteralPath $PSCommandPath -Force }",
    ]
    return "\n".join(lines) + "\n"


def render_all(
    recipes: Dict[str, List[str]],
    server_url: str,
    *,
    enrollment_token: Optional[str] = None,
    registration_key: Optional[str] = None,
    pq_key_sha256: Optional[str] = None,
) -> Dict[str, str]:
    """``{"cloud_config", "powershell", "shell"}`` for one configuration."""
    agent_yaml = render_agent_config(
        server_url,
        enrollment_token=enrollment_token,
        registration_key=registration_key,
        pq_key_sha256=pq_key_sha256,
    )
    return {
        "cloud_config": render_cloud_config(recipes, agent_yaml, server_url),
        "powershell": render_powershell(agent_yaml, server_url),
        "shell": render_shell_script(recipes, agent_yaml, server_url),
    }
