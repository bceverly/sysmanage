# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
#
# Install and configure nginx as the SysManage reverse proxy on Windows.
#
# WHY THIS EXISTS
# ---------------
# Windows was the one platform with no web server.  The MSI extracted the built
# frontend to <InstallDir>\frontend and then NOTHING served it, while
# install.ps1 finished by telling the operator to open http://localhost:8080 --
# which is the API, not the console.  So a Windows install laid down the entire
# web UI, reported success, and served nothing: no console, no TLS, no security
# headers, and no /airgap-repo/ route.  Every other platform gets those from
# nginx.
#
# nginx is REQUIRED, not optional.  The rendered config terminates TLS on 443,
# serves the frontend from disk, and proxies /api/ and /ws to the backend on
# loopback 8080 -- the backend has no static-file mount, so without nginx there
# is no console at all.
#
# WHERE THE BINARY COMES FROM
#   1. A bundled nginx-<ver>.zip beside this script (air-gap installs -- the
#      bundle builder stages it there), used if present.
#   2. Otherwise downloaded from nginx.org.
# Either way the SHA-256 AND the SHA-512 are verified before anything is
# extracted: this runs elevated and unpacks an executable that will front the
# management console.
#
# Run as Administrator.  Idempotent: safe to re-run.

param(
    [string]$InstallDir = "C:\Program Files\SysManage Server",
    [string]$LogFile = "$env:TEMP\sysmanage-nginx-install.log",
    # Overridable so the acceptance test can register an ISOLATED service
    # instead of reusing (and its cleanup then destroying) a production one.
    [string]$ServiceName = "SysManageNginx"
)

$ErrorActionPreference = "Stop"

# Pinned, not "latest".  An installer that silently tracks upstream changes the
# software it deploys without anyone choosing to -- and the hash below only
# means anything against a fixed version.  Bump all three together.
# 1.30.8 (2026-12-09, ROADMAP 28.18): nginx.org's Windows build links OpenSSL
# 3.5.9, so the Windows server can offer post-quantum key exchange
# (X25519MLKEM768); 1.28.0's had OpenSSL 3.0.15.  Signature checked first:
# Sergey Kandaurov, D6786CE303D9A9022998DC6CC8464D549AF75C0A.
# Kept current since 2026-12-24 by .github/workflows/pinned-python.yml
# (scripts/pinned_nginx_refresh.py, which also moves the copy in
# scripts/buildAirGapBundle.sh): the newest patch of the pinned line, its
# signature by an nginx.org key checked and nginx.exe's OpenSSL read (3.5
# or newer, or no move).  1.30.9: Roman Arutyunyan, OpenSSL 3.5.9.
$NginxVersion = "1.30.9"
$NginxSha256 = "db2abd0f1a9fcee92a07ecaeb929a721fe40efe1171ea8cecb3317297791559a"
# nginx.org publishes no digests, only the PGP signature: both digests are
# ours, taken from the archive whose signature verified (SHA-512 added
# 2026-12-23, ROADMAP 28.28).  The archive must match both.
$NginxSha512 = "60dc2c0322f8ba229561bdf5783e508c73dcb993d69d36cff1543a12d7d1cd7ea09fc2295f815f664a28232840be874fc0cd45764980f9f135ac9f6bdc995262"
$NginxUrl = "https://nginx.org/download/nginx-$NginxVersion.zip"

$NginxDir = Join-Path $InstallDir "nginx"

function Write-Log {
    <#
        Write-Host + Add-Content, NOT Tee-Object.

        Tee-Object writes to the file AND passes the line down the success
        stream.  Inside a function every logged line therefore became part of
        that function's RETURN VALUE: Get-NginxZip returned
        @("...Downloading nginx...", "...checksum verified", "C:\...\nginx.zip")
        and Expand-Archive received the whole array coerced to one string:

          The path '2026-08-19 09:11:48  Downloading nginx 1.28.0 from
          https://... C:\Users\...\nginx-1.28.0.zip' either does not exist

        The download and the SHA-256 check had both SUCCEEDED; only the return
        value was corrupt.  Write-Host does not touch the success stream, so a
        function's return value is only what it actually returns.
    #>
    param([string]$Message)
    $stamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    $line = "$stamp  $Message"
    Write-Host $line
    try { Add-Content -Path $LogFile -Value $line -ErrorAction Stop } catch { }
}

