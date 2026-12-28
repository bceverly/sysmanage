# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Tests for the OS freshness audit (scripts/check_os_freshness.py).

Every test runs against saved API answers (the --offline mechanism); nothing
touches the network.
"""

import argparse
import importlib
import importlib.util
import sys
import json
import textwrap
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[1]
_SCRIPT = _REPO / "scripts" / "check_os_freshness.py"
TODAY = "2026-12-14"
EOL = "https://endoflife.date/api/{}.json"
COPR = (
    "https://copr.fedorainfracloud.org/api_3/project?ownername=bceverly&projectname={}"
)
LP = "https://api.launchpad.net/devel/~bceverly/+archive/ubuntu/{}"
OBS_META = "https://api.opensuse.org/source/home:bryaneverly/_meta"
OBS_PKG = "https://api.opensuse.org/source/home:bryaneverly/{}/_meta"
OBS_MIRROR = "https://download.opensuse.org/repositories/home:/bryaneverly/"


def _load():
    spec = importlib.util.spec_from_file_location("check_os_freshness", _SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


MOD = _load()
MOD_LIVE = sys.modules.get("os_freshness_live") or importlib.import_module(
    "os_freshness_live"
)
_REAL_BACKEND_SLUGS = MOD._backend_slugs

OS_BLOCK = """
operating_systems:
  ubuntu: {name: Ubuntu, eol_product: ubuntu, rule: lts}
  fedora: {name: Fedora, eol_product: fedora, rule: all_supported}
  rhel: {name: RHEL family (EPEL), eol_product: rhel, rule: all_supported}
  opensuse: {name: openSUSE Leap, eol_product: opensuse, rule: all_supported}
  alpine: {name: Alpine Linux, eol_product: alpine-linux, rule: all_supported}
  freebsd: {name: FreeBSD, eol_product: freebsd, rule: newest_point_per_major, cycle_pattern: '^\\d+\\.\\d+$'}
  openbsd: {name: OpenBSD, eol_product: openbsd, rule: newest, count: 2}
  arch: {name: Arch Linux, rule: rolling}
"""

CYCLES = {
    "ubuntu": [
        {
            "cycle": "26.10",
            "codename": "Stonking Stingray",
            "releaseDate": "2026-10-15",
            "eol": "2027-07-15",
            "lts": False,
        },
        {
            "cycle": "26.04",
            "codename": "Resolute Raccoon",
            "releaseDate": "2026-04-23",
            "eol": "2031-05-29",
            "lts": True,
        },
        {
            "cycle": "25.10",
            "codename": "Questing Quokka",
            "releaseDate": "2025-10-09",
            "eol": "2026-07-09",
            "lts": False,
        },
        {
            "cycle": "24.04",
            "codename": "Noble Numbat",
            "releaseDate": "2024-04-25",
            "eol": "2029-05-31",
            "lts": True,
        },
    ],
    "fedora": [
        {"cycle": "45", "releaseDate": "2026-11-03", "eol": "2027-12-08"},
        {"cycle": "44", "releaseDate": "2026-04-28", "eol": "2027-06-02"},
        {"cycle": "43", "releaseDate": "2025-10-28", "eol": "2026-12-02"},
    ],
    "rhel": [
        {
            "cycle": "10",
            "releaseDate": "2025-05-20",
            "eol": "2035-05-31",
            "lts": "2035-05-31",
        },
        {
            "cycle": "9",
            "releaseDate": "2022-05-17",
            "eol": "2032-05-31",
            "lts": "2032-05-31",
        },
    ],
    "opensuse": [
        {"cycle": "16.0", "releaseDate": "2025-10-01", "eol": "2027-10-31"},
        {"cycle": "15.6", "releaseDate": "2024-06-12", "eol": "2026-04-30"},
    ],
    "alpine-linux": [
        {"cycle": "3.23", "releaseDate": "2025-12-03", "eol": "2027-11-01"},
        {"cycle": "3.22", "releaseDate": "2025-05-30", "eol": "2027-01-12"},
        {"cycle": "3.20", "releaseDate": "2024-05-22", "eol": "2026-04-01"},
    ],
    "freebsd": [
        {"cycle": "15.1", "releaseDate": "2026-06-16", "eol": "2027-03-31"},
        {"cycle": "15", "releaseDate": "2025-12-02", "eol": "2029-12-31"},
        {"cycle": "14.4", "releaseDate": "2026-03-10", "eol": "2026-12-31"},
    ],
    "openbsd": [
        {"cycle": "8.0", "releaseDate": "2026-10-20", "eol": "2027-11-01"},
        {"cycle": "7.9", "releaseDate": "2026-05-19", "eol": "2027-06-01"},
        {"cycle": "7.8", "releaseDate": "2025-10-22", "eol": "2026-10-20"},
    ],
}


def _answers(cycles=None, **extra):
    data = {EOL.format(k): v for k, v in (cycles or CYCLES).items()}
    data.update(extra)
    return data


def _write_targets(tmp_path, channels, docs=""):
    path = tmp_path / "build-targets.yaml"
    path.write_text(
        "warning_days: 60\n"
        + OS_BLOCK
        + "channels:\n"
        + textwrap.indent(textwrap.dedent(channels), "  ")
        + docs,
        encoding="utf-8",
    )
    return path


def _run(
    tmp_path,
    channels,
    answers,
    docs="",
    env=None,
    live=True,
    agent=None,
    docs_repo=None,
    today=TODAY,
):
    targets = _write_targets(tmp_path, channels, docs)
    args = argparse.Namespace(
        targets=str(targets),
        server_repo=str(tmp_path / "no-server"),
        agent_repo=str(agent or tmp_path / "no-agent"),
        docs_repo=str(docs_repo or tmp_path / "no-docs"),
        offline=None,
        today=today,
        no_live=not live,
    )
    return MOD.run(args, fetch=MOD.Fetcher(answers), env=env or {})


def _titles(report, level=None):
    return [f.title for f in report.findings if level is None or f.level == level]


def _find(report, needle):
    hits = [f for f in report.findings if needle in f.title]
    assert hits, f"no finding containing {needle!r}; got {_titles(report)}"
    return hits[0]


ALPINE_OK = """
- id: agent-alpine
  product: agent
  kind: workflow
  title: Alpine downloads (agent)
  os: alpine
  targets: ["3.22", "3.23"]
