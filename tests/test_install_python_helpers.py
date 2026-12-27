# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The server's Python choice (installer/python/install-python-*.sh, 28.18).

The helpers keep the system Python only when it is 3.11+ AND links OpenSSL
3.5+ (or LibreSSL 4.3+), the agent's ``pinned_python.py decide`` rule, so the
server's outbound connections negotiate post-quantum key exchange; otherwise
they install the pinned python-build-standalone build.  The Linux helper is
run here against fake interpreters (shell scripts that print what a real
Python's probe would), with downloads pointed at a local directory.
"""

import hashlib
import os
import re
import shutil
import subprocess  # nosec B404  # runs the repository's own sh scripts
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LINUX = ROOT / "installer" / "python" / "install-python-linux.sh"
MACOS = ROOT / "installer" / "python" / "install-python-macos.sh"
SH = shutil.which("sh") or "/bin/sh"

pytestmark = pytest.mark.skipif(
    shutil.which("sh") is None or os.name == "nt", reason="needs a POSIX sh"
)


def _fake_python(bindir: Path, name: str, version: str, library: str) -> Path:
    """An executable that answers the helper's probe like a real Python."""
    major, minor = version.split(".")
    path = bindir / name
    path.write_text(
        f"#!/bin/sh\nprintf '%s\\n' '{major} {minor}' '{library}'\n",
        encoding="utf-8",
    )
    path.chmod(0o755)
    return path


def _env(tmp_path: Path, bindir: Path, **extra) -> dict:
    tools = tmp_path / "tools"
    tools.mkdir(exist_ok=True)
    # Only the fake Pythons, plus the tools the helper itself needs.
    for tool in ("sed", "cat", "mktemp", "rm", "mkdir", "cp", "mv", "tar"):
        found = shutil.which(tool)
        if found and not (tools / tool).exists():
            (tools / tool).symlink_to(found)
    for tool in ("sha256sum", "awk", "dirname", "gzip", "uname"):
        found = shutil.which(tool)
        if found and not (tools / tool).exists():
            (tools / tool).symlink_to(found)
    env = {
        "PATH": f"{bindir}:{tools}",
        "HOME": str(tmp_path),
        "TMPDIR": str(tmp_path),
        # No network in tests: a download goes nowhere and fails.
        "SYSMANAGE_PYTHON_URL": "file:///nonexistent",
        "SYSMANAGE_PYTHON_BUNDLE": str(tmp_path / "no-bundle"),
    }
    env.update(extra)
    return env


def _run(env, *args):
    return subprocess.run(  # nosec B603  # fixed argv, no shell
        [SH, str(LINUX), "--prefix", env["HOME"] + "/opt/python", *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )


@pytest.fixture
def bindir(tmp_path):
    path = tmp_path / "bin"
    path.mkdir()
    return path


@pytest.mark.parametrize(
    "library",
    ["OpenSSL 3.5.4 30 Sep 2025", "OpenSSL 3.6.0 1 Oct 2025", "LibreSSL 4.3.0"],
)
def test_a_capable_system_python_is_kept(tmp_path, bindir, library):
    python = _fake_python(bindir, "python3", "3.13", library)
    done = _run(_env(tmp_path, bindir))
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == str(python)
    assert "post-quantum capable" in done.stderr


@pytest.mark.parametrize(
    "library",
    ["OpenSSL 3.0.13 30 Jan 2024", "OpenSSL 3.2.2 4 Jun 2024", "LibreSSL 3.3.6"],
)
def test_a_classical_python_is_not_kept_but_is_the_offline_fallback(
    tmp_path, bindir, library
):
    """Ubuntu 24.04 / Debian 12: new enough, but OpenSSL 3.0.  The pinned
    build cannot be had here (no network, no bundle), so the helper falls back
    to the system Python and says the outbound connections stay classical --
    an upgrade must never leave the server without an environment."""
    python = _fake_python(bindir, "python3", "3.12", library)
    done = _run(_env(tmp_path, bindir))
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == str(python)
    assert "no post-quantum key exchange" in done.stderr
    assert "stay" in done.stderr and "classical" in done.stderr


def test_too_old_and_no_pinned_build_fails(tmp_path, bindir):
    _fake_python(bindir, "python3", "3.10", "OpenSSL 3.5.1 1 Jul 2025")
    done = _run(_env(tmp_path, bindir))
    assert done.returncode != 0
    assert done.stdout == ""


def test_a_capable_versioned_python_beats_a_classical_python3(tmp_path, bindir):
    _fake_python(bindir, "python3", "3.12", "OpenSSL 3.0.13 30 Jan 2024")
    better = _fake_python(bindir, "python3.13", "3.13", "OpenSSL 3.5.4 30 Sep 2025")
    done = _run(_env(tmp_path, bindir))
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == str(better)


def test_python_option_considers_only_that_interpreter(tmp_path, bindir):
    """The RPM specs name the interpreter their wheels and Requires are for."""
    _fake_python(bindir, "python3", "3.14", "OpenSSL 3.5.4 30 Sep 2025")
    named = _fake_python(bindir, "python3.12", "3.12", "OpenSSL 3.2.2 4 Jun 2024")
    done = _run(_env(tmp_path, bindir), "--python", "python3.12")
    assert done.returncode == 0, done.stderr
    # Not python3: it was not asked about.  python3.12 is classical, so it is
    # only the offline fallback.
    assert done.stdout.strip() == str(named)
    assert "no post-quantum key exchange" in done.stderr


def _pinned(name: str) -> str:
    text = LINUX.read_text(encoding="utf-8")
    return re.search(rf'^{name}="([^"]*)"', text, re.M).group(1)


def _linux_triple_and_sum(machine: str):
    text = LINUX.read_text(encoding="utf-8")
    block = re.search(rf"\n\t{machine}[|)].*?;;", text, re.S).group(0)
    triple = re.search(r'TRIPLE="([^"]+)"', block).group(1)
    digest = re.search(r'SHA256="([0-9a-f]{64})"', block).group(1)
    return triple, digest


def _archive_name(triple: str) -> str:
    return (
        f"cpython-{_pinned('PBS_PYTHON')}+{_pinned('PBS_TAG')}-{triple}"
        "-install_only_stripped.tar.gz"
    )


def _fake_archive(directory: Path, triple: str) -> Path:
    """A tarball shaped like the pinned build (python/bin/python3)."""
    src = directory / "src" / "python" / "bin"
    src.mkdir(parents=True)
    (src / "python3").write_text("#!/bin/sh\necho pinned\n", encoding="utf-8")
    (src / "python3").chmod(0o755)
    archive = directory / _archive_name(triple)
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(directory / "src" / "python", arcname="python")
    return archive


def test_a_bundle_with_the_wrong_sha256_is_refused(tmp_path, bindir):
    """The air-gap bundle's archive must match the pinned sha256: a fake one
    is refused, and with no system Python to fall back on the helper fails."""
    machine = os.uname().machine
    if machine not in ("x86_64", "aarch64"):
        pytest.skip("pinned triples tested on x86_64 / aarch64 hosts")
    triple, _ = _linux_triple_and_sum(machine)
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    _fake_archive(bundle, triple)
    done = _run(_env(tmp_path, bindir, SYSMANAGE_PYTHON_BUNDLE=str(bundle)))
    assert done.returncode != 0
    assert "refusing to install it" in done.stderr
    assert not (tmp_path / "opt" / "python").exists()


def test_a_previously_installed_pinned_build_is_reused(tmp_path, bindir):
    machine = os.uname().machine
    if machine not in ("x86_64", "aarch64"):
        pytest.skip("pinned triples tested on x86_64 / aarch64 hosts")
    triple, _ = _linux_triple_and_sum(machine)
    _fake_python(bindir, "python3", "3.12", "OpenSSL 3.0.13 30 Jan 2024")
    prefix = tmp_path / "opt" / "python"
    (prefix / "bin").mkdir(parents=True)
    (prefix / "bin" / "python3").write_text("#!/bin/sh\n", encoding="utf-8")
    (prefix / "bin" / "python3").chmod(0o755)
    (prefix / ".sysmanage-python").write_text(_archive_name(triple) + "\n")
    done = _run(_env(tmp_path, bindir))
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == str(prefix / "bin" / "python3")


def test_fetch_archive_without_a_build_for_the_arch_fails(tmp_path, bindir):
    done = _run(
        _env(tmp_path, bindir),
        "--fetch-archive",
        str(tmp_path / "out"),
        "--arch",
        "mips",
    )
    assert done.returncode != 0
    assert "no pinned Python for the mips architecture" in done.stderr


def test_fetch_archive_copies_only_a_verified_archive(tmp_path, bindir):
    """OBS's vendor tarball carries the archives: the bundle's copy is put in
    DIR only when its sha256 is the pinned one."""
    triple, digest = _linux_triple_and_sum("aarch64")
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    archive = _fake_archive(bundle, triple)
    assert hashlib.sha256(archive.read_bytes()).hexdigest() != digest
    out = tmp_path / "out"
    done = _run(
        _env(tmp_path, bindir, SYSMANAGE_PYTHON_BUNDLE=str(bundle)),
        "--fetch-archive",
        str(out),
        "--arch",
        "aarch64",
    )
    assert done.returncode != 0
    assert not out.exists() or not any(out.iterdir())


def test_both_helpers_carry_the_same_pin():
    """pinned_python_refresh.py rewrites both (group "server-linux")."""
    mac = MACOS.read_text(encoding="utf-8")
    for name in ("PBS_TAG", "PBS_PYTHON", "PBS_OPENSSL"):
        found = re.search(rf'^{name}="([^"]*)"', mac, re.M)
        assert found and found.group(1) == _pinned(name), name


def test_the_macos_helper_keeps_only_a_capable_python():
    """The same rule as the Linux helper: 3.11+ and OpenSSL 3.5+ /
    LibreSSL 4.3+ (Apple's LibreSSL and python.org's OpenSSL 3.0 fail)."""
    text = MACOS.read_text(encoding="utf-8")
    assert 'floor = (3, 5) if m and m.group(1) == "OpenSSL" else (4, 3)' in text
    assert "MIN_MINOR=11" in text
    assert 'PREFIX="/usr/local/lib/sysmanage/python"' in text


def test_every_package_builds_the_venv_from_the_helper():
    """The deb postinst, the CentOS-family %post, the openSUSE %install and
    the macOS postinstall all take the interpreter the helper prints."""
    deb = (ROOT / "installer/ubuntu/debian/postinst").read_text(encoding="utf-8")
    assert "install-python-linux.sh)" in deb
    assert '"$SYSMANAGE_PYTHON" -m venv .venv.new' in deb
    centos = (ROOT / "installer/centos/sysmanage.spec").read_text(encoding="utf-8")
    assert "install-python-linux.sh --python %{python3_bin}" in centos
    assert '"$SYSMANAGE_PYTHON" -m venv .venv.new' in centos
    assert "/usr/share/sysmanage/python/" in centos
    suse = (ROOT / "installer/opensuse/sysmanage.spec").read_text(encoding="utf-8")
    assert "--prefix %{buildroot}/opt/sysmanage/python" in suse
    assert '"$SYSMANAGE_PYTHON" -m venv %{buildroot}/opt/sysmanage/.venv' in suse
    mac = (ROOT / "installer/macos/postinstall.sh").read_text(encoding="utf-8")
    assert "install-python-macos.sh" in mac
    assert '"$SERVER_PY" -m venv .venv.new' in mac
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    assert "installer/python/install-python-macos.sh" in makefile


def test_rpm_source_tarballs_carry_the_helper():
    """Every place that makes an RPM source tarball copies the helper the
    spec uses (a missing file fails rpmbuild's %install)."""
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    workflow = (ROOT / ".github/workflows/build-and-release.yml").read_text(
        encoding="utf-8"
    )
    openbao = "install-openbao-linux.sh"
    assert makefile.count("cp installer/python/install-python-linux.sh") >= 2
    assert makefile.count(
        'cp "$$WORKSPACE/installer/python/install-python-linux.sh"'
    ) == makefile.count(f'"$$WORKSPACE/installer/openbao/{openbao}"')
    assert workflow.count("installer/python/install-python-linux.sh /tmp/") == (
        workflow.count(f"installer/openbao/{openbao} /tmp/")
    )


AGENT_PINNED = (
    ROOT.parent / "sysmanage-agent" / "installer" / "python" / "pinned_python.py"
)


@pytest.mark.skipif(
    not AGENT_PINNED.is_file(),
    reason="needs the sysmanage-agent checkout beside this one",
)
def test_the_server_runs_the_agents_pinned_runtime():
    """The server's Linux and macOS helpers install exactly the build the
    agent's pinned_python.py pins: same tag, Python, OpenSSL and, for every
    triple both carry, the same sha256 (28.18 "the same pinned runtime as
    the agent").  bundled-components.yaml holds the scalars together across
    the repositories (same: pbs-tag / pbs-python / pbs-openssl); this checks
    the digests too.  Skipped where only this repository is checked out."""
    agent = AGENT_PINNED.read_text(encoding="utf-8")
    agent_sums = dict(
        re.findall(r'^\s+"([a-z0-9_]+-[a-z0-9_-]+)": "([0-9a-f]{64})"', agent, re.M)
    )
    for helper in (LINUX, MACOS):
        text = helper.read_text(encoding="utf-8")
        for name in ("PBS_TAG", "PBS_PYTHON", "PBS_OPENSSL"):
            ours = re.search(rf'^{name}="([^"]*)"', text, re.M).group(1)
            theirs = re.search(rf'^{name} = "([^"]*)"', agent, re.M).group(1)
            assert ours == theirs, f"{helper.name} {name} {ours} != agent {theirs}"
        pairs = re.findall(r'TRIPLE="([^"]+)"\n\s+SHA256="([0-9a-f]{64})"', text)
        assert pairs, helper.name
        for triple, digest in pairs:
            assert agent_sums.get(triple) == digest, f"{helper.name} {triple}"
