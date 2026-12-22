# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

#
# sysmanage-restart-helper: restart SysManage when an administrator asked
# for it from the UI ("Restart SysManage now" on the engine-update banner).
#
# The server never restarts itself: it writes a request file in
# C:\ProgramData\SysManage.  The SysManageRestartHelper scheduled task
# (create-service.ps1) runs this script as SYSTEM every minute, outside the
# service's process tree, so restarting the service does not kill the
# restart.  The Windows form of installer/restart-helper/sysmanage-restart-helper.sh.
#
# Nothing in the file is trusted or read.  The request is refused (and the
# file removed) when it is a reparse point (symlink / junction), not a file,
# not owned by SYSTEM or Administrators (the server runs as LocalSystem), or
# older than ten minutes.  Otherwise the file is removed FIRST, then the
# SysManageServer service -- that fixed name only -- is restarted.
#

$ErrorActionPreference = "Stop"

$Request = "C:\ProgramData\SysManage\restart-request"
$ServiceName = "SysManageServer"
$MaxAgeMinutes = 10
# Well-known SIDs (names are translated on non-English Windows): LocalSystem
# and BUILTIN\Administrators.
$TrustedOwners = @("S-1-5-18", "S-1-5-32-544")
$LogFile = "C:\ProgramData\SysManage\logs\restart-helper.log"

function Write-HelperLog {
    param([string]$Message)
    $timestamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    try {
        "$timestamp - sysmanage-restart: $Message" | Out-File -FilePath $LogFile -Append -Encoding utf8
    } catch {
        Write-Host "sysmanage-restart: $Message"
    }
}

function Stop-WithRefusal {
    param([string]$Reason)
    Write-HelperLog "refused the restart request ${Request}: $Reason"
    try { Remove-Item -LiteralPath $Request -Force -ErrorAction Stop } catch {
        Write-HelperLog "could not remove ${Request}: $_"
    }
    exit 1
}

# OpenBAO unseal material escrow (28.5, 2026-12-22): every run writes the
# SHA-256 of OpenBAO's init.json -- the hash only, never the content -- for
# the server's warning that the operator's saved copy may be stale.  The
# server's request for a fresh one is only removed, never read.
$OpenBaoKeyFile = "C:\ProgramData\SysManage\openbao\init.json"
$Fingerprint = "C:\ProgramData\SysManage\openbao-unseal.sha256"
$FingerprintRequest = "C:\ProgramData\SysManage\openbao-fingerprint-request"
try {
    if (Test-Path -LiteralPath $FingerprintRequest) {
        Remove-Item -LiteralPath $FingerprintRequest -Force -ErrorAction Stop
    }
    $keyItem = Get-Item -LiteralPath $OpenBaoKeyFile -Force -ErrorAction SilentlyContinue
    if ($null -eq $keyItem -or $keyItem.PSIsContainer -or
        ($keyItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint)) {
        Remove-Item -LiteralPath $Fingerprint -Force -ErrorAction SilentlyContinue
    } else {
        $digest = (Get-FileHash -LiteralPath $OpenBaoKeyFile -Algorithm SHA256).Hash.ToLowerInvariant()
        $temp = "$Fingerprint.$([guid]::NewGuid().ToString('N'))"
        Set-Content -LiteralPath $temp -Value $digest -Encoding ascii -ErrorAction Stop
        Move-Item -LiteralPath $temp -Destination $Fingerprint -Force -ErrorAction Stop
    }
} catch {
    Write-HelperLog "could not write the OpenBAO fingerprint: $_"
}

# Nothing asked for: the common case, every minute.
if (-not (Test-Path -LiteralPath $Request)) {
    exit 0
}

try {
    $item = Get-Item -LiteralPath $Request -Force
} catch {
    Stop-WithRefusal "it cannot be read: $_"
}
if ($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
    Stop-WithRefusal "it is a symlink or junction"
}
if ($item.PSIsContainer) {
    Stop-WithRefusal "it is not a regular file"
}
try {
    $owner = (Get-Acl -LiteralPath $Request).GetOwner([System.Security.Principal.SecurityIdentifier]).Value
} catch {
    Stop-WithRefusal "its owner cannot be read: $_"
}
if ($TrustedOwners -notcontains $owner) {
    Stop-WithRefusal "it is owned by $owner, not by SYSTEM or Administrators"
}
if (((Get-Date) - $item.LastWriteTime).TotalMinutes -gt $MaxAgeMinutes) {
    Stop-WithRefusal "it is older than $MaxAgeMinutes minutes"
}

# Remove the request before restarting: the next run finds nothing, and a
# failed removal never turns into a restart loop.
try {
    Remove-Item -LiteralPath $Request -Force -ErrorAction Stop
} catch {
    Write-HelperLog "could not remove ${Request}; not restarting: $_"
    exit 1
}

Write-HelperLog "restarting $ServiceName (requested from the SysManage UI)"
try {
    Restart-Service -Name $ServiceName -Force -ErrorAction Stop
    Write-HelperLog "$ServiceName restarted"
    exit 0
} catch {
    Write-HelperLog "restarting $ServiceName failed: $_"
    exit 1
}
