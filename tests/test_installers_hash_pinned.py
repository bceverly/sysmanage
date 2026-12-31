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
    """The foreign-processor wheels are cross-built (ROADMAP 28.37) from the
    lock, every file held to its digest, and checked against it."""
    workflow = _read(".github/workflows/riscv64-wheels.yml")
    assert workflow.count("--require-hashes -r requirements-lock.txt") == 2
    assert workflow.count("sh installer/cross/linux-wheels.sh gnu") == 2
    assert "scripts/requirements_lock.py local-lock" in workflow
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
    assert "pip download --require-hashes @PipSourceArgs" in install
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
    pins512 = {}
    for line in _read("installer/openbao/bao-sha512.txt").splitlines():
        if line and not line.startswith("#"):
            digest, name = line.split()
            pins512[name] = digest
    version = re.search(r"^_baover=([0-9.]+)$", pkgbuild, re.M).group(1)
    for arch, asset in (("x86_64", "x86_64"), ("aarch64", "arm64")):
        name = f"bao_{version}_Linux_{asset}.tar.gz"
        assert f"sha256sums_{arch}=('{pins[name]}')" in pkgbuild, name
        assert f"sha512sums_{arch}=('{pins512[name]}')" in pkgbuild, name
    assert "sha512sums=('SKIP')" in pkgbuild  # the release job fills it in
    assert "conflicts=('openbao')" in pkgbuild
    assert "'!strip'" in pkgbuild
    renderer = _read("scripts/render_nginx_configs.py")
    assert '"packaging" / "aur" / "sysmanage.install"' in renderer


# --- 2026-12-22: air-gap media, ISO builders, vendor targets, build tools ---

_AIRGAP_HELPER = "scripts/airgap_pinned_wheels.sh"


def _pip_lines(name):
    return [line for line in _commands(_read(name)) if _PIP_ANY.search(line)]


def test_the_airgap_helper_fetches_every_file_hash_pinned():
    """scripts/airgap_pinned_wheels.sh is the one place the air-gap media and
    the ISO builders fetch Python files: every pip call --require-hashes, an
    sdist's build tools held to requirements-lock-build.txt, each set checked
    against both digests before it reaches the media."""
    lines = _pip_lines(_AIRGAP_HELPER)
    assert lines, "the helper runs no pip at all"
    assert [line for line in lines if "--require-hashes" not in line] == []
    text = _read(_AIRGAP_HELPER)
    assert text.count('--build-constraint "$BUILD_LOCK"') == 2
    assert '"$PY" -I "$CHECK" verify "$WORK/' in text
    for lock in ("$PIP_LOCK", "$LOCK", "$BUILD_LOCK"):
        assert f'-r "{lock}"' in text, lock
    assert text.count('"$PY" -I "$CHECK" verify') == 3
    assert "requirements-prod.txt" not in "".join(_commands(text))


def test_the_airgap_media_fetch_no_unpinned_python():
    """buildAirGapBundle.sh used to run `pip wheel -r requirements` (the
    floor list, or one curl'd from GitHub) and `pip download pip setuptools
    wheel`, unpinned, beside the lock.  Every Linux builder now calls the
    helper with the lock the package carries; Alpine needs no Python files."""
    name = "scripts/buildAirGapBundle.sh"
    assert _pip_lines(name) == []
    text = _read(name)
    assert text.count("sh /hashpin/airgap_pinned_wheels.sh ") == 5
    assert text.count('"${HASHPIN_MOUNTS[@]}"') == 5
    for mounted in (
        "airgap_pinned_wheels.sh",
        "requirements_lock.py",
        "requirements-lock-build.txt",
        "requirements-lock-pip.txt",
    ):
        assert f":/hashpin/{mounted}:ro" in text, mounted
    assert "/tmp/req.txt" not in text
    assert "rpm2archive" in text


def test_the_airgap_alpine_media_trusts_the_release_key():
    """The Alpine media checks the package against the published
    sysmanage-release key (apk verify) and installs without
    --allow-untrusted when it carries that key."""
    text = _read("scripts/buildAirGapBundle.sh")
    assert "/alpine/sysmanage-release.rsa.pub" in text
    assert 'apk verify "${PKG}.apk"' in text
    assert "TRUST=--allow-untrusted" in text
    assert "apk add --no-cache \\$TRUST" in text
    assert "apk add --no-cache --allow-untrusted" not in text


@pytest.mark.parametrize(
    "name", ["scripts/buildAgentIso.sh", "scripts/buildServerIso.sh"]
)
def test_the_iso_builders_fetch_the_lock_through_the_helper(name):
    assert _pip_lines(name) == []
    text = _read(name)
    assert 'sh "$SCRIPT_DIR/airgap_pinned_wheels.sh" "$PYTHON_BIN" "$LOCK_FILE"' in text
    assert "requirements-lock.txt" in text
    assert "REQ_FILE" not in text