"""


@pytest.fixture(autouse=True)
def _no_backend_slugs(monkeypatch):
    monkeypatch.setattr(MOD, "_backend_slugs", lambda: {})


def test_clean_run_exits_zero(tmp_path):
    status, report = _run(tmp_path, ALPINE_OK, _answers(), live=False)
    assert status == 0, report.render()
    assert not _titles(report, "ERROR")


def test_eol_target_is_an_error_with_remove_steps(tmp_path):
    chans = ALPINE_OK.replace('["3.22", "3.23"]', '["3.20", "3.22", "3.23"]')
    status, report = _run(tmp_path, chans, _answers(), live=False)
    assert status == 1
    fnd = _find(report, "Alpine Linux 3.20 is past end of life")
    assert fnd.level == "ERROR"
    assert "ended 2026-04-01" in fnd.what
    assert any("channel agent-alpine -> targets: remove '3.20'" in s for s in fnd.steps)
    assert fnd.steps[-1].startswith("Run make os-freshness")


def test_openbsd_new_release_pushes_minus_one_out(tmp_path):
    cycles = dict(CYCLES)
    cycles["openbsd"] = [
        {"cycle": "8.1", "releaseDate": "2027-04-20", "eol": "2028-05-01"}
    ] + CYCLES["openbsd"]
    chans = """
    - id: agent-openbsd
      product: agent
      kind: workflow
      title: OpenBSD packages (agent)
      os: openbsd
      targets: ["7.9", "8.0"]
      sources:
        - {repo: agent, job: build-openbsd-packages, key: openbsd-version}
    """
    status, report = _run(
        tmp_path, chans, _answers(cycles), live=False, today="2027-05-01"
    )
    assert status == 1
    missing = _find(report, "OpenBSD 8.1 is supported but the agent")
    assert "the 2 newest releases" in missing.what
    assert any(
        "build-openbsd-packages -> strategy.matrix -> openbsd-version: add '8.1'" in s
        for s in missing.steps
    )
    assert any("targets: add '8.1'" in s for s in missing.steps)
    out = _find(report, "OpenBSD 7.9 is out of support by our rule")
    assert any("openbsd-version: remove '7.9'" in s for s in out.steps)


def test_warning_window_is_a_warning_and_exit_zero(tmp_path):
    chans = """
    - id: server-freebsd
      product: server
      kind: workflow
      title: FreeBSD packages (server)
      os: freebsd
      targets: ["14.4", "15.1"]
    """
    status, report = _run(tmp_path, chans, _answers(), live=False)
    fnd = _find(report, "FreeBSD 14.4 reaches end of life in 17 day(s)")
    assert fnd.level == "WARNING"
    assert status == 0, report.render()


def test_freebsd_newest_point_per_major(tmp_path):
    chans = """
    - id: server-freebsd
      product: server
      kind: workflow
      title: FreeBSD packages (server)
      os: freebsd
      targets: ["14.4"]
    """
    status, report = _run(tmp_path, chans, _answers(), live=False)
    assert status == 1
    _find(report, "FreeBSD 15.1 is supported but the server")
    assert not [
        t for t in _titles(report) if "FreeBSD 15 " in t
    ]  # branch cycle filtered


def test_freebsd_point_per_major_takes_the_built_point_release(tmp_path):
    """FreeBSD 15 is built on its oldest supported point release (15.1) and
    14 on its newest (14.5 here 14.4): any supported point release of a
    branch covers it (2026-12-28: the audit failed on 15.2 for a deliberate
    15.1 build)."""
    cycles = dict(CYCLES)
    cycles["freebsd"] = [
        {"cycle": "15.2", "releaseDate": "2026-12-01", "eol": "2027-09-30"},
        {"cycle": "15.1", "releaseDate": "2026-06-16", "eol": "2027-03-31"},
        {"cycle": "15", "releaseDate": "2025-12-02", "eol": "2029-12-31"},
        {"cycle": "14.4", "releaseDate": "2026-03-10", "eol": "2026-12-31"},
    ]
    chans = """
    - id: server-freebsd
      product: server
      kind: workflow
      title: FreeBSD packages (server)
      os: freebsd
      targets: ["14.4", "15.1"]
    """
    old = OS_BLOCK
    try:
        globals()["OS_BLOCK"] = OS_BLOCK.replace(
            "rule: newest_point_per_major", "rule: point_per_major"
        )
        status, report = _run(tmp_path, chans, _answers(cycles), live=False)
    finally:
        globals()["OS_BLOCK"] = old
    assert not [t for t in _titles(report) if "15.2" in t], report.render()
    assert status == 0, report.render()


def test_point_per_major_asks_for_the_newest_of_an_unbuilt_branch(tmp_path):
    cycles = dict(CYCLES)
    cycles["freebsd"] = [
        {"cycle": "15.2", "releaseDate": "2026-12-01", "eol": "2027-09-30"},
        {"cycle": "15.1", "releaseDate": "2026-06-16", "eol": "2027-03-31"},
        {"cycle": "14.4", "releaseDate": "2026-03-10", "eol": "2026-12-31"},
    ]
    chans = """
    - id: server-freebsd
      product: server
      kind: workflow
      title: FreeBSD packages (server)
      os: freebsd
      targets: ["14.4"]
    """
    old = OS_BLOCK
    try:
        globals()["OS_BLOCK"] = OS_BLOCK.replace(
            "rule: newest_point_per_major", "rule: point_per_major"
        )
        status, report = _run(tmp_path, chans, _answers(cycles), live=False)
    finally:
        globals()["OS_BLOCK"] = old
    assert status == 1
    _find(report, "FreeBSD 15.2 is supported but the server")
    assert not [t for t in _titles(report) if "15.1" in t], report.render()


def test_ubuntu_lts_rule_resolves_codenames(tmp_path):
    chans = """
    - id: agent-launchpad
      product: agent
      kind: launchpad
      title: Launchpad PPA ppa:bceverly/sysmanage-agent
      owner: bceverly
      ppa: sysmanage-agent
      os: ubuntu
      names: {ubuntu: "{codename}"}
      targets: [noble]
    """
    status, report = _run(tmp_path, chans, _answers(), live=False)
    assert status == 1
    fnd = _find(report, "Ubuntu 26.04 (Resolute Raccoon) is supported but the agent")
    assert any("targets: add 'resolute'" in s for s in fnd.steps)
    assert not [t for t in _titles(report) if "26.10" in t]  # interim is optional


def test_unknown_release_is_an_error(tmp_path):
    chans = ALPINE_OK.replace('["3.22", "3.23"]', '["3.22", "3.23", "3.99"]')
    status, report = _run(tmp_path, chans, _answers(), live=False)
    assert status == 1
    _find(
        report,
        "Alpine Linux 3.99 in channel agent-alpine is not a release endoflife.date knows",
    )


def test_unquoted_release_number_is_rejected(tmp_path):
    chans = ALPINE_OK.replace('["3.22", "3.23"]', "[3.20]")
    status, report = _run(tmp_path, chans, _answers(), live=False)
    assert status == 1
    assert "must be quoted" in _find(report, "could not be read").what


def test_endoflife_unreachable_is_an_error(tmp_path):
    answers = _answers()
    del answers[EOL.format("alpine-linux")]
    status, report = _run(tmp_path, ALPINE_OK, answers, live=False)
    assert status == 1
    _find(report, "endoflife.date could not be read for Alpine Linux")


COPR_AGENT = """
- id: agent-copr
  product: agent
  kind: copr
  title: Fedora Copr bceverly/sysmanage-agent
  owner: bceverly
  project: sysmanage-agent
  names: {fedora: "fedora-{cycle}", rhel: "epel-{cycle}"}
  targets:
    epel-9: [x86_64, aarch64]
    epel-10: [x86_64, aarch64]
    fedora-44: [x86_64, aarch64]
    fedora-45: [x86_64, aarch64]
