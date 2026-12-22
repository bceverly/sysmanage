# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Every pip install in the Linux installers is hash-pinned (ROADMAP 28.28).

OpenSSF Scorecard (Pinned-Dependencies) flags any ``pip install`` without
--require-hashes: the deb postinst's riscv64 / ppc64el / s390x branch used to
install requirements-prod.txt unpinned from the wheels CI built for those
processors (alert 2835).  Those packages now install from
requirements-lock-wheels.txt, which debian/rules derives from the lock
(requirements_lock.py local-lock), and the wheel build itself works from the
lock.  The other installers followed on 2026-12-22: Alpine (locks derived
from requirements-lock.txt, one for an old Rust), the macOS server and canary
postinstalls, the OpenBSD bundle and dev-venv helpers, and the Windows server
and canary MSIs.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

INSTALLERS = [
    "installer/ubuntu/debian/postinst",
    "installer/ubuntu/debian/rules",
    "installer/centos/sysmanage.spec",
    "installer/opensuse/sysmanage.spec",
    "installer/snap/snapcraft.yaml",
    ".github/workflows/riscv64-wheels.yml",
]

# Every pip that installs, downloads or builds wheels, in these too.
ALL_PIP = [
    "installer/alpine/APKBUILD",
    "installer/macos/postinstall.sh",
    "installer/macos/canary-postinstall.sh",
    "installer/openbsd/build-libs.sh",
    "scripts/link-openbsd-package.sh",
    "installer/windows/install.ps1",
    "installer/windows/build-msi.ps1",
    "installer/windows/build-canary-msi.ps1",
    "installer/windows/install-canary.ps1",
]

_PIP_INSTALL = re.compile(r"\bpip3?\s+install\b")
_PIP_ANY = re.compile(r"\bpip3?\s+(install|download|wheel)\b")
# A dry run that only writes pip's report installs nothing (the OpenBSD
# helpers ask it which installed packages pip would replace).
_RESOLVE_ONLY = re.compile(r"\bpip install\b.*--dry-run\b.*--report\b")
_MESSAGE = re.compile(r"^(echo|printf|Write-(Log|Host|Stage))\b")


def _commands(text):
    """Shell / PowerShell command lines with their backslash and backtick
    continuations joined, comments and messages dropped."""
    joined = re.sub(r"[\\`]\n\s*", " ", text)
    for line in joined.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and not _MESSAGE.match(stripped):
            yield stripped


def _read(name):
    return (ROOT / name).read_text(encoding="utf-8")


@pytest.mark.parametrize("name", INSTALLERS)
def test_every_pip_install_requires_hashes(name):
    unpinned = [
        line
        for line in _commands(_read(name))
        if _PIP_INSTALL.search(line) and "--require-hashes" not in line
    ]
    assert not unpinned, f"{name}: pip install without --require-hashes: {unpinned}"


@pytest.mark.parametrize("name", ALL_PIP)
def test_every_pip_install_download_and_wheel_requires_hashes(name):
    unpinned = [
        line
        for line in _commands(_read(name))
        if _PIP_ANY.search(line)
        and "--require-hashes" not in line
        and not _RESOLVE_ONLY.search(line)
    ]
    assert unpinned == [], f"{name}: pip without --require-hashes: {unpinned}"


@pytest.mark.parametrize("name", INSTALLERS + ALL_PIP)
def test_no_installer_installs_the_floor_list(name):
    for line in _commands(_read(name)):
        if _PIP_INSTALL.search(line) or " pip wheel " in f" {line} ":
            assert "requirements-prod.txt" not in line, f"{name}: {line}"


def test_the_deb_installs_its_wheels_from_the_derived_lock():
    rules = _read("installer/ubuntu/debian/rules")
    assert "requirements_lock.py local-lock $(WHEEL_ARCH)-wheels" in rules
    assert "opt/sysmanage/requirements-lock-wheels.txt requirements-lock.txt" in rules
    postinst = _read("installer/ubuntu/debian/postinst")
    assert (
        "scripts/requirements_lock.py verify wheels requirements-lock-wheels.txt"
        in postinst
    )
    assert (
        "--require-hashes --no-index --find-links /opt/sysmanage/wheels"
        " -r requirements-lock-wheels.txt" in postinst
    )
    assert "$WHEELS" not in postinst


