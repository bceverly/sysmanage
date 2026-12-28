# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""PostgreSQL on the Windows server's air-gap media, and the Authenticode
checks of the Windows files at media build time (ROADMAP 28.35, Bryan
2026-12-23).  No network: osslsigncode is a fake."""

import hashlib
import os
import re
import stat
import subprocess
from pathlib import Path

import pytest
import yaml
from cryptography import x509

REPO = Path(__file__).resolve().parent.parent
BUILDER = REPO / "scripts" / "buildAirGapBundle.sh"
AUTH = REPO / "scripts" / "airgap_authenticode.sh"
INSTALL_TOOL = REPO / "scripts" / "install-osslsigncode.sh"
ROOTS = REPO / "scripts" / "airgap-authenticode-roots.pem"
WIN_INSTALLER = REPO / "installer" / "airgap-bundle" / "install-windows.ps1"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _ps_pin(name: str) -> str:
    match = re.search(rf'^\${name} = "([^"]*)"', _read(WIN_INSTALLER), re.M)
    assert match, name
    return match.group(1)


def test_installer_pins_the_edb_zip_by_both_digests():
    assert re.fullmatch(
        r"postgresql-\d+\.\d+-\d+-windows-x64-binaries\.zip", _ps_pin("PgZipName")
    )
    assert re.fullmatch(r"[0-9a-f]{64}", _ps_pin("PgZipSha256"))
    assert re.fullmatch(r"[0-9a-f]{128}", _ps_pin("PgZipSha512"))
    assert _ps_pin("PgZipName").startswith(f"postgresql-{_ps_pin('PgMajor')}.")


def test_builder_reads_the_same_pins_as_the_installer():
    text = _read(BUILDER)
    start = text.index("_pg_windows_pin() {")
    func = text[start : text.index("\n}\n", start) + 3]
    script = f'SCRIPT_DIR={REPO / "scripts"}\n{func}\n' + "\n".join(
        f"_pg_windows_pin {n}" for n in ("PgZipName", "PgZipSha256", "PgZipSha512")
    )
    out = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, check=True
    )
    assert out.stdout.split() == [
        _ps_pin(n) for n in ("PgZipName", "PgZipSha256", "PgZipSha512")
    ]


def test_builder_checks_digests_and_signatures_and_fails_the_build():
    text = _read(BUILDER)
    body = text[text.index("_stage_postgresql_windows() {") :]
    body = body[: body.index("\n}\n")]
    assert 'sha256sum "$zip"' in body and 'sha512sum "$zip"' in body
    assert 'authenticode_verify_tree "EnterpriseDB Corporation"' in body
    assert "_manifest postgresql-windows windows" in body
    vc = text[text.index("_stage_vcredist() {") :]
    vc = vc[: vc.index("\n}\n")]
    assert 'authenticode_verify "$file" "Microsoft Corporation"' in vc
    assert "_signature_failure" in vc and "is not installed" not in vc
    # A recorded failure stops the build before the ISO is made.
    assert text.index('SIGNATURE-FAILURES.txt" ]]; then') < text.rindex(
        "Building ISO with xorrisofs"
    )
    # No osslsigncode, no Windows media.
    assert "authenticode_check_tool || die" in text
    win = text[text.index("build_windows() {") :]
    assert '_stage_postgresql_windows "$outdir"' in win[: win.index("\n}\n")]


def test_installer_holds_the_zip_and_every_program_to_its_pins():
    text = _read(WIN_INSTALLER)
    assert "-Algorithm SHA256" in text and "-Algorithm SHA512" in text
    assert (
        "Get-AuthenticodeSignature" in text
        and '$PgSigner = "O=EnterpriseDB Corporation"' in text
    )
    # Installed only where there is none, initialized safely.
    for needle in (
        "Get-PostgreSQLPresence",
        "-LocalPort 5432 -State Listen",
        '"-A", "scram-sha-256"',
        '"--locale-provider=builtin"',
        "listen_addresses = 'localhost'",
        '"NT AUTHORITY\\NetworkService"',
        "RandomNumberGenerator",
    ):
        assert needle in text, needle
    # The password goes into sysmanage.yaml only after the MSI wrote it, and
    # only over the example's placeholder.
    assert text.index("Install-PostgreSQL $arch") < text.index('"msiexec.exe"')
    assert text.index('"msiexec.exe"') < text.index(
        "Complete-ServerDatabase $dbPassword"
    )
    assert "Test-Placeholder $Matches[2].Trim()" in text
    # Only bin, lib and share are unpacked, never outside the target.
    assert (
        "'^pgsql/(bin|lib|share)/'" in text and "refusing a zip entry outside" in text
    )


def test_iso_item_and_component_are_listed():
    inv = yaml.safe_load(_read(REPO / "bundled-components.yaml"))
    ids = {item["id"] for item in inv["airgap"]["iso_items"]}
    assert "postgresql-windows" in ids
    comps = {c["id"]: c for c in inv["components"]}
    pins = {p.get("var") for p in comps["server-postgresql-windows"]["pins"]}
    assert {"$PgZipName", "$PgZipSha256", "$PgZipSha512"} <= pins
    assert "osslsigncode" in {t["id"] for t in inv["build_tools"]}


# --- the roots ------------------------------------------------------------

PINNED_ROOTS = {
    "Microsoft Root Certificate Authority 2010": "df545bf919a2439c36983b54cdfc903dfa4f37d3996d8d84b4c31eec6f3c163e",
    "Microsoft Root Certificate Authority 2011": "847df6a78497943f27fc72eb93f9a637320a02b561d0a91b09e87a7807ed7c61",
    "DigiCert Trusted Root G4": "552f7bdcf1a7af9e6ce672017f4f12abf77240c78e761ac203d1d9d20ac89988",
}


def test_roots_file_holds_exactly_the_pinned_roots():
    found = {}
    for cert in x509.load_pem_x509_certificates(ROOTS.read_bytes()):
        name = cert.subject.get_attributes_for_oid(x509.NameOID.COMMON_NAME)[0].value
        found[name] = hashlib.sha256(cert.public_bytes(_der())).hexdigest()
    assert found == PINNED_ROOTS


def _der():
    from cryptography.hazmat.primitives.serialization import (  # noqa: PLC0415
        Encoding,
    )

    return Encoding.DER


# --- airgap_authenticode.sh with a fake osslsigncode ----------------------

REPORT_OK = """Current PE checksum   : 01893F42
Message digest algorithm  : SHA256
Signer's certificate:
\tSigner #0:
\t\tSubject: CN=EnterpriseDB Corporation,O=EnterpriseDB Corporation,L=Wilmington,ST=Delaware,C=US
\t\tIssuer : CN=DigiCert Trusted G4 Code Signing RSA4096 SHA384 2021 CA1,O=DigiCert\\, Inc.,C=US
Timestamp verified using:
\tSigner #0:
\t\tSubject: CN=DigiCert SHA256 RSA4096 Timestamp Responder 2026 1,O=DigiCert\\, Inc.,C=US
Signature verification: ok

