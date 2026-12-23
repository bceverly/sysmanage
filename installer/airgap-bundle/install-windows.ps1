# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

<#
.SYNOPSIS
    Installs SysManage (server or agent) on Windows from the air-gap media,
    with no network.

.DESCRIPTION
    Run from the media's windows folder in an elevated PowerShell:

        powershell -ExecutionPolicy Bypass -File D:\windows\install-windows.ps1

    It puts in place what the MSI would otherwise download, then runs the MSI
    for this processor (x64 or ARM64):
      * the Visual C++ runtime (vc_redist.<arch>.exe), when it is not
        installed, after checking its Authenticode signature is valid and by
        Microsoft Corporation;
      * agent: the wheel set for this processor (wheels-<arch>), copied to
        the install folder's wheels folder, which the MSI's install.ps1
        installs from with --no-index (each file still held to both digests
        in requirements-lock.txt).  Removed again once the agent's
        environment is built, so a later online upgrade is not held to
        these files;
      * server: OpenBAO (openbao\bao.exe, openbao\arm64\bao.exe on ARM) and
        nginx-<version>.zip, copied to the install folder, where the MSI's
        create-service.ps1 and install-nginx.ps1 look before they download.
    The MSI's log goes to %TEMP%\sysmanage-airgap-msi.log.
#>

[CmdletBinding()]
param(
    # Which product's MSI to run when the folder holds both.
    [ValidateSet("", "server", "agent")]
    [string]$Product = ""
)

$ErrorActionPreference = "Stop"
$Media = $PSScriptRoot

function Write-Step([string]$Message) {
    Write-Host "[air-gap] $Message"
}

function Get-Arch {
    switch ($env:PROCESSOR_ARCHITECTURE) {
        "ARM64" { return "arm64" }
        "AMD64" { return "x64" }
        default { throw "This processor ($env:PROCESSOR_ARCHITECTURE) has no SysManage MSI." }
    }
}

function Find-Msi([string]$Arch, [string]$Want) {
    $all = Get-ChildItem -Path $Media -Filter "*-windows-$Arch.msi" |
        Where-Object { $_.Name -notlike "*canary*" }
    $agent = @($all | Where-Object { $_.Name -like "sysmanage-agent-*" })
    $server = @($all | Where-Object { $_.Name -notlike "sysmanage-agent-*" })
    if ($Want -eq "agent" -or ($Want -eq "" -and $agent.Count -gt 0 -and $server.Count -eq 0)) {
        if ($agent.Count -eq 0) { throw "No agent MSI for $Arch in $Media." }
        return @{ Product = "agent"; Msi = $agent[0].FullName }
    }
    if ($Want -eq "server" -or ($Want -eq "" -and $server.Count -gt 0 -and $agent.Count -eq 0)) {
        if ($server.Count -eq 0) { throw "No server MSI for $Arch in $Media." }
        return @{ Product = "server"; Msi = $server[0].FullName }
    }
    throw "No single MSI for $Arch in ${Media}: give -Product server or -Product agent."
}

function Test-VcRuntime([string]$Arch) {
    foreach ($key in @(
        "HKLM:\SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes\$Arch",
        "HKLM:\SOFTWARE\WOW6432Node\Microsoft\VisualStudio\14.0\VC\Runtimes\$Arch"
    )) {
        $value = Get-ItemProperty -Path $key -ErrorAction SilentlyContinue
        if ($value -and $value.Installed -eq 1) { return $true }
    }
    return $false
}

function Install-VcRuntime([string]$Arch) {
    if (Test-VcRuntime $Arch) {
        Write-Step "Visual C++ runtime ($Arch) already installed."
        return
    }
    $exe = Join-Path $Media "vc_redist.$Arch.exe"
    if (-not (Test-Path $exe)) {
        Write-Step "WARNING: the Visual C++ runtime is not installed and the media carry no vc_redist.$Arch.exe."
        return
    }
    # aka.ms always serves the current build, so there is no digest to pin:
    # the signature is what vouches for the file.
    $signature = Get-AuthenticodeSignature -FilePath $exe
    if ($signature.Status -ne "Valid" -or $signature.SignerCertificate.Subject -notlike "*O=Microsoft Corporation*") {
        throw "vc_redist.$Arch.exe is not validly signed by Microsoft Corporation ($($signature.Status)); not running it."
    }
    Write-Step "Installing the Visual C++ runtime ($Arch) from the media..."
    $run = Start-Process -FilePath $exe -ArgumentList "/install", "/quiet", "/norestart" -Wait -PassThru
    # 3010: installed, restart pending; 1638: a newer version is installed.
    if ($run.ExitCode -notin @(0, 3010, 1638)) {
        throw "vc_redist.$Arch.exe exited with $($run.ExitCode)."
    }
}