def test_the_pinned_pip_lock_ships_where_it_is_used():
    assert "requirements-lock-pip.txt opt/sysmanage/" in _read(
        "installer/ubuntu/debian/install"
    )
    spec = _read("installer/centos/sysmanage.spec")
    assert "install -m 644 requirements-lock-pip.txt" in spec
    workflow = _read(".github/workflows/build-and-release.yml")
    # Both the OBS and the COPR source tarballs carry the locks the specs read.
    assert (
        workflow.count(
            'cp "$WORKSPACE"/requirements-lock.txt "$WORKSPACE"/requirements-lock-pip.txt'
        )
        == 2
    )


def test_the_wheel_build_works_from_the_lock():
    workflow = _read(".github/workflows/riscv64-wheels.yml")
    assert "local-lock --prefer-local" in workflow
    assert "--require-hashes" in workflow
    assert "-r /tmp/build-lock.txt" in workflow
    assert "hashFiles('requirements-lock.txt'" in workflow


def test_alpine_installs_a_derived_lock_and_carries_it():
    apkbuild = _read("installer/alpine/APKBUILD")
    for lock in (
        "installer/alpine/requirements-lock-alpine.txt",
        "installer/alpine/requirements-lock-alpine-old-rust.txt",
    ):
        assert lock in apkbuild
        assert "\n# derive: --require fastapi --require uvicorn" in _read(lock)
    local = _read("installer/alpine/docker-build.sh")
    assert "cp /workspace/requirements-lock.txt" in local
    assert "installer/alpine/requirements-lock-alpine*.txt" in local


def test_the_canary_lock_ships_with_both_canary_packages():
    lock = _read("canary/requirements-lock-canary.txt")
    assert "--standalone" in lock and "--python 3.8" in lock
    makefile = _read("Makefile")
    assert (
        "install -m 644 canary/requirements-lock-canary.txt scripts/requirements_lock.py"
        in makefile
    )
    postinstall = _read("installer/macos/canary-postinstall.sh")
    assert 'LOCK="$SHARE/requirements-lock-canary.txt"' in postinstall
    assert '"$SHARE/requirements_lock.py" verify "$PINNED" "$LOCK"' in postinstall
    build = _read("installer/windows/build-canary-msi.ps1")
    assert "canary\\requirements-lock-canary.txt" in build
    assert 'requirements_lock.py") verify $wheelDir $lockFile' in build
    assert "Copy-Item $lockFile $wheelDir" in build
    assert "-r $CanaryLock" in _read("installer/windows/install-canary.ps1")


def test_the_windows_msi_installs_its_wheels_from_a_derived_lock():
    build = _read("installer/windows/build-msi.ps1")
    assert "local-lock $WheelsDir $WheelsLock" in build
    assert (
        '--require-hashes -r (Join-Path $CurrentDir "requirements-lock.txt")' in build
    )
    wxs = _read("installer/windows/sysmanage.wxs")
    assert 'Source="requirements-lock-wheels.txt"' in wxs
    assert 'Source="..\\..\\requirements-lock.txt"' in wxs
    install = _read("installer/windows/install.ps1")
    assert '"requirements-lock-wheels.txt"' in install
    assert "pip install --require-hashes @PipSourceArgs" in install
    assert "requirements-prod.txt" not in install
    workflow = _read(".github/workflows/build-and-release.yml")
    assert (
        "wheels-arm64-locked-cp313-${{ hashFiles('requirements-lock.txt') }}"
        in workflow
    )