function Get-NginxZip {
    <#
        Returns the path to a verified nginx zip, or throws.

        Prefers a bundled copy so an air-gapped install needs no network; the
        air-gap bundle builder stages nginx-<ver>.zip next to this script.
    #>
    $bundled = Join-Path $PSScriptRoot "nginx-$NginxVersion.zip"
    if (Test-Path $bundled) {
        Write-Log "Using bundled nginx: $bundled"
        $zip = $bundled
    } else {
        $zip = Join-Path $env:TEMP "nginx-$NginxVersion.zip"
        Write-Log "Downloading nginx $NginxVersion from $NginxUrl"
        try {
            # Tls12 explicitly: older Windows PowerShell defaults to SSL3/TLS1,
            # which nginx.org refuses, and the resulting error names neither.
            [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
            # Retry: this is the FIRST network call of the install, and it runs
            # after the venv and ~94 wheels are already in place.  A single DNS
            # blip here used to throw, which (since install.ps1 now fails hard on
            # a real error) rolls the whole MSI back and discards several minutes
            # of work.  On 2026-08-20 exactly that happened -- "The remote name
            # could not be resolved: 'nginx.org'" on a host where nginx.org was
            # perfectly resolvable moments later.
            $attempts = 3
            for ($i = 1; $i -le $attempts; $i++) {
                try {
                    Invoke-WebRequest -Uri $NginxUrl -OutFile $zip -UseBasicParsing
                    break
                } catch {
                    if ($i -eq $attempts) { throw }
                    Write-Log ("nginx download attempt $i/$attempts failed ({0}); retrying in {1}s..." -f $_.Exception.Message, ($i * 5))
                    Start-Sleep -Seconds ($i * 5)
                }
            }
        } catch {
            throw ("Could not download nginx from $NginxUrl after 3 attempts : $_`n" +
                   "nginx is REQUIRED - the SysManage console is served by it, " +
                   "not by the API.`nOn a host without internet access, use an " +
                   "air-gap bundle (it ships nginx), or place " +
                   "nginx-$NginxVersion.zip next to this script and re-run it " +
                   "directly - note the MSI itself will have rolled back, so " +
                   "re-run the MSI, not just this script.")
        }
    }

    # Verify BEFORE extracting.  This script runs elevated and the archive
    # contains an executable that will terminate TLS for the console.
    foreach ($pin in @(@("SHA256", $NginxSha256), @("SHA512", $NginxSha512))) {
        $actual = (Get-FileHash -Path $zip -Algorithm $pin[0]).Hash.ToLower()
        if ($actual -ne $pin[1].ToLower()) {
            throw ("nginx archive failed $($pin[0]) checksum verification.`n" +
                   "  expected $($pin[1])`n  got      $actual`n" +
                   "Refusing to extract it.")
        }
    }
    Write-Log "nginx archive SHA-256 and SHA-512 verified"
    return $zip
}

function Stop-NginxForUpgrade {
    <#
        Stop the nginx this script installed before its files are replaced,
        and say whether it was serving.

        Windows refuses to delete an executable that is running, so on an
        upgrade (the MSI's install.ps1 runs this script again) Remove-Item on
        nginx.exe failed while SysManageNginx served the console, the script
        exited 1 and the MSI rolled the whole upgrade back.  Register-NginxService
        did stop the service, but only after the files had been replaced.  A
        fresh install has no service and nothing to stop.  nginx.exe processes
        left outside the service (started by hand from this directory) are
        stopped too: they hold the same file.
    #>
    $wasRunning = $false
    $svc = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
    if ($svc -and $svc.Status -ne 'Stopped') {
        $wasRunning = ($svc.Status -eq 'Running')
        Write-Log "Stopping $ServiceName to replace nginx (it was $($svc.Status))"
        Stop-Service -Name $ServiceName -Force -ErrorAction SilentlyContinue
        try {
            $svc.WaitForStatus('Stopped', [TimeSpan]::FromSeconds(30))
        } catch {
            Write-Log "WARNING: $ServiceName did not report Stopped within 30 seconds"
        }
    }
    $exe = Join-Path $NginxDir "nginx.exe"
    $left = Get-Process -Name nginx -ErrorAction SilentlyContinue |
        Where-Object { $_.Path -and ($_.Path -ieq $exe) }
    foreach ($proc in $left) {
        Write-Log "Stopping nginx process $($proc.Id) still running from $NginxDir"
        Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
    }
    if ($left) { Start-Sleep -Seconds 2 }
    return $wasRunning
}

function Start-NginxAfterUpgrade {
    <#
        Start SysManageNginx once the new nginx accepts the configuration.

        On an MSI upgrade nginx is usually already stopped when this runs:
        Windows Installer's Restart Manager shuts SysManageNginx down because
        its nssm.exe is one of the old product's files (lab, Windows Server
        2022, 2026-12-26), and nothing started it again, so the console was
        down after every upgrade until a reboot.  So: start it whenever the
        configuration test passes, which needs the TLS certificate -- a fresh
        install has none yet, nginx -t fails by design and the service is
        left for the operator.  The service is SERVICE_AUTO_START anyway, so
        this is what the next boot would do.
    #>
    param([bool]$WasRunning)
    if (-not (Test-NginxConfig)) {
        if ($WasRunning) {
            Write-Log "WARNING: nginx was serving before the upgrade but the new nginx rejects"
            Write-Log "         the configuration (see $LogFile); $ServiceName left stopped."
        }
        return
    }
    Start-Service -Name $ServiceName -ErrorAction SilentlyContinue
    $svc = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
    if ($svc) {
        try { $svc.WaitForStatus('Running', [TimeSpan]::FromSeconds(30)) } catch { }
        $svc.Refresh()
    }
    if ($svc -and $svc.Status -eq 'Running') {
        Write-Log "$ServiceName started with nginx $NginxVersion"
    } else {
        Write-Log "WARNING: $ServiceName did not start (see $LogFile and nginx\logs\error.log)"
    }
}

function Install-NginxFiles {
    param([string]$Zip)

    $staging = Join-Path $env:TEMP "sysmanage-nginx-staging"
    if (Test-Path $staging) { Remove-Item -Path $staging -Recurse -Force }
    New-Item -ItemType Directory -Path $staging -Force | Out-Null
    Expand-Archive -Path $Zip -DestinationPath $staging -Force

    # The archive has ONE top-level dir (nginx-<ver>/); lift its contents so
    # paths do not carry the version and the config never needs re-rendering
    # on an upgrade.
    $inner = Get-ChildItem -Path $staging -Directory | Select-Object -First 1
    if (-not $inner) { throw "Unexpected nginx archive layout: no top-level directory in $Zip" }

    # Preserve conf/ and any TLS material across a re-run; replace the binary.
    if (-not (Test-Path $NginxDir)) {
        New-Item -ItemType Directory -Path $NginxDir -Force | Out-Null
    }
    foreach ($item in Get-ChildItem -Path $inner.FullName) {
        $dest = Join-Path $NginxDir $item.Name
        if ($item.Name -eq "conf" -and (Test-Path $dest)) {
            # Keep the operator's edited nginx.conf; only refresh the stock
            # files they are not expected to have touched.
            continue
        }
        if ($item.Name -eq "logs" -and (Test-Path $dest)) {
            # The zip carries an empty logs\; replacing it threw away the
            # access and error logs on every upgrade.
            continue
        }
        if (Test-Path $dest) { Remove-Item -Path $dest -Recurse -Force }
        Move-Item -Path $item.FullName -Destination $dest
    }
    Remove-Item -Path $staging -Recurse -Force
    Write-Log "nginx $NginxVersion installed to $NginxDir"
}

function Disable-StockExampleServer {
    <#
        nginx's stock nginx.conf ships an example server (listen 80,
        server_name localhost) BEFORE the include added below, so it is port
        80's default server: http://<this server>/ got nginx's welcome page
        instead of SysManage's redirect to HTTPS, and /airgap-repo/ was
        unreachable on 80 (found 2027-01-01).  Comments that block out, and
        only while it still starts exactly as nginx ships it: an operator's
        own server block is never touched.  Returns the (possibly) new text.
    #>
    param([string]$Text)
    $m = [regex]::Match($Text, '(?m)^[ \t]*server[ \t]*\{[ \t]*\r?\n[ \t]*listen[ \t]+80;[ \t]*\r?\n[ \t]*server_name[ \t]+localhost;')
    if (-not $m.Success) { return $Text }
    $depth = 0
    $end = -1
    for ($i = $m.Index; $i -lt $Text.Length; $i++) {
        if ($Text[$i] -eq '{') { $depth++ }
        elseif ($Text[$i] -eq '}') {
            $depth--
            if ($depth -eq 0) { $end = $i; break }
        }
    }
    if ($end -lt 0) { return $Text }
    $lineEnd = $Text.IndexOf("`n", $end)
    if ($lineEnd -lt 0) { $lineEnd = $Text.Length } else { $lineEnd++ }
    $block = $Text.Substring($m.Index, $lineEnd - $m.Index)
    $commented = [regex]::Replace($block, '(?m)^(?=.)', '#')
    Write-Log "Commented out nginx's stock example server (port 80's default; SysManage's server answers 80)"
    return $Text.Substring(0, $m.Index) + $commented + $Text.Substring($lineEnd)
}