Number of verified signatures: 1
Succeeded
"""


def _fake_tool(tmp_path, version="2.13", report=REPORT_OK, code=0):
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    (tmp_path / "report.txt").write_text(report, encoding="utf-8")
    tool = bindir / "osslsigncode"
    tool.write_text(
        "#!/bin/sh\n"
        f'if [ "$1" = "--version" ]; then echo "osslsigncode {version}, using:"; exit 0; fi\n'
        f'echo "$@" > {tmp_path}/argv.txt\ncat {tmp_path}/report.txt\nexit {code}\n',
        encoding="utf-8",
    )
    tool.chmod(tool.stat().st_mode | stat.S_IEXEC)
    env = dict(os.environ, PATH=f"{bindir}:/usr/bin:/bin")
    return env


def _run(env, *args):
    return subprocess.run(
        ["bash", str(AUTH), *args], capture_output=True, text=True, env=env, check=False
    )


@pytest.mark.parametrize(
    "version, ok", [("2.13", True), ("2.14.1", True), ("2.12", False), ("2.5", False)]
)
def test_check_tool_requires_the_pinned_version(tmp_path, version, ok):
    out = _run(_fake_tool(tmp_path, version=version), "check-tool")
    assert (out.returncode == 0) is ok
    if not ok:
        assert "scripts/install-osslsigncode.sh" in out.stderr


def test_check_tool_without_osslsigncode(tmp_path):
    for tool in ("sed", "head", "sort", "dirname"):
        (tmp_path / tool).symlink_to(subprocess.run(
            ["bash", "-c", f"command -v {tool}"], capture_output=True, text=True, check=True
        ).stdout.strip())  # fmt: skip
    env = dict(os.environ, PATH=str(tmp_path))
    out = subprocess.run(
        ["/bin/bash", str(AUTH), "check-tool"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert out.returncode == 1 and "is not installed" in out.stderr


def test_verify_accepts_the_named_signer_against_the_pinned_roots(tmp_path):
    env = _fake_tool(tmp_path)
    out = _run(env, "verify", str(tmp_path / "x.exe"), "EnterpriseDB Corporation")
    assert out.returncode == 0, out.stderr
    argv = (tmp_path / "argv.txt").read_text()
    assert f"-CAfile {ROOTS}" in argv and f"-TSA-CAfile {ROOTS}" in argv


def test_verify_refuses_another_signer_even_with_a_valid_chain(tmp_path):
    report = REPORT_OK.replace("O=EnterpriseDB Corporation", "O=Some DigiCert Customer")
    out = _run(
        _fake_tool(tmp_path, report=report),
        "verify",
        "x.exe",
        "EnterpriseDB Corporation",
    )
    assert out.returncode == 1 and "not by 'EnterpriseDB Corporation'" in out.stderr


@pytest.mark.parametrize(
    "report, code",
    [
        (
            REPORT_OK.replace(
                "Signature verification: ok", "Signature verification: failed"
            ),
            1,
        ),
        ("No signature found\nFailed\n", 1),
        (REPORT_OK, 1),  # osslsigncode said no, whatever it printed
    ],
)
def test_verify_refuses_a_bad_or_missing_signature(tmp_path, report, code):
    out = _run(
        _fake_tool(tmp_path, report=report, code=code),
        "verify",
        "x.exe",
        "EnterpriseDB Corporation",
    )
    assert out.returncode == 1 and "no valid Authenticode signature" in out.stderr


def test_verify_tree_fails_when_one_file_fails(tmp_path):
    env = _fake_tool(tmp_path)
    tree = tmp_path / "pgsql"
    (tree / "bin").mkdir(parents=True)
    for name in ("postgres.exe", "libpq.dll", "README.txt"):
        (tree / "bin" / name).write_text("x")
    script = (
        f'source {AUTH}; authenticode_verify_tree "EnterpriseDB Corporation" {tree}/bin'
    )
    ok = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, env=env, check=False
    )
    assert ok.returncode == 0, ok.stderr
    (tmp_path / "report.txt").write_text("No signature found\n")
    bad = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, env=env, check=False
    )
    assert bad.returncode == 1 and "2 of 2 files" in bad.stderr


def test_install_tool_pins_the_source_archive():
    text = _read(INSTALL_TOOL)
    assert re.search(r'^OSSLSIGNCODE_SRC_SHA256="[0-9a-f]{64}"$', text, re.M)
    assert 'source "$HERE/airgap_authenticode.sh"' in text
    assert "is not the pinned" in text


def test_server_installer_restricts_its_whole_programdata_folder():
    """Found in passing (2026-12-23): the server MSI restricted only
    sysmanage.yaml and tls, leaving its logs, the OpenBAO fingerprint and
    the restart request in a folder every local user could read and create
    files in."""
    text = _read(REPO / "installer" / "windows" / "install.ps1")
    block = text[text.index('icacls $ConfigDir /setowner "*S-1-5-32-544" /T /C /Q') :]
    block = block[: block.index("foreach ($secret in")]
    assert '"D:PAI(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)", "Access"' in block
    assert "Set-Acl -LiteralPath $ConfigDir" in block


# --- ARM64 (2026-12-27): EnterpriseDB's x64 build under x64 emulation -------


def _ps_function(text: str, name: str) -> str:
    start = text.index(f"function {name}")
    end = text.index("\n}\n", start) + 3
    return text[start:end]


def test_arm64_runs_the_x64_build_under_emulation_statically():
    text = _read(WIN_INSTALLER)
    body = _ps_function(text, "Install-PostgreSQL")
    assert '$Arch -ne "x64"' not in body
    assert 'if ($Arch -eq "arm64")' in body and "Test-X64Emulation" in body
    assert body.index('Install-VcRuntime "x64"') < body.index("Get-FileHash")
    emu = _ps_function(text, "Test-X64Emulation")
    assert "IsWow64GuestMachineSupported" in emu and "0x8664" in emu
    comps = yaml.safe_load(_read(REPO / "bundled-components.yaml"))["components"]
    comp = {c["id"]: c for c in comps}["server-postgresql-windows"]
    assert comp["platforms"][0]["processors"] == ["x64", "arm64"]


@pytest.mark.skipif(
    __import__("shutil").which("pwsh") is None, reason="needs PowerShell 7"
)
@pytest.mark.parametrize(
    "arch,emulation,expect",
    [
        ("arm64", "$false", "cannot run x64 programs"),
        ("arm64", "$true", "VCRUNTIME x64|does not match its pinned"),
        ("x64", "$true", "does not match its pinned"),
    ],
)
def test_arm64_postgresql_branch_runs(tmp_path, arch, emulation, expect):
    """Install-PostgreSQL itself, in PowerShell 7 with its helpers stubbed: an
    ARM64 host without x64 emulation is told to install PostgreSQL; with it,
    the x64 runtime goes in first and the zip is held to its pins (a fake zip
    here, so the pin check is where it stops)."""
    text = _read(WIN_INSTALLER)
    pins = "\n".join(
        line
        for line in text.splitlines()
        if re.match(
            r"^\$(PgZipName|PgZipSha256|PgZipSha512|PgMajor|ServerConfig) = ", line
        )
    )
    (tmp_path / _ps_pin("PgZipName")).write_bytes(b"not the real zip")
    script = f"""
$ErrorActionPreference = "Stop"
$Media = "{tmp_path}"
{pins}
function Write-Step([string]$Message) {{ Write-Host "STEP $Message" }}
function Get-PostgreSQLPresence {{ return $null }}
function Test-X64Emulation {{ return {emulation} }}
function Install-VcRuntime([string]$Arch) {{ Write-Host "VCRUNTIME $Arch" }}
{_ps_function(text, "Install-PostgreSQL")}
try {{ $r = Install-PostgreSQL "{arch}"; Write-Host "RETURNED [$r]" }}
catch {{ Write-Host "THROWN $($_.Exception.Message)" }}
"""
    res = subprocess.run(
        ["pwsh", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    out = res.stdout + res.stderr
    assert re.search(expect, out), out
    if emulation == "$true" and arch == "arm64":
        assert "VCRUNTIME x64" in out and "does not match its pinned" in out
    if arch == "x64":
        assert "VCRUNTIME" not in out