def test_openbsd_installs_hold_what_pip_adds_to_the_lock():
    for name in ("installer/openbsd/build-libs.sh", "scripts/link-openbsd-package.sh"):
        text = _read(name)
        assert "requirements-lock-pip.txt" in text, name
        assert "not-installed --plain" in text, name
        assert "--dry-run" in text and "not-installed \\\n\t--report" in text, name
        assert "--require-hashes -c" in text, name


def test_the_aur_package_builds_its_venv_from_the_lock():
    """The Arch package (2026-12-22) used to depend on Arch's python-*
    packages, a hand-written list that had drifted from requirements-prod.txt,
    and built no venv for its unit.  It now builds /opt/sysmanage/.venv like
    the deb and RPM: hash-pinned, checked against both digests, swapped in."""
    builder = "packaging/aur/build-venv.sh"
    unpinned = [
        line
        for line in _commands(_read(builder))
        if _PIP_ANY.search(line) and "--require-hashes" not in line
    ]
    assert unpinned == [], f"{builder}: pip without --require-hashes: {unpinned}"
    text = _read(builder)
    assert "pip download --quiet --require-hashes -d" in text
    assert 'scripts/requirements_lock.py verify "$PINNED" requirements-lock.txt' in text
    assert "--require-hashes --no-index --find-links" in text
    assert "-r requirements-lock-pip.txt" in text
    assert not [c for c in _commands(text) if "requirements-prod.txt" in c]
    pkgbuild = _read("packaging/aur/PKGBUILD")
    for shipped in ("requirements-lock.txt", "requirements-lock-pip.txt"):
        assert f'install -m 0644 {shipped} "${{pkgdir}}/opt/sysmanage/{shipped}"' in (
            pkgbuild
        )
    assert "cp -r scripts" in pkgbuild
    assert "packaging/aur/build-venv.sh" in pkgbuild
    depends = pkgbuild.split("depends=(", 1)[1].split(")", 1)[0]
    assert "'python-" not in depends, depends
    install = _read("packaging/aur/sysmanage.install")
    assert "/usr/share/sysmanage/build-venv.sh" in install
    service = _read("installer/opensuse/sysmanage.service")
    assert "ExecStart=/opt/sysmanage/.venv/bin/python -m backend.main" in service


def test_the_aur_package_serves_the_console_like_the_rpm():
    """The Arch package (2026-12-22) shipped no TLS snippets, no conf.d
    include in Arch's nginx.conf and no OpenBAO.  It now gets openSUSE's
    generated TLS blocks, adds the include once, and carries the pinned bao
    (Arch's openbao 2.7 has no "file" storage), held to bao-sha256.txt."""
    install = _read("packaging/aur/sysmanage.install")
    assert install.count("# BEGIN GENERATED TLS PREFLIGHT") == 1
    assert install.count("# BEGIN GENERATED TLS MESSAGE") == 1
    assert "/etc/sysmanage/nginx/tls-listen.conf" in install
    assert "/etc/sysmanage/nginx/tls-certificate.conf" in install
    assert ".before-sysmanage" in install
    assert "conf[.]d/[*][.]conf|sysmanage-nginx[.]conf" in install
    assert "install-openbao-linux.sh --format pacman postinst" in install
    pkgbuild = _read("packaging/aur/PKGBUILD")
    pins = {}
    for line in _read("installer/openbao/bao-sha256.txt").splitlines():
        if line and not line.startswith("#"):
            digest, name = line.split()
            pins[name] = digest
    version = re.search(r"^_baover=([0-9.]+)$", pkgbuild, re.M).group(1)
    for arch, asset in (("x86_64", "x86_64"), ("aarch64", "arm64")):
        name = f"bao_{version}_Linux_{asset}.tar.gz"
        assert f"sha256sums_{arch}=('{pins[name]}')" in pkgbuild, name
    assert "conflicts=('openbao')" in pkgbuild
    assert "'!strip'" in pkgbuild
    renderer = _read("scripts/render_nginx_configs.py")
    assert '"packaging" / "aur" / "sysmanage.install"' in renderer