def test_the_makefile_vendor_downloads_are_hash_pinned():
    """installer-rpm-opensuse, deploy-obs and deploy-copr vendored the floor
    list (requirements-prod.txt) and today's pip; they now download what the
    release workflow does, then hold the folder to both digests."""
    lines = [
        command.strip()
        for line in _commands(_read("Makefile"))
        for command in line.split(";")
        if re.search(r"\bpip3 download\b", command)
    ]
    assert lines
    assert [line for line in lines if "--require-hashes" not in line] == []
    assert [line for line in lines if "requirements-prod.txt" in line] == []
    makefile = _read("Makefile")
    assert makefile.count("requirements_lock.py verify") >= 1
    assert makefile.count('requirements_lock.py" verify /tmp/vendor') == 2


def test_the_build_tools_lock_is_derived_and_shared():
    """requirements-lock-build.txt pins the build backends an sdist build may
    pull (pip --build-constraint hash-checks every one), standalone so the
    same file serves sysmanage-agent (scripts/sync_cross_tooling.py)."""
    text = _read("requirements-lock-build.txt")
    assert "\n# derive: " in text and "--standalone" in text
    for tool in ("setuptools==", "wheel==", "maturin==", "cython==", "cmake=="):
        assert f"\n{tool}" in text, tool
    assert '"requirements-lock-build.txt"' in _read("scripts/sync_cross_tooling.py")
    agent = ROOT.parent / "sysmanage-agent" / "requirements-lock-build.txt"
    if agent.exists():
        assert agent.read_text(encoding="utf-8") == text
    # The cross build installs exactly those build tools (no build
    # isolation, which would fetch them for the target processor).
    cross = _read("installer/cross/linux-wheels.sh")
    assert '--require-hashes -r "$REPO/requirements-lock-build.txt"' in cross
    assert "--no-build-isolation" in cross


def test_psycopg_c_comes_from_its_pin_with_pinned_build_tools():
    """psycopg-c (no wheel on the BSDs) was installed from PyPI by name
    (make install-psycopg-c) or fetched against PyPI's own JSON digest (the
    OpenBSD distfile).  Both now use installer/bsd-python/runtime-extras.txt,
    and its build tools are requirements-lock-psycopg-c-build.txt's (it needs
    setuptools==84.1.0, which requirements-lock-build.txt cannot also pin)."""
    build = _read("requirements-lock-psycopg-c-build.txt")
    assert "\nsetuptools==84.1.0 " in build and "--standalone" in build
    makefile = _read("Makefile")
    assert (
        "--require-hashes -c installer/bsd-python/runtime-extras.txt" in makefile
        and "--build-constraint requirements-lock-psycopg-c-build.txt" in makefile
    )
    libs = _read("installer/openbsd/build-libs.sh")
    assert "urllib.request" not in libs and "pypi.org/pypi/psycopg-c" not in libs
    assert 'requirements_lock.py" sources' in libs
    assert 'EXTRAS="$SRC/installer/bsd-python/runtime-extras.txt"' in libs


def test_the_openbsd_bundle_is_held_to_both_digests():
    """pip accepts a file matching either digest; the OpenBSD bundle now
    downloads exactly what a dry run says it will install, holds that folder
    to both digests and installs from it alone."""
    libs = _read("installer/openbsd/build-libs.sh")
    assert '--report "${OUT}/pip-install.json"' in libs
    assert '-d "${OUT}/pip-pinned" -r "${OUT}/pip-install.txt"' in libs
    assert '"${OUT}/pip-pinned" "$SRC/requirements-lock.txt"' in libs
    assert '--no-index \\\n\t--find-links "${OUT}/pip-pinned"' in libs


def test_the_server_snap_holds_its_wheels_to_both_digests():
    snap = _read("installer/snap/snapcraft.yaml")
    assert "--only-binary=:all: --require-hashes -d $PINNED" in snap
    assert 'scripts/requirements_lock.py" verify $PINNED' in snap
    assert "--require-hashes --no-index --find-links $PINNED" in snap


def test_every_release_file_and_repo_package_carries_a_sha512():
    """scripts/release-checksums.sh (sysmanage-agent's, synced) writes a
    SHA-512 beside every release file and every R2 package with a .sha256,
    rewriting that .sha256 from the bytes published (RPMs are signed after
    their .sha256 was made)."""
    workflow = _read(".github/workflows/build-and-release.yml")
    assert "bash scripts/release-checksums.sh release-files" in workflow
    assert 'release-checksums.sh" --beside-sha256 repo/server' in workflow
    publish = workflow.index('release-checksums.sh" --beside-sha256 repo/server')
    assert (
        workflow.index("rpmsign")
        < publish
        < workflow.index("s3://${R2_BUCKET}/server/", publish)
    )
    assert (ROOT / "scripts" / "release-checksums.sh").exists()


