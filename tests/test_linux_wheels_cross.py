# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The riscv64, ppc64le and s390x wheels are cross-compiled, never built
under emulation (ROADMAP 28.37).

riscv64-wheels.yml built every set in a QEMU container of its release (2.5
to 3+ hours a set).  It now builds them with installer/cross/linux-wheels.sh:
crossenv over the target's own Python, the runner's clang against a sysroot
of the release's own packages (installer/cross/linux-sysroot.sh, made in a
native container), Rust with the target's standard library.  QEMU only
imports the finished wheels (installer/cross/smoke-wheels.sh).  These tests
keep it that way: no set dropped, no build step under emulation, every set
smoke tested, and the prebuilt store contract unchanged.
"""

import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "riscv64-wheels.yml"
CROSS = ROOT / "installer" / "cross"
SMOKE = "sh installer/cross/smoke-wheels.sh"


@pytest.fixture(name="workflow", scope="module")
def fixture_workflow():
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _steps(job):
    return job["steps"]


def _runs(job):
    return [str(step.get("run", "")) for step in _steps(job)]


def test_no_set_is_dropped(workflow):
    wheels = workflow["jobs"]["wheels"]["strategy"]["matrix"]
    assert wheels["release"] == ["resolute", "noble", "jammy"]
    assert wheels["arch"] == ["riscv64", "ppc64le", "s390x"]
    obs = workflow["jobs"]["obs-wheels"]["strategy"]["matrix"]
    assert obs["arch"] == ["ppc64le", "s390x"]


@pytest.mark.parametrize("name", ["wheels", "obs-wheels"])
def test_only_the_smoke_test_runs_under_emulation(workflow, name):
    job = workflow["jobs"][name]
    emulated = [run for run in _runs(job) if "--platform" in run]
    assert len(emulated) == 1 and SMOKE in emulated[0]
    builds = [run for run in _runs(job) if "linux-wheels.sh gnu" in run]
    assert len(builds) == 1 and "--platform" not in builds[0]
    sysroots = [run for run in _runs(job) if "linux-sysroot.sh" in run]
    assert len(sysroots) == 1 and "--platform" not in sysroots[0]
    assert job["timeout-minutes"] <= 90


@pytest.mark.parametrize("name", ["wheels", "obs-wheels"])
def test_the_prebuilt_store_contract_is_kept(workflow, name):
    job = workflow["jobs"][name]
    uses = [str(step.get("uses", "")) for step in _steps(job)]
    assert "./.github/actions/prebuilt-fetch" in uses
    assert "./.github/actions/prebuilt-pack" in uses
    assert workflow["env"]["PREBUILT_LOCK"] == "prebuilt/foreign-wheels.lock"
    # A set's key covers the cross recipe, so a change to it rebuilds.
    for path in ("installer/cross/linux-wheels.sh", "installer/cross/linux-sysroot.sh"):
        assert path in workflow["env"]["PREBUILT_INPUTS"]
    store = workflow["jobs"]["store"]
    assert store["with"]["lock"] == "prebuilt/foreign-wheels.lock"
    assert set(store["needs"]) == {"wheels", "obs-wheels"}


def test_the_python_is_the_packages_own(workflow):
    """The release's Python where the package uses it, else the pinned one:
    decided by the same script the package runs."""
    runs = "\n".join(_runs(workflow["jobs"]["wheels"]))
    assert "sh installer/python/install-python-linux.sh --prefix /tmp/py" in runs
    assert 'EXTRA="libpython$PY-dev python$PY-minimal"' in runs
    assert "--fetch-archive" in runs and "--arch x86_64" in runs
    obs = "\n".join(_runs(workflow["jobs"]["obs-wheels"]))
    assert "linux-wheels.sh packages leap" in obs


def test_the_package_lists():
    def packages(distro):
        return subprocess.run(
            ["sh", str(CROSS / "linux-wheels.sh"), "packages", distro],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.split()

    ubuntu = packages("ubuntu")
    for pkg in ("libxmlsec1-dev", "libpq-dev", "libssl-dev", "libjpeg-dev"):
        assert pkg in ubuntu
    leap = packages("leap")
    assert "libjpeg8-devel" in leap and "pkgconfig(xmlsec1-openssl)" in leap
    assert packages("alpine") == ["python3-dev"]


def test_the_cross_build_refuses_what_the_target_cannot_run():
    text = (CROSS / "linux-wheels.sh").read_text(encoding="utf-8")
    # The baseline: Rust's target features and the binaries (riscv64).
    assert "RUSTFLAGS must not change the CPU baseline" in text
    assert 'isa_binary_gate "$W/built"' in text
    assert 'linux_cross_check_elf "$so" "$allowed"' in text
    # Every download held to its digest; build tools from the build lock.
    assert 'pip_digests.py" check "$CROSS_DIR/tools.txt"' in text
    assert "--no-build-isolation --prefer-binary" in text
    # PyPI wheels only up to the release's own C library.
    assert "manylinux_2_${n}_$MACHINE" in text


def test_the_sysroot_takes_more_packages_and_runs_none():
    text = (CROSS / "linux-sysroot.sh").read_text(encoding="utf-8")
    assert "install --download-only --no-install-recommends" in text
    assert "--installroot" in text and "arch = %s" in text
    assert "long_double_abi" in text
    toolchain = (CROSS / "linux-toolchain.sh").read_text(encoding="utf-8")
    assert "SYSROOT-CFLAGS" in toolchain


def test_the_smoke_test_imports_every_compiled_module():
    text = (CROSS / "smoke-wheels.sh").read_text(encoding="utf-8")
    assert "--no-index --no-deps" in text
    assert "importlib.import_module(module)" in text
    assert "sys.exit(1 if failed or not modules else 0)" in text


def test_lxml_and_xmlsec_share_the_releases_libxml2():
    """xmlsec refuses an lxml with another libxml2 (PyPI's lxml bundles
    one): both are compiled against the release's (jammy ppc64le smoke test,
    2026-12-31)."""
    text = (CROSS / "linux-wheels.sh").read_text(encoding="utf-8")
    assert "--no-binary lxml,xmlsec" in text


# Alpine ppc64le / s390x / riscv64 (ROADMAP 28.37 sub-item 1).
RELEASE = ROOT / ".github" / "workflows" / "build-and-release.yml"
ALPINE = ROOT / "installer" / "alpine"


@pytest.fixture(name="release", scope="module")
def fixture_release():
    return yaml.safe_load(RELEASE.read_text(encoding="utf-8"))


def test_no_alpine_leg_is_dropped_or_emulated(release):
    assert "build-alpine-emulated" not in release["jobs"]
    job = release["jobs"]["build-alpine-cross"]
    matrix = job["strategy"]["matrix"]
    assert matrix["alpine-version"] == ["3.22", "3.23", "3.24", "3.25"]
    assert matrix["arch"] == ["ppc64le", "s390x", "riscv64"]
    for leg in matrix["include"]:
        # Packed in a native container; the processor is matrix.cross.
        assert leg["platform"] == "" and leg["cross"] == leg["arch"]
    assert job["timeout-minutes"] <= 60
    assert "build-alpine-cross" in release["jobs"]["release-late"]["needs"]
    native = release["jobs"]["build-alpine"]["strategy"]["matrix"]["include"]
    assert all(leg["cross"] == "" for leg in native)


def test_alpine_wheels_are_cross_built_and_only_the_smoke_test_emulated(release):
    steps = release["jobs"]["build-alpine-cross"]["steps"]
    cross = [s for s in steps if s.get("if") == "matrix.cross != ''"]
    runs = [str(s.get("run", "")) for s in cross]
    build = [r for r in runs if "linux-wheels.sh musl" in r]
    assert len(build) == 1 and "requirements-lock-alpine.txt" in build[0]
    emulated = [r for r in runs if "--platform" in r]
    assert len(emulated) == 1 and "smoke-wheels.sh" in emulated[0]
    assert "--site /usr/libexec/sysmanage/pip-packages" in emulated[0]
    pack = [s for s in steps if s.get("name") == "Build package in Alpine container"]
    assert 'SYSMANAGE_CROSS_ARCH="${CROSS_ARCH}"' in pack[0]["run"]
    # Nothing comes from the store for these legs any more.
    assert not [s for s in steps if "prebuilt-fetch" in str(s.get("uses", ""))]


def test_the_apk_is_packed_for_the_target_without_running_it():
    build = (ALPINE / "build-apk.sh").read_text(encoding="utf-8")
    assert 'CARCH="$CROSS_ARCH" CHOST="$CROSS_ARCH" abuild -d' in build
    assert 'exec llvm-strip "$@"' in build
    apkbuild = (ALPINE / "APKBUILD").read_text(encoding="utf-8")
    # pip installs the target's wheels only, named by the target's tags.
    assert '_pip_target="--only-binary=:all: --implementation cp' in apkbuild
    assert "--platform ${_tag}_$CARCH" in apkbuild
    assert '[ "${CBUILD:-}" != "${CHOST:-}" ]' in apkbuild