"""


def _copr(*chroots):
    return {"chroot_repos": {c: f"https://example.invalid/{c}" for c in chroots}}


def test_copr_drift_both_ways(tmp_path):
    live = _copr(
        "epel-9-x86_64",
        "epel-9-aarch64",
        "epel-10-x86_64",
        "epel-10-aarch64",
        "fedora-44-x86_64",
        "fedora-44-aarch64",
        "fedora-44-riscv64",
        "fedora-45-x86_64",
    )
    answers = _answers(**{COPR.format("sysmanage-agent"): live})
    status, report = _run(tmp_path, COPR_AGENT, answers, live=True)
    assert status == 1
    extra = _find(report, "Copr sysmanage-agent builds fedora-44-riscv64")
    assert any(
        "Fedora Copr: project sysmanage-agent -> Settings "
        "(https://copr.fedorainfracloud.org/coprs/bceverly/sysmanage-agent/edit/) "
        "-> Chroots: uncheck fedora-44-riscv64" in s
        for s in extra.steps
    )
    gone = _find(report, "Copr sysmanage-agent does not build fedora-45-aarch64")
    assert any("Chroots: check fedora-45-aarch64" in s for s in gone.steps)


def test_copr_eol_chroot_message_names_the_checkbox(tmp_path):
    chans = COPR_AGENT.replace(
        "    fedora-44:", "    fedora-43: [x86_64]\n    fedora-44:"
    )
    status, report = _run(tmp_path, chans, _answers(), live=False)
    assert status == 1
    fnd = _find(report, "Fedora 43 is past end of life")
    assert (
        "Fedora Copr: project sysmanage-agent -> Settings "
        "(https://copr.fedorainfracloud.org/coprs/bceverly/sysmanage-agent/edit/) "
        "-> Chroots: uncheck fedora-43-x86_64, then Update."
    ) in fnd.steps
    assert "Whose it is" in report.render() and "How to fix:" in report.render()


def test_copr_unreachable_is_a_warning(tmp_path):
    status, report = _run(tmp_path, COPR_AGENT, _answers(), live=True)
    assert status == 0, report.render()
    assert _find(report, "could not be read").level == "WARNING"


def test_launchpad_stale_series_and_processor_drift(tmp_path):
    chans = """
    - id: agent-launchpad
      product: agent
      kind: launchpad
      title: Launchpad PPA ppa:bceverly/sysmanage-agent
      owner: bceverly
      ppa: sysmanage-agent
      os: ubuntu
      names: {ubuntu: "{codename}"}
      processors: [amd64, arm64, riscv64]
      targets: [noble, resolute]
    """
    base = LP.format("sysmanage-agent")
    series = "https://api.launchpad.net/devel/ubuntu/{}"
    answers = _answers(
        **{
            base
            + "/processors": {
                "entries": [{"name": "amd64"}, {"name": "arm64"}, {"name": "s390x"}]
            },
            base
            + "?ws.op=getPublishedSources&status=Published": {
                "entries": [
                    {
                        "source_package_name": "sysmanage-agent",
                        "source_package_version": "3.16.0.18",
                        "distro_series_link": series.format("noble"),
                    },
                    {
                        "source_package_name": "sysmanage-agent",
                        "source_package_version": "3.0.1.4",
                        "distro_series_link": series.format("questing"),
                    },
                ]
            },
        }
    )
    status, report = _run(tmp_path, chans, answers, live=True)
    assert status == 1
    stale = _find(report, "still publishes for questing")
    assert any("+delete-packages" in s for s in stale.steps)
    _find(report, "has nothing published for resolute")
    _find(report, "builds on s390x, which build-targets.yaml does not declare")
    proc = _find(report, "does not build on riscv64")
    assert any("/+edit -> Processors: check riscv64" in s for s in proc.steps)


OBS_CHANNEL = """
- id: server-obs
  product: server
  kind: obs
  title: OBS home:bryaneverly/sysmanage
  project: home:bryaneverly
  package: sysmanage
  names: {opensuse: "{cycle}"}
  targets:
    "16.0": {archs: [x86_64, aarch64, s390x], covers: ["opensuse 16.0"]}
