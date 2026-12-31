# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""sysmanage-nginx for riscv64, ppc64le and s390x is cross-compiled, never
built under emulation (ROADMAP 28.37).

The release built those six legs in QEMU containers (32-41 minutes each).
build-sysmanage-nginx-cross builds them with the runner's clang against the
C library of the release the binary is for (installer/cross/linux-sysroot.sh,
installer/cross/linux-toolchain.sh, installer/nginx-pq/
build-nginx-linux-cross.sh); QEMU only runs the finished packages
(installer/cross/smoke-packages.sh).  These tests keep it that way: no
target dropped, no build step under emulation, every package format smoke
tested.
"""

import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
CROSS = ROOT / "installer" / "cross"
NGINX = ROOT / "installer" / "nginx-pq"
LEGS = {
    "linux-riscv64",
    "linux-ppc64le",
    "linux-s390x",
    "alpine-ppc64le",
    "alpine-s390x",
    "alpine-riscv64",
}
EMULATED = ("riscv64", "ppc64le", "s390x")


def _load(name):
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


@pytest.fixture(name="release", scope="module")
def fixture_release():
    return _load("build-and-release.yml")


@pytest.fixture(name="job", scope="module")
def fixture_job(release):
    return release["jobs"]["build-sysmanage-nginx-cross"]


def _matrix(job):
    return job["strategy"]["matrix"]["include"]


def test_every_emulated_leg_is_cross_built_and_none_dropped(release, job):
    assert "build-sysmanage-nginx-emulated" not in release["jobs"]
    assert {leg["name"] for leg in _matrix(job)} == LEGS
    for leg in _matrix(job):
        assert leg["arch"] == leg["name"].split("-", 1)[1], leg["name"]
    # Optional, as the emulated job was: never holds back the release.
    assert job["continue-on-error"] is True
    assert "build-sysmanage-nginx-cross" in release["jobs"]["release-late"]["needs"]


def test_the_required_job_keeps_only_native_legs(release):
    for leg in _matrix(release["jobs"]["build-sysmanage-nginx"]):
        assert not leg["platform"].endswith(EMULATED), leg["name"]
        assert not leg["name"].endswith(EMULATED), leg["name"]


def test_the_prebuild_producer_builds_no_emulated_leg():
    producer = _load("prebuild.yml")["jobs"]["sysmanage-nginx"]
    for leg in _matrix(producer):
        assert not leg["platform"].endswith(EMULATED), leg["name"]
    steps = [s.get("name") for s in producer["steps"]]
    assert "Enable emulation" not in steps


def test_only_the_smoke_test_runs_under_emulation(job):
    for step in job["steps"]:
        run = step.get("run", "")
        emulated = "--platform" in run or "BINFMT_IMAGE" in run
        if step.get("name") == "Smoke test the packages under emulation":
            assert emulated
            assert "installer/cross/smoke-packages.sh" in run
            assert "--tests" in run
        else:
            assert not emulated, step.get("name")


def test_the_build_steps_are_the_cross_scripts(job):
    runs = "\n".join(s.get("run", "") for s in job["steps"])
    assert "installer/cross/linux-sysroot.sh" in runs
    assert "installer/nginx-pq/build-nginx-linux-cross.sh" in runs
    assert "installer/nginx-pq/build-nginx.sh" not in runs
    # The apk is packed by a native abuild, for the leg's processor.
    assert 'package-alpine.sh "$TREE" "$VERSION" nginx-pkgs "$ARCH"' in runs


def test_every_package_format_is_smoke_tested(job):
    for leg in _matrix(job):
        smoked = {pair.split("=", 1)[0] for pair in leg["smoke"].split()}
        assert smoked == set(leg["formats"].split()), leg["name"]
        for pair in leg["smoke"].split():
            assert "@sha256:" in pair, f"{leg['name']}: {pair} is not pinned"


def test_the_release_notes_name_each_missing_leg(release):
    step = [
        s
        for s in release["jobs"]["release"]["steps"]
        if s.get("name") == "List what is not in this release"
    ][0]
    for leg in LEGS:
        assert f'"{leg}"' in step["run"], leg
    # The job's display name, which that step looks up, is unchanged.
    assert release["jobs"]["build-sysmanage-nginx-cross"]["name"] == (
        "sysmanage-nginx (${{ matrix.name }})"
    )


def _leg(libc, arch):
    script = f'. "{CROSS / "linux-toolchain.sh"}"; linux_cross_leg {libc} {arch} && echo "$TRIPLE|$OPENSSL_TARGET|$BASELINE_CFLAGS"'
    out = subprocess.run(
        ["sh", "-c", script], capture_output=True, text=True, check=False
    )
    return out.returncode, out.stdout.strip()


@pytest.mark.parametrize(
    "libc,arch,triple,target,baseline",
    [
        (
            "gnu",
            "riscv64",
            "riscv64-linux-gnu",
            "linux64-riscv64",
            "-march=rv64gc -mabi=lp64d",
        ),
        (
            "gnu",
            "ppc64le",
            "powerpc64le-linux-gnu",
            "linux-ppc64le",
            "-mcpu=power8",
        ),
        ("gnu", "s390x", "s390x-linux-gnu", "linux64-s390x", "-march=z196"),
        (
            "musl",
            "riscv64",
            "riscv64-alpine-linux-musl",
            "linux64-riscv64",
            "-march=rv64gc -mabi=lp64d",
        ),
        (
            "musl",
            "ppc64le",
            "powerpc64le-alpine-linux-musl",
            "linux-ppc64le",
            "-mcpu=power8",
        ),
        (
            "musl",
            "s390x",
            "s390x-alpine-linux-musl",
            "linux64-s390x",
            "-march=z196",
        ),
    ],
)
def test_each_leg_has_an_explicit_baseline(
    libc, arch, triple, target, baseline
):  # pylint: disable=too-many-arguments,too-many-positional-arguments
    code, out = _leg(libc, arch)
    assert code == 0
    assert out == f"{triple}|{target}|{baseline}"


def test_an_unknown_leg_is_refused():
    code, _ = _leg("gnu", "mips64")
    assert code != 0


def _answers():
    answers = {}
    for line in (NGINX / "cross-answers").read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        os_name, feature, answer = line.split("\t")
        answers.setdefault(os_name, {})[feature] = answer
    return answers


def test_glibc_and_musl_answer_the_same_run_tests():
    answers = _answers()
    assert answers["linux-gnu"].keys() == answers["linux-musl"].keys()
    for feature in ("epoll", "sendfile()", "prctl(PR_SET_DUMPABLE)"):
        assert answers["linux-gnu"][feature] == "yes"


def test_the_sysroot_runs_nothing_of_the_target():
    text = (CROSS / "linux-sysroot.sh").read_text(encoding="utf-8")
    assert "--no-scripts" in text
    assert '--keys-dir "$KEYS"' in text
    # dnf: the processor's own metadata, and every package's signature.
    assert "--forcearch=" in text and "cachedir=" in text
    assert "rpm -K" in text
    assert "dpkg-deb -x" in text


def test_the_alpine_packager_can_pack_for_another_processor():
    text = (NGINX / "package-alpine.sh").read_text(encoding="utf-8")
    assert 'CARCH="$ARCH" CHOST="$ARCH" abuild -d' in text
    assert "abuild -r" in text


def test_the_smoke_test_installs_each_linux_format():
    text = (CROSS / "smoke-packages.sh").read_text(encoding="utf-8")
    for tool in ("dpkg -i", "rpm -i --nodeps", "apk add --allow-untrusted"):
        assert tool in text
    # Debian packages are named sysmanage-nginx_VERSION_ARCH.deb.
    assert "sysmanage-nginx_*" in text
