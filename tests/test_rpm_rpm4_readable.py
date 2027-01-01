# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Every published server RPM is one rpm 4 can install and verify.

The x86_64 el9, azl3 and openSUSE RPMs (and sysmanage-nginx) are built on
Ubuntu 26.04, whose rpm 6 builds the v6 package format by default and signs
only in its new OpenPGP header.  rpm 4 (EL8, EL9, Azure Linux, SUSE) reads
neither the v6 signature (dnf's gpgcheck=1 refused the agent's signed 3.16.1.x
x86_64 RPMs as unsigned) nor was it proven to install v6 packages.  Decided
2026-12-23: build v4 (--define "_rpmformat 4", which rpm 4 ignores) and
re-sign with --resign --rpmv4, as sysmanage-agent does.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/build-and-release.yml"


def _read(path):
    return path.read_text(encoding="utf-8")


def _rpmbuild_calls(text):
    """Every line that runs rpmbuild (not `command -v rpmbuild`, not prose)."""
    return [
        line
        for line in text.splitlines()
        if re.search(r"\brpmbuild\s+(-b|--define|--quiet)", line)
        and not line.lstrip().startswith("#")
    ]


def _signing_step():
    workflow = _read(WORKFLOW)
    start = workflow.index("# Sign the server RPMs.")
    return workflow[start : workflow.index("RPM-GPG-KEY-sysmanage", start)]


def test_every_local_rpmbuild_builds_the_v4_package_format():
    calls = _rpmbuild_calls(_read(ROOT / "Makefile"))
    # installer-rpm-centos, installer-rpm-opensuse and the Copr SRPM target.
    assert len(calls) == 3
    for line in calls:
        assert '--define "_rpmformat 4"' in line, line


def test_the_release_srpm_and_nginx_rpm_build_the_v4_package_format():
    calls = _rpmbuild_calls(_read(WORKFLOW))
    assert len(calls) == 1
    assert '--define "_rpmformat 4"' in calls[0]
    nginx = _read(ROOT / "installer/nginx-pq/package-linux.sh")
    assert '--define "_rpmformat 4" --define "_build_id_links none"' in nginx
    assert "is not in the v4 package format" in nginx


def test_the_release_refuses_a_binary_rpm_not_in_the_v4_format():
    workflow = _read(WORKFLOW)
    # The lead's major version byte (3 = v4); rpm 4.18 has no RPMFORMAT tag.
    check = """if [ "$(od -An -tu1 -j4 -N1 "$r" | tr -d ' ')" != 3 ]; then"""
    # After `make installer-rpm-centos` (el9, azl3) and the openSUSE build.
    assert workflow.count(check) == 2
    assert workflow.count("is not in the v4 package format") == 2


def test_the_release_adds_the_v4_header_signature():
    step = _signing_step()
    assert (
        "if rpmsign --help 2>&1 | grep -q -- '--rpmv4'; then RPMV4=\"--rpmv4\"; fi"
        in step
    )
    assert "rpmsign --resign $RPMV4 \\" in step
    assert "rpmsign --addsign" not in step


def test_the_release_leaves_an_rpm4_signed_package_alone_and_checks_the_rest():
    step = _signing_step()
    check = "rpm -qp --qf '%{RSAHEADER:pgpsig}' \"$r\" 2>/dev/null"
    assert step.count(check) == 2
    assert '!= "(none)" ]; then\n                  continue' in step
    assert "has no v4 header signature after rpmsign" in step


def test_suse_venv_never_links_the_builders_own_python():
    """The openSUSE RPM's venv links a Python the installed system has.

    The release builds it on Ubuntu, where python3 is a toolcache copy under
    /opt/hostedtoolcache: 3.16.1.22's .venv/bin/python3 pointed there and the
    server could not start on any SUSE machine (lab, 2026-12-23).  A builder
    whose interpreter is not the system /usr/bin one bundles the pinned Python.
    """
    spec = _read(ROOT / "installer/opensuse/sysmanage.spec")
    guard = spec.index("SM_BUILD_PYTHON=%{suse_python_bin}")
    venv = spec.index('"$SYSMANAGE_PYTHON" -m venv %{buildroot}/opt/sysmanage/.venv')
    assert guard < venv
    block = spec[guard:venv]
    # Resolved on both sides: on a merged /usr, rpmbuild's PATH finds
    # /bin/python3.13, the same file as /usr/bin/python3.13 (lab, 2026-12-28).
    assert '!= "$(readlink -f /usr/bin/%{suse_python_bin})"' in block
    assert '--python "$SM_BUILD_PYTHON"' in block
    assert "--python %{suse_python_bin})" not in block


def test_suse_ppc64le_s390x_wheels_match_the_target_libraries():
    """OBS builds ppc64le and s390x with no network from CI-built wheels.

    They link the system's libraries: xmlsec built against jammy's
    libxmlsec1 did not load with Leap 16's, built without MD5 (s390x lab,
    2026-12-28).  Leap / SLES 16 take the set built on Leap 16, SLE 15 the
    jammy one, and deploy-obs carries both, each checked by local-lock.
    """
    spec = _read(ROOT / "installer/opensuse/sysmanage.spec")
    assert "SM_WHEELS=%{_builddir}/vendor/%{_arch}-wheels-leap16" in spec
    assert "SM_WHEELS=%{_builddir}/vendor/%{_arch}-wheels-jammy" in spec
    assert "Requires:       libxmlsec1.so.1()(64bit)" in spec
    workflow = _read(WORKFLOW)
    job = workflow[workflow.index("\n  deploy-obs:") :]
    assert 'pattern: "*-wheels-leap16"' in job
    assert 'pattern: "*-wheels-jammy"' in job
    assert "for SET in leap16 jammy; do" in job
    wheels = _read(ROOT / ".github/workflows/riscv64-wheels.yml")
    assert "name: ${{ matrix.arch }}-wheels-leap16" in wheels
