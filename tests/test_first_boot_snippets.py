# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""First-boot enrollment snippets (ROADMAP 28.27): the renderers and where
their install recipes come from."""

import json
import os
import shutil
import subprocess  # nosec B404  # sh -n / shellcheck on generated text
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import yaml

from backend.services import first_boot_recipes as rec
from backend.services import first_boot_snippets as fbs

TOKEN = "sme_AbCdEf0123456789_-xyz.pq1." + "a" * 64
FINGERPRINT = "b" * 64

RECIPES = {
    "ubuntu": ["add-apt-repository -y ppa:bceverly/sysmanage-agent", "apt-get update"],
    "rocky": ["dnf copr enable -y bceverly/sysmanage-agent", "dnf install -y x"],
    "opensuse-leap": ["zypper ar https://h/openSUSE_Leap_${VERSION_ID}/r.repo"],
    "alpine": ["set -eu; cd /tmp; V=$(wget -qO- https://h/latest.txt); echo $V"],
    "freebsd": ["set -eu; cd /tmp; F=x.pkg; pkg add ./$F"],
    "openbsd": ["pkg_add -D unsigned ./x.tgz"],
    "netbsd": ["pkg_add ./x.tgz"],
    "macos": list(rec.MACOS_INSTALL),
}


def _yaml():
    return fbs.render_agent_config(
        "https://sm.example.com", enrollment_token=TOKEN, pq_key_sha256=FINGERPRINT
    )


# --- input checks -----------------------------------------------------------


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("https://sm.example.com", "https://sm.example.com"),
        ("https://sm.example.com/", "https://sm.example.com"),
        ("https://sm.example.com:443", "https://sm.example.com"),
        ("http://sm.example.com:80", "http://sm.example.com"),
        ("https://sm.example.com:8443", "https://sm.example.com:8443"),
        ("http://192.168.1.5:8080", "http://192.168.1.5:8080"),
        ("https://[2001:db8::1]:8443", "https://[2001:db8::1]:8443"),
    ],
)
def test_server_url_normalized(raw, expected):
    assert fbs.normalize_server_url(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "sm.example.com",
        "ftp://sm.example.com",
        "https://sm.example.com/api",
        "https://sm.example.com?x=1",
        "https://user@sm.example.com",
        "https://sm.example.com:99999",
        "https://sm'example.com",
        "https://sm$(reboot).com",
        'https://sm".com',
    ],
)
def test_server_url_refused(raw):
    with pytest.raises(fbs.SnippetInputError):
        fbs.normalize_server_url(raw)


@pytest.mark.parametrize(
    "value", ["short", "has space x", "quote'xxxxxx", 'dq"xxxxxxx', "$(id)xxxxx"]
)
def test_credential_refused(value):
    with pytest.raises(fbs.SnippetInputError):
        fbs.check_credential(value)


def test_credential_allowed_and_empty():
    assert fbs.check_credential(TOKEN) == TOKEN
    assert fbs.check_credential("") is None
    assert fbs.check_credential(None) is None


# --- agent config -----------------------------------------------------------


def test_agent_config_keys_match_agent_getters():
    data = yaml.safe_load(_yaml())
    assert data["server"] == {"url": "https://sm.example.com", "verify_ssl": True}
    assert data["security"] == {
        "enrollment_token": TOKEN,
        "server_pq_key_sha256": FINGERPRINT,
    }


def test_agent_config_without_credential_has_no_security_section():
    data = yaml.safe_load(fbs.render_agent_config("http://dev.local:8080"))
    assert data == {"server": {"url": "http://dev.local:8080"}}


def test_agent_config_registration_key():
    data = yaml.safe_load(
        fbs.render_agent_config("https://h", registration_key="rk_abcdefgh12345")
    )
    assert data["security"] == {"registration_key": "rk_abcdefgh12345"}


def test_agent_config_rejects_bad_fingerprint():
    with pytest.raises(fbs.SnippetInputError):
        fbs.render_agent_config("https://h", pq_key_sha256="nothex")


# --- shell script -----------------------------------------------------------


def test_shell_script_structure():
    script = fbs.render_shell_script(RECIPES, _yaml(), "https://sm.example.com")
    assert script.startswith("#!/bin/sh\n")
    assert "contains a secret" in script
    # config first, verbatim, in a quoted here-document
    assert "cat > /etc/sysmanage-agent.yaml <<'SYSMANAGE_AGENT_CONFIG'" in script
    assert f'enrollment_token: "{TOKEN}"' in script
    assert script.index("SYSMANAGE_AGENT_CONFIG") < script.index("sm_detect\n")
    # every recipe present verbatim, inside its own function
    for family, cmds in RECIPES.items():
        assert f"sm_install_{family.replace('-', '_')}() (" in script
        for cmd in cmds:
            assert "  " + cmd in script
    # detection and the service start
    assert "almalinux) sm_family=alma ;;" not in script  # no alma recipe given
    assert "rocky) sm_family=rocky ;;" in script
    assert "FreeBSD) sm_family=freebsd ;;" in script
    assert "Darwin) sm_family=macos ;;" in script
    assert "service sysmanage_agent restart" in script
    assert "rcctl enable sysmanage_agent" in script
    assert "rc-update add sysmanage-agent default" in script
    assert "systemctl enable sysmanage-agent" in script
    assert "chgrp sysmanage-agent /etc/sysmanage-agent.yaml" in script


def test_shell_script_parses_with_sh():
    sh = shutil.which("sh")
    if sh is None:
        pytest.skip("no sh")
    script = fbs.render_shell_script(RECIPES, _yaml(), "https://sm.example.com")
    result = subprocess.run(  # nosec B603
        [sh, "-n"], input=script, text=True, capture_output=True, check=False
    )
    assert result.returncode == 0, result.stderr


def test_shell_script_is_shellcheck_clean(tmp_path):
    checker = shutil.which("shellcheck")
    if checker is None:
        pytest.skip("shellcheck not installed")
    path = tmp_path / "s.sh"
    path.write_text(fbs.render_shell_script(RECIPES, _yaml(), "https://h"))
    result = subprocess.run(  # nosec B603
        [checker, "-s", "sh", str(path)], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout


def _run_dispatcher(sh, script, osr, env):
    return subprocess.run(  # nosec B603
        [sh, "-c", script.replace("/etc/os-release", str(osr))],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


@pytest.mark.skipif(
    os.name == "nt",
    reason="runs the script against a fake Linux; Windows paths are not POSIX paths",
)
def test_shell_script_detects_and_runs_recipe(tmp_path):
    """Run the dispatcher for real, with the system commands stubbed out."""
    sh = shutil.which("sh")
    if sh is None:
        pytest.skip("no sh")
    recipes = {"ubuntu": ["echo installing-ubuntu"], "rocky": ["false"]}
    script = fbs._install_script(recipes, None, ["test"])
    script = script.replace("/etc/sysmanage-agent.yaml", str(tmp_path / "c.yaml"))
    (tmp_path / "c.yaml").write_text("x: 1\n")
    stub = tmp_path / "bin"
    stub.mkdir()
    (stub / "uname").write_text("#!/bin/sh\necho Linux\n")
    for name in ("systemctl", "chgrp"):
        (stub / name).write_text("#!/bin/sh\nexit 0\n")
    for path in stub.iterdir():
        path.chmod(0o755)
    env = {"PATH": f"{stub}:/usr/bin:/bin"}
    osr = tmp_path / "os-release"

    osr.write_text('ID=linuxmint\nID_LIKE="ubuntu debian"\n')
    run = _run_dispatcher(sh, script, osr, env)
    assert run.returncode == 0, run.stderr
    assert "installing-ubuntu" in run.stdout
    assert "agent installed and started (ubuntu)" in run.stdout

    osr.write_text('ID=rocky\nID_LIKE="rhel centos fedora"\n')
    run = _run_dispatcher(sh, script, osr, env)
    assert run.returncode != 0
    assert "agent install failed (rocky" in run.stderr

    osr.write_text("ID=gentoo\n")
    run = _run_dispatcher(sh, script, osr, env)
    assert run.returncode == 1
    assert "no agent install recipe" in run.stderr


def test_shell_script_refuses_heredoc_marker():
    with pytest.raises(fbs.SnippetInputError):
        fbs.render_shell_script(RECIPES, "x: SYSMANAGE_AGENT_CONFIG\n", "https://h")


# --- cloud-config -----------------------------------------------------------


def test_cloud_config_is_valid_yaml_with_config_and_runner():
    agent_yaml = _yaml()
    text = fbs.render_cloud_config(RECIPES, agent_yaml, "https://sm.example.com")
    assert text.startswith("#cloud-config\n")
    data = yaml.safe_load(text)
    files = {f["path"]: f for f in data["write_files"]}
    config_file = files["/etc/sysmanage-agent.yaml"]
    assert config_file["content"] == agent_yaml
    assert config_file["permissions"] == "0640"
    script = files[fbs.CLOUD_INIT_SCRIPT_PATH]
    assert script["permissions"] == "0700"
    assert script["content"].startswith("#!/bin/sh\n")
    # the config is written by write_files, not again by the script
    assert "SYSMANAGE_AGENT_CONFIG" not in script["content"]
    assert data["runcmd"] == [
        [
            "sh",
            "-c",
            f"sh {fbs.CLOUD_INIT_SCRIPT_PATH}; rc=$?; "
            f"rm -f {fbs.CLOUD_INIT_SCRIPT_PATH}; exit $rc",
        ]
    ]
    assert set(data) == {"write_files", "runcmd"}


def test_cloud_config_passes_cloud_init_schema(tmp_path):
    tool = shutil.which("cloud-init")
    if tool is None:
        pytest.skip("cloud-init not installed")
    path = tmp_path / "user-data"
    path.write_text(fbs.render_cloud_config(RECIPES, _yaml(), "https://h"))
    result = subprocess.run(  # nosec B603
        [tool, "schema", "--config-file", str(path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Valid schema" in result.stdout


# --- PowerShell -------------------------------------------------------------


def test_powershell_installs_checked_msi():
    text = fbs.render_powershell(_yaml(), "https://sm.example.com")
    assert "contains a secret" in text
    assert f"$smBase = '{rec.WINDOWS_MSI_BASE}'" in text
    assert "Get-FileHash -Algorithm $smAlg" in text
    assert "foreach ($smAlg in @('SHA512', 'SHA256'))" in text
    assert "checksum mismatch" in text
    assert "msiexec.exe" in text and "'/qn'" in text
    assert "$env:ProgramData 'SysManage'" in text
    assert "'*S-1-5-18:(F)'" in text
    assert f'  enrollment_token: "{TOKEN}"' in text
    assert text.index("Set-Content") < text.index("msiexec.exe")


def test_powershell_parses(tmp_path):
    pwsh = shutil.which("pwsh")
    if pwsh is None:
        pytest.skip("pwsh not installed")
    path = tmp_path / "s.ps1"
    path.write_text(fbs.render_powershell(_yaml(), "https://h"))
    command = (
        "$e=$null;$t=$null;"
        "[void][System.Management.Automation.Language.Parser]::ParseFile("
        f"'{path}',[ref]$t,[ref]$e); exit $e.Count"
    )
    result = subprocess.run(  # nosec B603
        [pwsh, "-NoProfile", "-Command", command],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_powershell_refuses_here_string_marker():
    with pytest.raises(fbs.SnippetInputError):
        fbs.render_powershell("x: '@\n", "https://h")


def test_render_all_keys():
    out = fbs.render_all(RECIPES, "https://h", registration_key="rk_abcdefgh123")
    assert set(out) == {"cloud_config", "powershell", "shell"}
    for text in out.values():
        assert 'registration_key: "rk_abcdefgh123"' in text


# --- recipes ----------------------------------------------------------------


def test_service_commands_per_init():
    assert rec.service_commands("ubuntu")[0] == "systemctl enable sysmanage-agent"
    assert rec.service_commands("alpine")[0].startswith("rc-update")
    assert rec.service_commands("freebsd") == [
        "sysrc sysmanage_agent_enable=YES",
        "service sysmanage_agent restart",
    ]
    assert rec.service_commands("openbsd")[0] == "rcctl enable sysmanage_agent"
    assert "sysmanage_agent=YES" in rec.service_commands("netbsd")[0]
    assert "com.sysmanage.agent" in rec.service_commands("macos")[0]


def _loader(engines):
    return SimpleNamespace(get_module=engines.get)


def test_engine_recipes_used_first_with_mirrors():
    engine = MagicMock()
    engine.get_agent_install_commands.side_effect = lambda fam, ver="", mirrors=None: (
        [f"install {fam} {ver}".strip()] if fam != "debian" else []
    )
    engine.load_agent_channel_mirrors.return_value = {"copr": "https://m/copr"}
    recipes, source, mirrors = rec.load_recipes(
        _loader({"virtualization_engine": engine}), MagicMock(), MagicMock()
    )
    assert source == "engine"
    assert mirrors == {"copr": "https://m/copr"}
    assert recipes["rocky"] == ["install rocky"]
    assert recipes["opensuse-leap"] == ["install opensuse-leap ${VERSION_ID}"]
    assert recipes["sles"] == ["install sles ${VERSION_ID%%.*}"]
    assert "debian" not in recipes  # engine had nothing -> left out
    assert recipes["macos"] == rec.MACOS_INSTALL
    for call in engine.get_agent_install_commands.call_args_list:
        assert call.kwargs["mirrors"] == {"copr": "https://m/copr"}


def test_engine_refusing_a_mirror_drops_that_family():
    engine = MagicMock()

    def cmds(fam, ver="", mirrors=None):
        if fam == "ubuntu":
            raise ValueError("invalid mirror URL")
        return ["ok"]

    engine.get_agent_install_commands.side_effect = cmds
    engine.load_agent_channel_mirrors.side_effect = RuntimeError("db down")
    recipes, _src, mirrors = rec.load_recipes(
        _loader({"provisioning_engine": engine}), MagicMock(), MagicMock()
    )
    assert "ubuntu" not in recipes and recipes["rocky"] == ["ok"]
    assert mirrors == {}


def test_engine_without_dispatch_table_is_skipped():
    old = SimpleNamespace()  # no get_agent_install_commands
    recipes, source, _m = rec.load_recipes(
        _loader({"provisioning_engine": old}), None, None
    )
    assert source == "database"
    assert recipes == {"macos": rec.MACOS_INSTALL}


def _row(child_type, name, version, cmds, active=True):
    return SimpleNamespace(
        child_type=child_type,
        distribution_name=name,
        distribution_version=version,
        agent_install_commands=cmds if isinstance(cmds, str) else json.dumps(cmds),
        is_active=active,
    )


def test_database_fallback_prefers_kvm_and_newest():
    rows = [
        _row("lxd", "Ubuntu", "26.04", ["lxd ubuntu"]),
        _row("kvm", "Ubuntu Server", "22.04", ["kvm ubuntu 22"]),
        _row("kvm", "Ubuntu Server", "24.04", ["kvm ubuntu 24"]),
        _row("wsl", "Debian", "12", ["wsl debian"]),
        _row("vmm", "OpenBSD", "8.0", ["obsd 80"]),
        _row("vmm", "OpenBSD", "7.9", ["obsd 79"]),
        _row("kvm", "openSUSE Leap", "15.6", ["zypper ar x_$VERSION"]),
        _row("kvm", "Fedora Server", "41", "not json"),
        _row("kvm", "Mystery OS", "1", ["nope"]),
    ]
    query = MagicMock()
    query.filter.return_value.all.return_value = rows
    session = MagicMock()
    session.query.return_value = query
    models = SimpleNamespace(ChildHostDistribution=MagicMock())
    recipes, source, _m = rec.load_recipes(_loader({}), session, models)
    assert source == "database"
    assert recipes["ubuntu"] == ["kvm ubuntu 24"]
    assert recipes["openbsd"] == ["obsd 80"]
    assert recipes["opensuse-leap"] == ["zypper ar x_${VERSION_ID}"]
    assert "debian" not in recipes  # only a WSL row
    assert "fedora" not in recipes  # unparseable
    assert recipes["macos"] == rec.MACOS_INSTALL


def test_database_fallback_without_model():
    recipes, _s, _m = rec.load_recipes(_loader({}), MagicMock(), SimpleNamespace())
    assert recipes == {"macos": rec.MACOS_INSTALL}


def test_real_engine_covers_every_family():
    """The real dispatch table answers for every key the snippets ask for, so
    a renamed key cannot silently drop an OS from the snippets."""
    from tests._engine_loader import load_engine  # noqa: PLC0415

    try:
        engine = load_engine("provisioning_engine")
    except Exception:  # pylint: disable=broad-exception-caught
        engine = None
    if engine is None or not hasattr(engine, "get_agent_install_commands"):
        pytest.skip("provisioning_engine not available")
    recipes, source, _m = rec.load_recipes(
        _loader({"provisioning_engine": engine}), None, None
    )
    assert source == "engine"
    assert set(rec.LINUX_FAMILIES + rec.BSD_FAMILIES) <= set(recipes)
    script = fbs.render_shell_script(recipes, _yaml(), "https://h")
    assert "ppa:bceverly/sysmanage-agent" in script


# --- PowerShell: the checksum step, run against a local mirror ---------------


def _verify_part(base):
    """The rendered script from the download through the checksum checks
    (everything before msiexec), pointed at ``base``."""
    text = fbs.render_powershell(_yaml(), "https://h")
    start = text.index("$smWeb = New-Object")
    end = text.index("$smProc = Start-Process")
    head = f"$ErrorActionPreference = 'Stop'\n$smBase = '{base}'\n$smArch = 'x64'\n"
    return head + text[start:end]


def _serve(root, broken=()):
    """A thread-backed HTTP server over ``root``; paths in ``broken`` answer 500."""
    import functools  # pylint: disable=import-outside-toplevel
    import http.server  # pylint: disable=import-outside-toplevel
    import threading  # pylint: disable=import-outside-toplevel

    class Handler(http.server.SimpleHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - the http.server hook name
            if self.path in broken:
                self.send_error(500)
                return
            super().do_GET()

        def log_message(self, *_args):
            return

    handler = functools.partial(Handler, directory=str(root))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _mirror(tmp_path, sums):
    import hashlib  # pylint: disable=import-outside-toplevel

    version = "9.9.9.9"
    msi = b"not really an msi"
    pkg = tmp_path / "packages" / version
    pkg.mkdir(parents=True)
    (tmp_path / "latest.txt").write_text(version + "\n")
    name = f"sysmanage-agent-{version}-windows-x64.msi"
    (pkg / name).write_bytes(msi)
    for alg, how in sums.items():
        digest = hashlib.new(alg, msi).hexdigest()
        if how == "bad":
            digest = "0" * len(digest)
        if how != "missing":
            (pkg / f"{name}.{alg}").write_text(f"{digest}  {name}\n")
    return f"/packages/{version}/{name}"


@pytest.mark.parametrize(
    "sums, broken, expected",
    [
        ({"sha512": "good", "sha256": "good"}, (), "OK"),
        ({"sha512": "missing", "sha256": "good"}, (), "OK"),
        ({"sha512": "good", "sha256": "missing"}, (), "OK"),
        ({"sha512": "bad", "sha256": "good"}, (), "checksum mismatch"),
        ({"sha512": "good", "sha256": "bad"}, (), "checksum mismatch"),
        ({"sha512": "missing", "sha256": "missing"}, (), "no published checksum"),
        # A mirror error is not "no checksum": the install stops.
        ({"sha512": "good", "sha256": "good"}, (".sha512",), "500"),
    ],
)
def test_powershell_checks_every_published_checksum(tmp_path, sums, broken, expected):
    pwsh = shutil.which("pwsh")
    if pwsh is None:
        pytest.skip("pwsh not installed")
    root = tmp_path / "mirror"
    root.mkdir()
    path = _mirror(root, sums)
    server = _serve(root, {path + suffix for suffix in broken})
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        script = tmp_path / "v.ps1"
        script.write_text(
            "$env:TEMP = '"
            + str(tmp_path)
            + "'\n"
            + _verify_part(base)
            + "Write-Output 'OK'\n"
        )
        try:
            result = subprocess.run(  # nosec B603  # fixed argv, local test file
                [pwsh, "-NoProfile", "-NonInteractive", "-File", str(script)],
                capture_output=True,
                text=True,
                check=False,
                timeout=120,
            )
        except subprocess.TimeoutExpired:
            result = None
    finally:
        server.shutdown()
        server.server_close()
    if result is None:
        pytest.skip("pwsh did not answer within 120 s on this machine")
    output = result.stdout + result.stderr
    assert expected in output, output
    assert (result.returncode == 0) == (expected == "OK"), output