"""

PROJECT_META = """<project name="home:bryaneverly">
  <repository name="16.0"><path project="openSUSE:Leap:16.0" repository="standard"/>
    <arch>x86_64</arch><arch>aarch64</arch><arch>s390x</arch></repository>
  <repository name="openSUSE_Tumbleweed"><arch>x86_64</arch></repository>
</project>"""

PACKAGE_META = """<package name="sysmanage" project="home:bryaneverly">
  <build><disable repository="16.0" arch="s390x"/><disable repository="openSUSE_Tumbleweed"/></build>
</package>"""


def test_obs_arch_missing_with_credentials(tmp_path):
    answers = _answers(
        **{OBS_META: PROJECT_META, OBS_PKG.format("sysmanage"): PACKAGE_META}
    )
    env = {"OBS_USERNAME": "u", "OBS_PASSWORD": "p"}
    status, report = _run(tmp_path, OBS_CHANNEL, answers, env=env, live=True)
    assert status == 1
    fnd = _find(report, "repository 16.0 does not build s390x")
    assert fnd.level == "ERROR"
    assert any("check architecture s390x" in s for s in fnd.steps)
    assert not [
        t for t in _titles(report) if "openSUSE_Tumbleweed" in t
    ]  # disabled for the package


def test_obs_project_level_disable_counts(tmp_path):
    """i586 switched off for the whole project (red circle with a slash in the
    web UI) is not built, so it is not "an undeclared architecture"
    (2026-12-28: the audit reported Tumbleweed i586, which was disabled)."""
    project = """<project name="home:bryaneverly">
  <build><disable arch="i586"/></build>
  <repository name="16.0"><arch>x86_64</arch><arch>aarch64</arch><arch>s390x</arch></repository>
  <repository name="openSUSE_Tumbleweed"><arch>x86_64</arch><arch>i586</arch></repository>