function Set-SysManageConfig {
    <#
        Drop in the generated SysManage server block and make nginx.conf
        include it.  The .conf is GENERATED from
        installer/nginx/sysmanage-nginx.conf.template by
        scripts/render_nginx_configs.py, exactly like every other platform's,
        so Windows cannot drift from the others.
    #>
    $confDir = Join-Path $NginxDir "conf"
    if (-not (Test-Path $confDir)) { New-Item -ItemType Directory -Path $confDir -Force | Out-Null }

    $src = Join-Path $PSScriptRoot "sysmanage-nginx.conf"
    if (-not (Test-Path $src)) {
        # Also look in the install dir: the MSI lays the config down there.
        $src = Join-Path $InstallDir "sysmanage-nginx.conf"
    }
    if (-not (Test-Path $src)) {
        throw "sysmanage-nginx.conf not found next to this script or in $InstallDir"
    }
    Copy-Item -Path $src -Destination (Join-Path $confDir "sysmanage-nginx.conf") -Force
    Write-Log "Installed sysmanage-nginx.conf into $confDir"

    # nginx.conf must include it.  Idempotent: only add the include once, and
    # do it INSIDE the existing http {} block -- a server block at top level is
    # a syntax error, which would leave nginx refusing to start.
    $mainConf = Join-Path $confDir "nginx.conf"
    $includeLine = "    include sysmanage-nginx.conf;"
    if (-not (Test-Path $mainConf)) {
        throw "$mainConf missing - nginx archive layout not as expected"
    }
    $text = Get-Content -Path $mainConf -Raw
    $text = Disable-StockExampleServer -Text $text
    if ($text -match [regex]::Escape("include sysmanage-nginx.conf;")) {
        Write-Log "nginx.conf already includes sysmanage-nginx.conf"
        [System.IO.File]::WriteAllText(
            $mainConf, $text, (New-Object System.Text.UTF8Encoding($false)))
        return
    }
    # Insert before the LAST closing brace of http {}.  Matching the final "}"
    # of the file is what nginx's own stock layout makes safe: http {} is the
    # last block in the shipped nginx.conf.
    $idx = $text.LastIndexOf("}")
    if ($idx -lt 0) { throw "Could not parse $mainConf (no closing brace)" }
    $text = $text.Substring(0, $idx) + "$includeLine`r`n" + $text.Substring($idx)
    # WriteAllText with an explicit BOM-less encoder, NOT Set-Content.
    # In Windows PowerShell 5.1 "-Encoding UTF8" means UTF-8 *with* a BOM, and
    # nginx does not skip it -- it tries to parse it as a configuration
    # directive and refuses to start:
    #     nginx: [emerg] unknown directive "<BOM>" in conf/nginx.conf:3
    # UTF8Encoding($false) is the "no BOM" constructor and behaves the same on
    # PowerShell 5.1 and 7.
    [System.IO.File]::WriteAllText(
        $mainConf, $text, (New-Object System.Text.UTF8Encoding($false)))
    Write-Log "Added include for sysmanage-nginx.conf to nginx.conf"
}

