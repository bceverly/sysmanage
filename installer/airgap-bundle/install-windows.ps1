# Copyright (c) 2024-2027 Bryan Everly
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
        create-service.ps1 and install-nginx.ps1 look before they download;
      * server, on a host with no PostgreSQL (no PostgreSQL service, no
        listener on port 5432, no configured database password): the EDB
        PostgreSQL binaries zip, held to its pinned SHA-256 and SHA-512 and
        every program and library to EnterpriseDB's Authenticode signature,
        installed in C:\Program Files\PostgreSQL\<major> and initialized
        (UTF-8, built-in C.UTF-8 locale, scram-sha-256, localhost only) as
        the postgresql-x64-<major> service (NetworkService).  It creates the
        sysmanage role and database with a generated password, which goes
        into sysmanage.yaml's registry.password once the MSI has written the
        file; then it migrates the database and starts the server.  The
        postgres superuser's generated password is kept in
        C:\ProgramData\SysManage\postgresql\superuser-password.txt
        (SYSTEM and Administrators only).  EnterpriseDB publishes no ARM64
        build, so an ARM64 host runs the x64 one under Windows' x64
        emulation (Windows 11 / Windows Server 2025), with the x64 Visual C++
        runtime; an ARM64 Windows without x64 emulation is told to install
        PostgreSQL itself.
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

# The PostgreSQL the media carry (EnterpriseDB's Windows x64 binaries zip).
# scripts/buildAirGapBundle.sh reads these three lines too and refuses a
# download that does not match: keep the form `$Name = "value"`.
$PgZipName = "postgresql-18.7-1-windows-x64-binaries.zip"
$PgZipSha256 = "ead0bbc27fb678fa24dcf86b738981323042abd073c744103bf7f3aed23f9a33"
$PgZipSha512 = "c9f7ed2a9218273651f3ed2e209eeab972c16d7ad9b96c01eafafe2c5fa4c393d2f6ceafadc74ef94475c295a61a5793ea4b28c5e2348ee0a53257d41f3f4fa1"
$PgMajor = "18"
$PgService = "postgresql-x64-$PgMajor"
$PgSigner = "O=EnterpriseDB Corporation"
$ServerConfig = "C:\ProgramData\SysManage\sysmanage.yaml"
# Well-known SIDs: names are translated on non-English Windows.
$SidSystem = "*S-1-5-18"
$SidAdmins = "*S-1-5-32-544"
$SidNetworkService = "*S-1-5-20"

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

# True when this Windows runs x64 programs (always on x64; on ARM64 only
# with x64 emulation, Windows 11 / Windows Server 2025 and later).
function Test-X64Emulation {
    if ($env:PROCESSOR_ARCHITECTURE -eq "AMD64") { return $true }
    try {
        Add-Type -Namespace SysManageAirGap -Name Wow64 -MemberDefinition @"
[System.Runtime.InteropServices.DllImport("kernel32.dll", SetLastError = true)]
public static extern int IsWow64GuestMachineSupported(ushort machine, out bool supported);
"@ -ErrorAction SilentlyContinue
        $supported = $false
        # 0x8664: IMAGE_FILE_MACHINE_AMD64.
        if ([SysManageAirGap.Wow64]::IsWow64GuestMachineSupported(0x8664, [ref]$supported) -eq 0) {
            return $supported
        }
    } catch {
        Write-Step "Could not ask Windows about x64 emulation ($($_.Exception.Message)); judging by its build."
    }
    return ([System.Environment]::OSVersion.Version.Build -ge 22000)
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

function New-Secret {
    # 32 hex characters from the system's CSPRNG: no quoting is ever needed.
    $bytes = New-Object byte[] 16
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    return -join ($bytes | ForEach-Object { $_.ToString("x2") })
}

function Set-PrivateAcl([string]$Path, [string[]]$Extra = @()) {
    # SYSTEM and Administrators (plus $Extra, each "SID:rights") only.
    $grants = @("${SidSystem}:(OI)(CI)F", "${SidAdmins}:(OI)(CI)F") + $Extra
    & icacls.exe $Path /inheritance:r /grant:r @grants /Q | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "could not restrict access to $Path" }
}