</project>"""
    package = """<package name="sysmanage" project="home:bryaneverly">
  <build><enable repository="16.0" arch="s390x"/></build>
</package>"""
    chan = OBS_CHANNEL.replace(
        '    "16.0": {archs: [x86_64, aarch64, s390x], covers: ["opensuse 16.0"]}',
        '    "16.0": {archs: [x86_64, aarch64, s390x], covers: ["opensuse 16.0"]}\n'
        '    "openSUSE_Tumbleweed": {archs: [x86_64], covers: ["opensuse tumbleweed"]}',
    )
    answers = _answers(**{OBS_META: project, OBS_PKG.format("sysmanage"): package})
    env = {"OBS_USERNAME": "u", "OBS_PASSWORD": "p"}
    _, report = _run(tmp_path, chan, answers, env=env, live=True)
    assert not [t for t in _titles(report) if "i586" in t], report.render()
    assert not [t for t in _titles(report) if "does not build s390x" in t]


def test_obs_package_enable_overrides_project_disable():
    live = MOD_LIVE._apply_disables(
        {"r": {"x86_64", "i586"}},
        "<project><build><disable/></build></project>",
        '<package><build><enable arch="x86_64"/></build></package>',
    )
    assert live == {"r": {"x86_64"}}


def test_obs_without_credentials_reads_public_mirror(tmp_path):
    answers = _answers(
        **{
            OBS_MIRROR: '<a href="./16.0/">16.0/</a> <a href="./16.1/">16.1/</a>',
            OBS_MIRROR
            + "16.0/": '<a href="./x86_64/">x</a><a href="./aarch64/">a</a><a href="./src/">s</a>',
            OBS_MIRROR + "16.1/": '<a href="./x86_64/">x</a>',
        }
    )
    status, report = _run(tmp_path, OBS_CHANNEL, answers, live=True)
    assert _find(report, "OBS API not read").level == "NOTICE"
    assert _find(report, "repository 16.0 does not build s390x").level == "WARNING"
    assert _find(report, "has repository 16.1").level == "WARNING"
    assert status == 0, report.render()


OBS_RESULT = (
    "https://api.opensuse.org/public/build/home:bryaneverly/_result?package=sysmanage"
)
RESULT_XML = """<resultlist state="x">
  <result project="home:bryaneverly" repository="16.0" arch="x86_64" code="published" state="published">
    <status package="sysmanage" code="unresolvable">
      <details>nothing provides systemd-rpm-macros</details>
    </status>
  </result>
  <result project="home:bryaneverly" repository="16.0" arch="aarch64" code="published" state="published">
    <status package="sysmanage" code="succeeded"/>
  </result>