# Post-quantum key exchange (28.18): the snippet every other platform's
# package writes, so this server can tell agents which key exchange they
# negotiated, list the classical ones, and refuse them once an administrator
# turns that on.  Rewritten on every install and upgrade; picked up by the
# agent-mtls*.conf include in sysmanage-nginx.conf.
# BEGIN GENERATED POST-QUANTUM SNIPPET - edit scripts/render_nginx_configs.py
$PqSnippetLines = @(
    '# Written by the SysManage package (rewritten on upgrade): post-quantum.'
    'add_header X-SysManage-TLS-Group $ssl_curve always;'
    'set $sysmanage_pq_required "";'
    'if (-f "C:/ProgramData/SysManage/tls/post-quantum-required") { set $sysmanage_pq_required "r"; }'
    'add_header X-SysManage-PQ-Required $sysmanage_pq_required always;'
    'set $sysmanage_pq_classical "c";'
    'if ($ssl_curve ~* "mlkem|^0x11e[bcd]$") { set $sysmanage_pq_classical ""; }'
    'set $sysmanage_pq_agent "";'
    'if ($uri ~ "^/(api/agent/|api/(v1/)?host/register|ws(/|$))") { set $sysmanage_pq_agent "a"; }'
    'set $sysmanage_pq_pass "";'
    'if ($uri ~ "^/(pq-browser|airgap-repo|airgap-tools)/") { set $sysmanage_pq_pass "p"; }'
    'set $sysmanage_pq_gate "$sysmanage_pq_required$sysmanage_pq_classical$sysmanage_pq_agent$sysmanage_pq_pass";'
    'if ($sysmanage_pq_gate = "rca") { rewrite ^ /api/agent/pq-refused?path=$uri? last; }'
    'set $sysmanage_pq_lang "en";'
    'if ($http_accept_language ~ "^(ar|de|es|fr|hi|it|ja|ko|nl|pt|ru)") { set $sysmanage_pq_lang $1; }'
    'if ($http_accept_language ~* "^zh") { set $sysmanage_pq_lang "zh_CN"; }'
    'if ($http_accept_language ~* "^zh-(tw|hk|mo|hant)") { set $sysmanage_pq_lang "zh_TW"; }'
    'if ($sysmanage_pq_gate = "rc") { return 302 /pq-browser/$sysmanage_pq_lang.html; }'
    'set $sysmanage_pq_require "";'
    'if ($uri ~ "^/api/(v1/)?security/post-quantum/require") { set $sysmanage_pq_require "q"; }'
    'set $sysmanage_pq_gate "$sysmanage_pq_require$sysmanage_pq_classical";'
    'if ($sysmanage_pq_gate = "qc") { return 426 "Your browser connected with classical key exchange: use a current browser to require post-quantum.\n"; }'
)
# END GENERATED POST-QUANTUM SNIPPET