function Copy-Fresh([string]$From, [string]$To) {
    if (Test-Path $To) { Remove-Item -Path $To -Recurse -Force }
    New-Item -ItemType Directory -Path $To -Force | Out-Null
    Copy-Item -Path (Join-Path $From "*") -Destination $To -Recurse -Force
}

function Initialize-Agent([string]$Arch, [string]$InstallDir) {
    $wheels = Join-Path $Media "wheels-$Arch"
    if (-not (Test-Path $wheels)) {
        Write-Step "WARNING: no wheels-$Arch on the media; the MSI will try PyPI."
        return $null
    }
    $target = Join-Path $InstallDir "wheels"
    Copy-Fresh $wheels $target
    $count = @(Get-ChildItem -Path $target -Filter "*.whl").Count
    Write-Step "Copied $count wheels to $target."
    return $target
}

function Initialize-Server([string]$Arch, [string]$InstallDir) {
    New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null
    $bao = Join-Path $Media "openbao\bao.exe"
    if ($Arch -eq "arm64") { $bao = Join-Path $Media "openbao\arm64\bao.exe" }
    if (Test-Path $bao) {
        Copy-Item -Path $bao -Destination (Join-Path $InstallDir "bao.exe") -Force
        Write-Step "Copied OpenBAO to $InstallDir."
    } else {
        Write-Step "WARNING: no OpenBAO for $Arch on the media."
    }
    $nginx = @(Get-ChildItem -Path $Media -Filter "nginx-*.zip")
    if ($nginx.Count -gt 0) {
        Copy-Item -Path $nginx[0].FullName -Destination $InstallDir -Force
        Write-Step "Copied $($nginx[0].Name) to $InstallDir."
    } else {
        Write-Step "WARNING: no nginx zip on the media."
    }
}

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "Run this from an elevated PowerShell (Run as administrator)."
}

$arch = Get-Arch
$found = Find-Msi $arch $Product
Write-Step "Installing $($found.Product) from $(Split-Path -Leaf $found.Msi) ($arch)."
Install-VcRuntime $arch

$copied = $null
if ($found.Product -eq "agent") {
    $installDir = Join-Path $env:ProgramFiles "SysManage Agent"
    $copied = Initialize-Agent $arch $installDir
} else {
    $installDir = Join-Path $env:ProgramFiles "SysManage Server"
    Initialize-Server $arch $installDir
}

$log = Join-Path $env:TEMP "sysmanage-airgap-msi.log"
$msi = Start-Process -FilePath "msiexec.exe" -ArgumentList "/i", "`"$($found.Msi)`"", "/qn", "/norestart", "/l*v", "`"$log`"" -Wait -PassThru
if ($msi.ExitCode -notin @(0, 3010)) {
    Write-Step "The MSI exited with $($msi.ExitCode); its log: $log"
    exit $msi.ExitCode
}
if ($copied) {
    # Kept when the agent's environment is not there yet (the MSI can finish
    # in a scheduled task after it exits): that run needs the wheels too.
    if (Test-Path (Join-Path $installDir ".venv\Scripts\python.exe")) {
        Remove-Item -Path $copied -Recurse -Force -ErrorAction SilentlyContinue
    } else {
        Write-Step "Kept ${copied}: the agent's environment is not built yet."
    }
}
Write-Step "Done (MSI exit $($msi.ExitCode)); MSI log: $log"
if ($found.Product -eq "agent") {
    Write-Step "Next: set server.url in C:\ProgramData\SysManage\sysmanage-agent.yaml, then Restart-Service SysManageAgent."
}