# registry.password in sysmanage.yaml ($null when there is no such file or
# line); the legacy database: block counts too.
function Get-ConfiguredDbPassword {
    if (-not (Test-Path $ServerConfig)) { return $null }
    $block = ""
    foreach ($line in Get-Content -Path $ServerConfig) {
        if ($line -match '^([A-Za-z_]+):') { $block = $Matches[1]; continue }
        if ($block -in @("registry", "database") -and $line -match '^\s+password:\s*["'']?([^"''#]*)') {
            return $Matches[1].Trim()
        }
    }
    return $null
}

function Test-Placeholder([string]$Value) {
    return (-not $Value) -or $Value.ToUpperInvariant().StartsWith("CHANGE_ME")
}

# Why PostgreSQL must not be installed here ($null: install it).
function Get-PostgreSQLPresence {
    $service = Get-CimInstance -ClassName Win32_Service -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -like "postgresql*" -or $_.PathName -match '(?i)\\(pg_ctl|postgres)\.exe' } |
        Select-Object -First 1
    if ($service) { return "a PostgreSQL service is installed ($($service.Name))" }
    if (Get-NetTCPConnection -LocalPort 5432 -State Listen -ErrorAction SilentlyContinue) {
        return "something already listens on port 5432"
    }
    if (-not (Test-Placeholder (Get-ConfiguredDbPassword))) {
        return "$ServerConfig already names a database password"
    }
    return $null
}

function Test-PgSignatures([string]$Root) {
    $files = @(Get-ChildItem -Path (Join-Path $Root "bin"), (Join-Path $Root "lib") -Recurse -File -Include *.exe, *.dll)
    if ($files.Count -eq 0) { throw "no PostgreSQL programs under $Root" }
    foreach ($file in $files) {
        $signature = Get-AuthenticodeSignature -FilePath $file.FullName
        if ($signature.Status -ne "Valid" -or $signature.SignerCertificate.Subject -notmatch "(^|, )$PgSigner(,|$)") {
            throw "$($file.Name) is not validly signed by EnterpriseDB Corporation ($($signature.Status)); PostgreSQL not installed."
        }
    }
    Write-Step "Checked the EnterpriseDB signatures of $($files.Count) PostgreSQL programs and libraries."
}

function Expand-PgZip([string]$Zip, [string]$Target) {
    # Only what the server runs: bin, lib and share (not pgAdmin, StackBuilder,
    # the documentation or the headers).
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $archive = [System.IO.Compression.ZipFile]::OpenRead($Zip)
    try {
        $root = [System.IO.Path]::GetFullPath($Target)
        foreach ($entry in $archive.Entries) {
            if ($entry.FullName -notmatch '^pgsql/(bin|lib|share)/' -or $entry.FullName.EndsWith("/")) { continue }
            $dest = [System.IO.Path]::GetFullPath((Join-Path $Target $entry.FullName.Substring(6)))
            if (-not $dest.StartsWith($root, [System.StringComparison]::OrdinalIgnoreCase)) {
                throw "refusing a zip entry outside the target: $($entry.FullName)"
            }
            New-Item -ItemType Directory -Path (Split-Path -Parent $dest) -Force | Out-Null
            [System.IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $dest, $true)
        }
    } finally { $archive.Dispose() }
}

# A native program, its output shown.  Windows PowerShell 5.1 turns each
# stderr line of a native program into an error record, which "Stop" would
# make fatal: "Continue" while it runs, its exit code decides.
function Invoke-Native([string]$Exe, [string[]]$Arguments, [string]$InputText = $null) {
    $saved = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        if ($InputText) {
            $InputText | & $Exe @Arguments 2>&1 | ForEach-Object { "$_" } | Out-Host
        } else {
            & $Exe @Arguments 2>&1 | ForEach-Object { "$_" } | Out-Host
        }
        return $LASTEXITCODE
    } finally { $ErrorActionPreference = $saved }
}

function Invoke-Pg([string]$Exe, [string[]]$Arguments) {
    $code = Invoke-Native $Exe $Arguments
    if ($code -ne 0) { throw "$(Split-Path -Leaf $Exe) exited with $code." }
}