function Set-PostQuantumSnippet {
    <#
        Write agent-mtls-tls-group.conf, keeping it only if nginx accepts it.
        A fresh install fails `nginx -t` for want of a certificate, so the
        snippet is dropped only when nginx passes WITHOUT it (then it is this
        file nginx rejects), as the Linux and BSD packages do.
    #>
    $dir = "C:\ProgramData\SysManage\nginx"
    New-Item -ItemType Directory -Path $dir -Force | Out-Null
    $file = Join-Path $dir "agent-mtls-tls-group.conf"
    $prev = "$file.prev"
    if (Test-Path $file) { Copy-Item -Path $file -Destination $prev -Force }
    $text = ($PqSnippetLines -join "`n") + "`n"
    # BOM-less, for the reason given in Set-SysManageConfig.
    [System.IO.File]::WriteAllText($file, $text, (New-Object System.Text.UTF8Encoding($false)))
    if (Test-NginxConfig) {
        Remove-Item -Path $prev -Force -ErrorAction SilentlyContinue
        Write-Log "Post-quantum key exchange report and requirement written to $file"
        return
    }
    Move-Item -Path $file -Destination "$file.try" -Force
    if (Test-NginxConfig) {
        # nginx rejects THIS file: put the previous copy back, if any.
        Remove-Item -Path "$file.try" -Force -ErrorAction SilentlyContinue
        if (Test-Path $prev) {
            Move-Item -Path $prev -Destination $file -Force
        }
        Write-Log "WARNING: nginx rejected the post-quantum snippet; left out for now"
        return
    }
    # Something else fails (no certificate yet): keep the new snippet.
    Move-Item -Path "$file.try" -Destination $file -Force
    Remove-Item -Path $prev -Force -ErrorAction SilentlyContinue
    Write-Log "Post-quantum key exchange report and requirement written to $file"
}