def test_the_airgap_rpm_media_carry_their_dependencies():
    """The agent RPM requires config(sysmanage-agent), which only it
    provides: passed to `dnf download --resolve` with the real requires it
    failed the whole call, so the RHEL media carried no dependency RPMs."""
    text = _read("scripts/buildAirGapBundle.sh")
    assert text.count('grep -vE "^(rpmlib|config\\\\(|/|python\\\\(abi\\\\))"') == 2
    assert 'grep -v "^rpmlib\\\\|^config(\\\\|^/"' in text


def test_the_airgap_rpm_media_install_offline_from_their_own_repository():
    """The dnf media carry the whole closure (--alldeps, this architecture
    and noarch) as a repository and install from it with the host's online
    repositories left out; zypper gets --no-remote instead of dnf's
    --allowerasing, which it does not have."""
    text = _read("scripts/buildAirGapBundle.sh")
    assert text.count("dnf download --resolve --alldeps --arch=") == 4
    assert text.count("createrepo_c -q rpm-deps") == 2
    assert "--disablerepo=* --repofrompath=sysmanage-media," in text
    assert "--enablerepo=sysmanage-media" in text
    assert "OFFLINE=--no-remote" in text
    assert "zypper --non-interactive $OFFLINE install" in text
    assert "zypper install -y --allowerasing" not in text


def test_the_bsd_runtime_build_tools_are_hash_pinned():
    """installer/bsd-python/pinned-install.sh (synced to sysmanage-agent):
    pip from requirements-lock-pip.txt's wheel, every sdist built with
    --build-constraint, psycopg-c in its own pass with its own build lock
    (it needs setuptools 84.1.0; httptools needs 82.0.1 or older)."""
    helper = _read("installer/bsd-python/pinned-install.sh")
    lines = [
        line
        for line in _commands(helper)
        if re.search(r"\bpinned_pip (download|install)\b|-m pip\b", line)
    ]
    assert len(lines) == 5
    assert [line for line in lines if "--require-hashes" not in line] == []
    assert helper.count('--build-constraint "$BUILD_LOCK"') == 2
    assert helper.count('--build-constraint "$lock"') == 2
    assert 'SEPARATE="psycopg-c:requirements-lock-psycopg-c-build.txt"' in helper
    assert '"$PY" "$PIP_WHEEL/pip"' in helper
    assert helper.count('"$PY" -I "$CHECK" verify') == 2
    runtime = _read("installer/bsd-python/build-runtime.sh")
    assert 'sh "$HERE/pinned-install.sh" "$PY" "$WORK" $FILTERED' in runtime
    assert [line for line in _commands(runtime) if _PIP_ANY.search(line)] == []
    lab = _read("installer/bsd-lab/build-on-lab-host.sh")
    assert "requirements-lock-build.txt" in lab
    assert "requirements-lock-psycopg-c-build.txt" in lab
    assert '"installer/bsd-python/pinned-install.sh"' in _read(
        "scripts/sync_cross_tooling.py"
    )


def test_the_alpine_build_tools_are_hash_pinned():
    """The Alpine server package builds pydantic-core from source where no
    musllinux wheel exists; maturin (and its own build tools, where it has
    no wheel either) come from a hash-pinned build lock, the old-Rust one on
    Alpine 3.22, through the pinned pip's --build-constraint."""
    apkbuild = _read("installer/alpine/APKBUILD")
    assert "PIP_CONSTRAINT" not in apkbuild
    # download, wheel (source archives, ROADMAP 28.39) and install.
    assert apkbuild.count('--build-constraint "$_build_lock"') == 3
    assert "_build_lock=requirements-lock-build.txt" in apkbuild
    assert (
        "_build_lock=installer/alpine/requirements-lock-alpine-build-old-rust.txt"
        in apkbuild
    )
    assert "-r requirements-lock-pip.txt" in apkbuild
    old = _read("installer/alpine/requirements-lock-alpine-build-old-rust.txt")
    assert "\n# derive: " in old and "--standalone" in old
    assert "\nmaturin==1.11.5 " in old
    staged = _read("installer/alpine/docker-build.sh")
    assert "/workspace/requirements-lock-build.txt" in staged
    assert "/workspace/requirements-lock-pip.txt" in staged
    assert "requirements-lock-alpine*.txt" in staged


def test_ci_and_tool_venvs_take_pip_from_its_hashed_pin():
    """``pip install --upgrade pip`` fetched whatever pip PyPI served
    (ROADMAP 28.28, 2026-12-26): every CI job and tool venv installs pip
    from requirements-lock-pip.txt with --require-hashes.  The latest-deps
    canary takes the newest of everything on purpose."""
    unpinned = re.compile(r"install(?: --quiet)? (?:--upgrade|-U) pip\b")
    paths = [ROOT / "Makefile"] + sorted((ROOT / ".github/workflows").glob("*.yml"))
    found = [
        f"{path.relative_to(ROOT)}:{number}"
        for path in paths
        if path.name != "latest-deps-canary.yml"
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if unpinned.search(line)
    ]
    assert not found, found