</resultlist>"""


def test_obs_build_results_name_the_missing_package(tmp_path):
    answers = _answers(
        **{
            OBS_META: PROJECT_META,
            OBS_PKG.format("sysmanage"): PACKAGE_META,
            OBS_RESULT: RESULT_XML,
        }
    )
    env = {"OBS_USERNAME": "u", "OBS_PASSWORD": "p"}
    _, report = _run(tmp_path, OBS_CHANNEL, answers, env=env, live=True)
    fnd = _find(
        report, "16.0/x86_64 is unresolvable (nothing provides systemd-rpm-macros)"
    )
    assert fnd.level == "WARNING"  # a report, never a release gate
    assert "spec asks for a name" in fnd.whose
    assert not [t for t in _titles(report) if "16.0/aarch64 is" in t]


def test_obs_build_results_unreadable_is_a_warning(tmp_path):
    answers = _answers(**{OBS_RESULT: "<html>not xml"})
    status, report = _run(tmp_path, OBS_CHANNEL, answers, live=True)
    assert _find(report, "OBS build results of home:bryaneverly/sysmanage").level == (
        "WARNING"
    )
    assert status == 0, report.render()


WORKFLOW = """
name: build
on: push
jobs:
  build-openbsd-packages:
    runs-on: ubuntu-latest
    strategy:
      matrix:
        openbsd-version: ['7.8', '8.0']
  bsd-runtime:
    runs-on: ubuntu-latest
    strategy:
      matrix:
        include:
          - {os: freebsd, release: '14.4'}
          - {os: netbsd, release: '10.1'}
"""


def test_workflow_matrix_mismatch(tmp_path):
    agent = tmp_path / "agent"
    (agent / ".github" / "workflows").mkdir(parents=True)
    (agent / ".github" / "workflows" / "build-and-release.yml").write_text(
        WORKFLOW, encoding="utf-8"
    )
    chans = """
    - id: agent-openbsd
      product: agent
      kind: workflow
      title: OpenBSD packages (agent)
      os: openbsd
      targets: ["7.9", "8.0"]
      sources:
        - {repo: agent, job: build-openbsd-packages, key: openbsd-version}
    - id: agent-freebsd
      product: agent
      kind: workflow
      title: FreeBSD packages (agent)
      os: freebsd
      targets: ["15.1"]
      sources:
        - {repo: agent, job: bsd-runtime, key: release, where: {os: freebsd}}
        - {repo: agent, job: no-such-job, key: release}
    """
    status, report = _run(tmp_path, chans, _answers(), live=False, agent=agent)
    assert status == 1
    fnd = _find(
        report,
        "sysmanage-agent/.github/workflows/build-and-release.yml disagrees "
        "with build-targets.yaml (channel agent-openbsd)",
    )
    assert "Only in build-targets.yaml: [7.9]; only in the workflow: [7.8]" in fnd.what
    assert any("openbsd-version: add 7.9" in s for s in fnd.steps)
    bsd = _find(report, "(channel agent-freebsd)")
    assert "lists [14.4]" in bsd.what
    _find(report, "has no job no-such-job")
    assert not [
        t for t in _titles(report) if "checkout not found" in t and "agent" in t
    ]


def test_absent_checkout_is_a_notice(tmp_path):
    chans = (
        ALPINE_OK.rstrip()
        + "\n  sources:\n    - {repo: agent, job: build-alpine, key: alpine-version}\n"
    )
    status, report = _run(tmp_path, chans, _answers(), live=False)
    assert status == 0, report.render()
    assert _find(report, "sysmanage-agent checkout not found").level == "NOTICE"


DOCS_CFG = """
docs:
  downloads: data/downloads.yaml
  capabilities: data/capabilities.yaml
  families:
    alpine: {os: alpine}