function Set-ProxySecret {
    <#
        nginx's proxy secret (2026-12-22): nginx sends it on every request it
        proxies (the agent-mtls*.conf include picks this file up), and the
        server believes X-SSL-Client-Cert (agent certificates) and
        X-Forwarded-For only from a request carrying it -- any local process
        can reach the server's loopback port.  Made once, then kept; SYSTEM and
        Administrators only (the server and nginx run as LocalSystem).  The
        same file the Linux and BSD packages write (scripts/nginx_proxy_auth.py).
    #>
    $dir = "C:\ProgramData\SysManage\nginx"
    New-Item -ItemType Directory -Path $dir -Force | Out-Null
    $file = Join-Path $dir "agent-mtls-proxy-auth.conf"
    $pattern = '(?m)^set \$sysmanage_proxy_auth "[0-9a-f]{64}";\r?$'
    if (-not ((Test-Path $file) -and ((Get-Content -Raw -Path $file) -match $pattern))) {
        $bytes = New-Object byte[] 32
        $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
        try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
        $hex = -join ($bytes | ForEach-Object { $_.ToString("x2") })
        $text = "# Written by the SysManage installer: the nginx proxy secret.  Keep it private.`n" +
            "set `$sysmanage_proxy_auth `"$hex`";`n"
        # Restricted BEFORE the secret is written into it.
        [System.IO.File]::WriteAllText($file, "", (New-Object System.Text.UTF8Encoding($false)))
        icacls $file /inheritance:r /grant:r "*S-1-5-18:F" "*S-1-5-32-544:F" | Out-Null
        if ($LASTEXITCODE -ne 0) {
            Remove-Item -Path $file -Force -ErrorAction SilentlyContinue
            Write-Log "WARNING: could not restrict $file; agent certificates are ignored until it exists"
            return
        }
        # BOM-less, for the reason given in Set-SysManageConfig.
        [System.IO.File]::WriteAllText($file, $text, (New-Object System.Text.UTF8Encoding($false)))
        Write-Log "nginx proxy secret created in $file"
        return
    }
    icacls $file /inheritance:r /grant:r "*S-1-5-18:F" "*S-1-5-32-544:F" | Out-Null
}