# Installs and initializes PostgreSQL from the media; returns the sysmanage
# role's password, or $null when nothing was installed.
function Install-PostgreSQL([string]$Arch) {
    $why = Get-PostgreSQLPresence
    if ($why) {
        Write-Step "PostgreSQL not installed from the media: $why."
        return $null
    }
    $zip = Join-Path $Media $PgZipName
    if (-not (Test-Path $zip)) {
        Write-Step "WARNING: this host has no PostgreSQL and the media carry none; install one, then set registry.password in $ServerConfig."
        return $null
    }
    if ($Arch -eq "arm64") {
        # EnterpriseDB publishes no ARM64 build: ARM64 Windows runs its x64
        # build under the system's x64 emulation (Windows 11 and Windows
        # Server 2025 on ARM64), with the x64 Visual C++ runtime beside the
        # ARM64 one.  The same pins and EnterpriseDB signatures apply.
        if (-not (Test-X64Emulation)) {
            Write-Step "WARNING: this ARM64 Windows cannot run x64 programs (x64 emulation needs Windows 11 or Windows Server 2025), and EnterpriseDB publishes no ARM64 PostgreSQL; install one, then set registry.password in $ServerConfig."
            return $null
        }
        Write-Step "ARM64: installing EnterpriseDB's x64 PostgreSQL, which runs under Windows' x64 emulation."
        Install-VcRuntime "x64"
    }
    Write-Step "Checking $PgZipName against its pinned SHA-256 and SHA-512..."
    if ((Get-FileHash -Path $zip -Algorithm SHA256).Hash.ToLowerInvariant() -ne $PgZipSha256 -or
        (Get-FileHash -Path $zip -Algorithm SHA512).Hash.ToLowerInvariant() -ne $PgZipSha512) {
        throw "$PgZipName does not match its pinned SHA-256 and SHA-512; not installing it."
    }
    $pgHome = Join-Path $env:ProgramFiles "PostgreSQL\$PgMajor"
    $data = Join-Path $pgHome "data"
    if (Test-Path $data) { throw "$data already exists; not initializing over it." }
    Write-Step "Installing PostgreSQL $PgMajor in $pgHome..."
    Expand-PgZip $zip $pgHome
    Test-PgSignatures $pgHome
    $bin = Join-Path $pgHome "bin"

    $secrets = "C:\ProgramData\SysManage\postgresql"
    New-Item -ItemType Directory -Path $secrets -Force | Out-Null
    Set-PrivateAcl $secrets
    $superFile = Join-Path $secrets "superuser-password.txt"
    $superPassword = New-Secret
    Set-Content -Path $superFile -Value $superPassword -Encoding ascii -NoNewline

    # initdb drops the Administrators group from its token (PostgreSQL will
    # not run with administrative rights), so for its run this user is
    # granted the data directory and a copy of the password file by name;
    # both grants go again right after.  The service runs as NetworkService.
    $me = "*" + [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    New-Item -ItemType Directory -Path $data -Force | Out-Null
    Set-PrivateAcl $data @("${SidNetworkService}:(OI)(CI)F", "${me}:(OI)(CI)F")
    $pwDir = Join-Path $pgHome "initdb-pw"
    New-Item -ItemType Directory -Path $pwDir -Force | Out-Null
    Set-PrivateAcl $pwDir @("${me}:(OI)(CI)R")
    $pwFile = Join-Path $pwDir "pw.txt"
    Set-Content -Path $pwFile -Value $superPassword -Encoding ascii -NoNewline
    try {
        Invoke-Pg (Join-Path $bin "initdb.exe") @("-D", $data, "-U", "postgres", "--pwfile=$pwFile",
            "-A", "scram-sha-256", "-E", "UTF8", "--locale=C", "--locale-provider=builtin",
            "--builtin-locale=C.UTF-8")
    } finally {
        Remove-Item -Path $pwDir -Recurse -Force -ErrorAction SilentlyContinue
    }
    & icacls.exe $data /remove:g $me /T /C /Q | Out-Null
    Add-Content -Path (Join-Path $data "postgresql.conf") -Value "listen_addresses = 'localhost'" -Encoding ascii
    Invoke-Pg (Join-Path $bin "pg_ctl.exe") @("register", "-N", $PgService, "-U", "NT AUTHORITY\NetworkService",
        "-D", $data, "-S", "auto", "-w")
    Start-Service -Name $PgService
    for ($i = 0; $i -lt 30; $i++) {
        if ((Invoke-Native (Join-Path $bin "pg_isready.exe") @("-q", "-h", "127.0.0.1", "-p", "5432")) -eq 0) { break }
        Start-Sleep -Seconds 2
    }

    $password = New-Secret
    $env:PGPASSWORD = $superPassword
    try {
        $sql = "CREATE ROLE sysmanage LOGIN PASSWORD '$password';`nCREATE DATABASE sysmanage OWNER sysmanage ENCODING 'UTF8';"
        $code = Invoke-Native (Join-Path $bin "psql.exe") @("-X", "-q", "-v", "ON_ERROR_STOP=1", "-h", "127.0.0.1",
            "-U", "postgres", "-d", "postgres") $sql
        if ($code -ne 0) { throw "creating the sysmanage role and database failed (psql exit $code)." }
    } finally {
        Remove-Item Env:\PGPASSWORD -ErrorAction SilentlyContinue
    }
    Write-Step "PostgreSQL $PgMajor is running as $PgService; database sysmanage created."
    Write-Step "The postgres superuser's password is in $superFile."
    return $password
}

# After the MSI: the generated password into registry.password (only while it
# is still the example's placeholder), then migrate and start the server.
function Complete-ServerDatabase([string]$Password, [string]$InstallDir) {
    if (-not (Test-Path $ServerConfig)) {
        Write-Step "WARNING: $ServerConfig was not written; set registry.password there to the sysmanage role's password."
        return
    }
    $lines = [System.Collections.Generic.List[string]](Get-Content -Path $ServerConfig)
    $block = ""
    $done = $false
    for ($i = 0; $i -lt $lines.Count; $i++) {
        if ($lines[$i] -match '^([A-Za-z_]+):') { $block = $Matches[1]; continue }
        if ($block -eq "registry" -and $lines[$i] -match '^(\s+)password:\s*["'']?([^"''#]*)') {
            if (-not (Test-Placeholder $Matches[2].Trim())) {
                Write-Step "WARNING: registry.password in $ServerConfig is already set; left as is."
                return
            }
            $lines[$i] = "$($Matches[1])password: `"$Password`"   # generated by the air-gap installer"
            $done = $true
            break
        }
    }
    if (-not $done) {
        Write-Step "WARNING: no registry.password line in $ServerConfig; set it to the sysmanage role's password."
        return
    }
    [System.IO.File]::WriteAllLines($ServerConfig, $lines)
    Write-Step "Wrote the database password to registry.password in $ServerConfig."

    $python = Join-Path $InstallDir ".venv\Scripts\python.exe"
    $migrate = Join-Path $InstallDir "scripts\sysmanage_migrate.py"
    if (-not (Test-Path $python) -or -not (Test-Path $migrate)) {
        Write-Step "WARNING: the server's environment is not there; migrate and start it by hand."
        return
    }
    $env:SYSMANAGE_CONFIG_PATH = $ServerConfig
    Push-Location $InstallDir
    try {
        $code = Invoke-Native $python @($migrate)
        if ($code -ne 0) { throw "the database migration failed (exit $code)." }
    } finally { Pop-Location }
    $nssm = Join-Path $InstallDir "nssm.exe"
    if (Test-Path $nssm) {
        # Started at boot, after PostgreSQL.
        & $nssm set SysManageServer DependOnService $PgService | Out-Null
        & $nssm set SysManageServer Start SERVICE_AUTO_START | Out-Null
    }
    Start-Service -Name SysManageServer
    Write-Step "Database migrated; SysManageServer started."
    Write-Step "Next: put a TLS certificate in C:\ProgramData\SysManage\tls (server.crt, server.key), then Start-Service SysManageNginx."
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
$dbPassword = $null
if ($found.Product -eq "agent") {
    $installDir = Join-Path $env:ProgramFiles "SysManage Agent"
    $copied = Initialize-Agent $arch $installDir
} else {
    $installDir = Join-Path $env:ProgramFiles "SysManage Server"
    Initialize-Server $arch $installDir
    $dbPassword = Install-PostgreSQL $arch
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
if ($found.Product -eq "server" -and $dbPassword) {
    Complete-ServerDatabase $dbPassword $installDir
}
Write-Step "Done (MSI exit $($msi.ExitCode)); MSI log: $log"
if ($found.Product -eq "agent") {
    Write-Step "Next: set server.url in C:\ProgramData\SysManage\sysmanage-agent.yaml, then Restart-Service SysManageAgent."
}