"""


def test_docs_release_list_mismatch(tmp_path):
    docs = tmp_path / "docs"
    (docs / "data").mkdir(parents=True)
    (docs / "data" / "downloads.yaml").write_text(
        textwrap.dedent("""
        products:
          - id: agent
            families:
              - id: alpine
                rows:
                  - release: "3.21"
                  - release: "3.22"
                  - release: Current releases
    """),
        encoding="utf-8",
    )
    (docs / "data" / "capabilities.yaml").write_text(
        'releases:\n  - id: alpine\n    releases: "3.22, 3.23"\n', encoding="utf-8"
    )
    status, report = _run(
        tmp_path, ALPINE_OK, _answers(), docs=DOCS_CFG, live=False, docs_repo=docs
    )
    assert status == 1
    fnd = _find(report, "Docs disagree with build-targets.yaml on Alpine Linux (agent")
    assert "lists Alpine Linux [3.21, 3.22]" in fnd.what
    assert any("add Alpine Linux 3.23" in s for s in fnd.steps)
    assert any("remove Alpine Linux 3.21" in s for s in fnd.steps)
    assert (
        len([f for f in report.findings if "Docs disagree" in f.title]) == 1
    )  # capabilities agrees


def test_slug_mismatch_with_backend_mapping():
    report = MOD.Report()
    config = MOD.load_config(_REPO / "build-targets.yaml")
    MOD.check_slugs(config, report, slugs={"alpine": "alpine"})
    assert _find(report, "slug for alpine differs").level == "ERROR"


def test_real_targets_file_agrees_with_backend_slugs():
    report = MOD.Report()
    config = MOD.load_config(_REPO / "build-targets.yaml")
    slugs = _REAL_BACKEND_SLUGS()
    assert slugs.get("openbsd") == "openbsd"
    MOD.check_slugs(config, report, slugs=slugs)
    assert not report.findings, report.render()


def test_offline_file_round_trip(tmp_path):
    answers = tmp_path / "answers.json"
    answers.write_text(json.dumps(_answers()), encoding="utf-8")
    targets = _write_targets(tmp_path, ALPINE_OK)
    status = MOD.main(
        [
            "--targets",
            str(targets),
            "--offline",
            str(answers),
            "--today",
            TODAY,
            "--no-live",
            "--server-repo",
            str(tmp_path),
            "--agent-repo",
            str(tmp_path / "x"),
            "--docs-repo",
            str(tmp_path / "y"),
        ]
    )
    assert status == 0


def test_pinned_base_file_source_and_notice(tmp_path):
    agent = tmp_path / "agent"
    (agent / "installer").mkdir(parents=True)
    (agent / "installer" / "flatpak.yaml").write_text(
        "runtime-version: '3.20'\n", encoding="utf-8"
    )
    chans = """
    - id: agent-nginx-image
      product: agent
      kind: pinned
      title: builder image
      pinned: true
      names: {alpine: "alpine:{cycle}"}
      targets: ["alpine:3.20"]
      sources:
        - {repo: agent, file: installer/flatpak.yaml, key: runtime-version}
    - id: agent-base
      product: agent
      kind: pinned
      title: pinned base
      pinned: true
      os: alpine
      targets: ["3.22"]
    """
    docs = DOCS_CFG
    status, report = _run(
        tmp_path, chans, _answers(), docs=docs, live=False, agent=agent
    )
    assert status == 1
    eol = _find(report, "Alpine Linux 3.20 is past end of life (builder image")
    assert not [
        s for s in eol.steps if "sysmanage-docs" in s
    ]  # pinned bases are not in the docs
    assert any("replace 'alpine:3.20' with a supported release" in s for s in eol.steps)
    drift = _find(report, "installer/flatpak.yaml disagrees with build-targets.yaml")
    assert "only in the file: [3.20]" in drift.what
    note = _find(report, "pinned base is pinned to Alpine Linux 3.22")
    assert note.level == "NOTICE" and "Alpine Linux 3.23" in note.what
    assert not [
        t for t in _titles(report) if "is supported but the agent" in t
    ]  # pinned: no rule