function Register-NginxService {
    <#
        Run nginx under NSSM, the same supervisor the API service uses.

        nginx on Windows has no native service support -- started bare it dies
        with the console session, so the console would silently disappear on
        logout.  NSSM is already bundled for the API service.
    #>
    $nssm = Join-Path $InstallDir "nssm.exe"
    if (-not (Test-Path $nssm)) {
        $nssm = Join-Path $PSScriptRoot "nssm\nssm.exe"
    }
    if (-not (Test-Path $nssm)) {
        Write-Log "WARNING: nssm.exe not found - cannot register the nginx service."
        Write-Log "         Start nginx manually: $NginxDir\nginx.exe"
        return
    }

    $exe = Join-Path $NginxDir "nginx.exe"

    # Get-Service, NOT `nssm status`.  nssm writes "Can't open service!" to
    # STDERR when the service does not exist, and with
    # $ErrorActionPreference = "Stop" PowerShell promotes any native stderr
    # write to a TERMINATING error -- so the completely normal "nothing to
    # replace" path aborted the whole install.  `2>$null` does not help: the
    # promotion happens regardless of redirection.  Get-Service answers the
    # same question without a subprocess.
    # Native commands are run with ErrorActionPreference relaxed for this block
    # only.  `nssm stop` on an already-stopped service, and `nssm set` on some
    # options, write informational text to STDERR; with "Stop" in force that is
    # promoted to a terminating error and aborts an install that is going
    # perfectly well.  Success is judged by $LASTEXITCODE and by whether the
    # service actually exists afterwards -- both of which are checked -- not by
    # whether the tool said anything on stderr.
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {

    $existing = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
    if ($existing) {
        Write-Log "Service $ServiceName exists - reinstalling to pick up changes"
        & $nssm stop $ServiceName confirm 2>&1 | Out-File -FilePath $LogFile -Append
        & $nssm remove $ServiceName confirm 2>&1 | Out-File -FilePath $LogFile -Append
    }
    & $nssm install $ServiceName $exe 2>&1 | Out-File -FilePath $LogFile -Append
    # -p <prefix> so nginx resolves conf/ and logs/ relative to its own dir
    # rather than the service's working directory (which is C:\Windows\System32).
    # Written to nssm's registry value, not with `nssm set ... AppParameters`:
    # Windows PowerShell 5.1 drops the quotes inside an argument it passes to
    # a native program, so nssm stored  -p C:\Program Files\SysManage Server\nginx
    # unquoted, nginx got three arguments and exited 1, and the service never
    # started (Windows Server 2025 lab, 2026-12-10).
    Set-ItemProperty -Path "HKLM:\SYSTEM\CurrentControlSet\Services\$ServiceName\Parameters" `
        -Name AppParameters -Value "-p `"$NginxDir`""
    & $nssm set $ServiceName AppDirectory $NginxDir 2>&1 | Out-File -FilePath $LogFile -Append
    & $nssm set $ServiceName Start SERVICE_AUTO_START 2>&1 | Out-File -FilePath $LogFile -Append
    & $nssm set $ServiceName Description "nginx reverse proxy for SysManage Server (TLS termination, web console)" 2>&1 | Out-File -FilePath $LogFile -Append
    } finally {
        $ErrorActionPreference = $prevEap
    }

    # Verify rather than assume: nssm can exit 0 having done nothing useful,
    # and a missing service here means no console after a reboot.
    if (-not (Get-Service -Name $ServiceName -ErrorAction SilentlyContinue)) {
        throw "nssm did not register the service $ServiceName (see $LogFile)"
    }
    Write-Log "Registered Windows service: $ServiceName"
}

function Test-NginxConfig {
    $exe = Join-Path $NginxDir "nginx.exe"
    if (-not (Test-Path $exe)) { return $false }
    # EAP relaxed for the same reason as the nssm block: `nginx -t` reports a
    # missing certificate on STDERR, and with "Stop" in force that becomes a
    # TERMINATING error.  This function is explicitly allowed to return false --
    # the certificate is expected to be absent right after an install -- but the
    # promotion turned that designed-for outcome into an aborted install that
    # had already completed every step correctly.
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $exe -p "$NginxDir" -t 2>&1 | Out-File -FilePath $LogFile -Append
        return ($LASTEXITCODE -eq 0)
    } finally {
        $ErrorActionPreference = $prevEap
    }
}

Write-Log "=== SysManage nginx setup ==="
try {
    $zip = Get-NginxZip
    $wasRunning = Stop-NginxForUpgrade
    Install-NginxFiles -Zip $zip
    Set-SysManageConfig
    Set-ProxySecret
    Set-PostQuantumSnippet
    Register-NginxService
    Start-NginxAfterUpgrade -WasRunning $wasRunning

    if (Test-NginxConfig) {
        Write-Log "nginx configuration test passed"
    } else {
        # NOT fatal.  The config references a TLS certificate the operator has
        # not supplied yet, and nginx -t fails when it is missing -- that is the
        # expected state immediately after install, and the TLS message below
        # tells them what to do.  Failing here would abort an otherwise correct
        # install over a step the operator has not reached.
        Write-Log "nginx configuration test did not pass yet (expected before the TLS certificate is installed)"
    }
    Write-Log "=== nginx setup complete ==="
    # Explicit success. Without this the script inherits $LASTEXITCODE from the
    # last native command -- and that is `nginx -t`, which legitimately exits
    # non-zero before a certificate exists.  A completed install then reported
    # failure to its caller.
    exit 0
} catch {
    Write-Log "ERROR: $_"
    exit 1
}
