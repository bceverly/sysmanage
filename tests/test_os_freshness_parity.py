# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Server / agent parity in the OS freshness audit (ROADMAP 28.25).

The server and the agent must be built for the same operating systems,
releases and processors, unless build-targets.yaml lists the difference with
its reason; and the docs' download rows must show the processors we build.
Nothing here touches the network.
"""

import argparse
import importlib.util
import sys
import textwrap
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[1]
_SCRIPTS = _REPO / "scripts"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


MOD = _load("check_os_freshness", _SCRIPTS / "check_os_freshness.py")
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))
PARITY = _load("os_freshness_parity", _SCRIPTS / "os_freshness_parity.py")
SOURCES = _load("os_freshness_sources", _SCRIPTS / "os_freshness_sources.py")

OS_BLOCK = """
operating_systems:
  rhel: {name: RHEL family (EPEL), rule: all_supported}
  alpine: {name: Alpine Linux, rule: all_supported}
  freedesktop: {name: Freedesktop runtime (Flatpak), rule: pinned}
  windows: {name: Windows, rule: rolling}
"""

PAIR = """
- id: server-alpine
  product: server
  kind: workflow
  title: Alpine (server)
  os: alpine
  archs: [x86_64, aarch64]
  targets: ["3.22", "3.23"]
- id: agent-alpine
  product: agent
  kind: workflow
  title: Alpine (agent)
  os: alpine
  archs: [x86_64, aarch64]
  targets: ["3.22", "3.23"]
"""

FLATPAK = """
- id: agent-flatpak
  product: agent
  kind: pinned
  title: Flatpak (agent)
  pinned: true
  os: freedesktop
  targets: ["25.08"]
"""


def _config(tmp_path, channels, extra=""):
    path = tmp_path / "build-targets.yaml"
    path.write_text(
        OS_BLOCK
        + "channels:\n"
        + textwrap.indent(textwrap.dedent(channels), "  ")
        + textwrap.dedent(extra),
        encoding="utf-8",
    )
    return MOD.load_config(path)


def _parity(tmp_path, channels, extra=""):
    report = MOD.Report()
    PARITY.check_parity(_config(tmp_path, channels, extra), report)
    return report


def _titles(report, level=None):
    return [f.title for f in report.findings if level is None or f.level == level]


def test_matching_products_are_clean(tmp_path):
    assert not _parity(tmp_path, PAIR).findings


def test_a_release_only_one_product_has_is_an_error(tmp_path):
    report = _parity(
        tmp_path, PAIR.replace('targets: ["3.22", "3.23"]\n', 'targets: ["3.22"]\n', 1)
    )
    assert _titles(report, "ERROR") == [
        "Alpine Linux 3.23 has the agent but not the server"
    ]
    fnd = report.findings[0]
    assert "x86_64" in fnd.what and "aarch64" in fnd.what
    assert any("differences" in step for step in fnd.steps)


def test_a_processor_only_one_product_has_is_an_error(tmp_path):
    channels = PAIR.replace("archs: [x86_64, aarch64]", "archs: [x86_64]", 1)
    report = _parity(tmp_path, channels)
    assert sorted(_titles(report, "ERROR")) == [
        "Alpine Linux 3.22 on aarch64 has the agent but not the server",
        "Alpine Linux 3.23 on aarch64 has the agent but not the server",
    ]


def test_processor_spellings_are_one_set(tmp_path):
    # amd64 / x64 / x86_64 and arm64 / aarch64 name the same processors.
    channels = PAIR.replace("archs: [x86_64, aarch64]", "archs: [amd64, arm64]", 1)
    assert not _parity(tmp_path, channels).findings


def test_a_listed_difference_with_a_reason_is_allowed(tmp_path):
    channels = PAIR.replace("archs: [x86_64, aarch64]", "archs: [x86_64]", 1)
    extra = """
    differences:
      - product: agent
        os: alpine
        processors: [aarch64]
        reason: test
    """
    assert not _parity(tmp_path, channels, extra).findings


def test_a_difference_limited_to_other_releases_does_not_cover(tmp_path):
    channels = PAIR.replace("archs: [x86_64, aarch64]", "archs: [x86_64]", 1)
    extra = """
    differences:
      - product: agent
        os: alpine
        releases: ["3.23"]
        processors: [aarch64]
        reason: test
    """
    report = _parity(tmp_path, channels, extra)
    assert _titles(report, "ERROR") == [
        "Alpine Linux 3.22 on aarch64 has the agent but not the server"
    ]


def test_a_channel_with_no_counterpart_must_be_listed(tmp_path):
    report = _parity(tmp_path, PAIR + FLATPAK)
    assert _titles(report, "ERROR") == [
        "Freedesktop runtime (Flatpak) 25.08 has the agent but not the server"
    ]
    extra = """
    differences:
      - channels: [agent-flatpak]
        reason: reporting-only build
    """
    assert not _parity(tmp_path, PAIR + FLATPAK, extra).findings


def test_a_file_declaring_one_product_only_is_not_compared(tmp_path):
    agent_only = PAIR[PAIR.index("- id: agent-alpine") :]
    assert not _parity(tmp_path, agent_only).findings


def test_a_difference_that_no_longer_occurs_is_a_warning(tmp_path):
    extra = """
    differences:
      - product: server
        os: alpine
        releases: ["3.21"]
        reason: gone
    """
    report = _parity(tmp_path, PAIR, extra)
    assert _titles(report, "WARNING") == [
        "Listed difference no longer occurs: differences[0] (server alpine)"
    ]


@pytest.mark.parametrize(
    "entry, needle",
    [
        ("- product: agent\n  os: alpine\n", "reason"),
        ("- channels: [nope]\n  reason: x\n", "unknown channel"),
        ("- product: both\n  os: alpine\n  reason: x\n", "product"),
        ("- product: agent\n  os: alpine\n  releases: [3.2]\n  reason: x\n", "quoted"),
    ],
)
def test_malformed_differences_are_refused(tmp_path, entry, needle):
    extra = "differences:\n" + textwrap.indent(entry, "  ")
    with pytest.raises(MOD.ConfigError, match=needle):
        PARITY.check_parity(_config(tmp_path, PAIR, extra), MOD.Report())


def test_the_audit_reports_malformed_differences_as_an_error(tmp_path):
    path = tmp_path / "build-targets.yaml"
    path.write_text(
        OS_BLOCK
        + "channels:\n"
        + textwrap.indent(textwrap.dedent(PAIR), "  ")
        + "differences:\n  - channels: [nope]\n    reason: x\n",
        encoding="utf-8",
    )
    args = argparse.Namespace(
        targets=str(path),
        server_repo=str(tmp_path / "s"),
        agent_repo=str(tmp_path / "a"),
        docs_repo=str(tmp_path / "d"),
        offline=None,
        today="2026-12-14",
        no_live=True,
    )
    status, report = MOD.run(args, fetch=MOD.Fetcher({}), env={})
    assert status == 1
    assert "build-targets.yaml differences could not be read" in _titles(report)


# ------------------------------------------------------------------ docs

DOCS = {"downloads": "data/downloads.yaml", "families": {"alpine": {"os": "alpine"}}}


def _docs_report(tmp_path, rows):
    config = _config(tmp_path, PAIR)
    config.docs = DOCS
    downloads = {
        "products": [{"id": "agent", "families": [{"id": "alpine", "rows": rows}]}]
    }
    report = MOD.Report()
    PARITY.check_docs_processors(config, downloads, SOURCES._split_release, report)
    return report


def test_docs_row_with_the_declared_processors_is_clean(tmp_path):
    rows = [
        {
            "release": "3.22",
            "files": [
                {"label": "x86_64", "path": "a.apk"},
                {"label": "aarch64", "path": "b.apk"},
                {"label": "sysmanage-nginx riscv64", "path": "n.apk"},
            ],
        },
        {"release": "3.23", "files": [{"label": "all processors", "path": "c"}]},
    ]
    assert not _docs_report(tmp_path, rows).findings


def test_docs_row_missing_a_processor_is_an_error(tmp_path):
    rows = [{"release": "3.22", "files": [{"label": "x86_64", "path": "a.apk"}]}]
    report = _docs_report(tmp_path, rows)
    assert _titles(report, "ERROR") == [
        "Docs show different processors for Alpine Linux 3.22 (agent (sysmanage-agent))"
    ]
    assert "shows [x86_64]" in report.findings[0].what


def test_row_processors_read_channels_and_chroots():
    row = {
        "channels": [
            {"kind": "ppa", "arches": ["amd64", "ppc64el"]},
            {"kind": "copr", "chroots": ["epel-9-s390x"]},
            {"kind": "rpm", "arch": "aarch64"},
        ],
        "files": [{"label": "x64 (.msi)"}, {"label": "Apple silicon and Intel"}],
    }
    assert PARITY.row_processors(row) == {
        "x86_64",
        "ppc64le",
        "s390x",
        "aarch64",
    }


def test_the_real_targets_file_has_server_agent_parity():
    report = MOD.Report()
    PARITY.check_parity(MOD.load_config(_REPO / "build-targets.yaml"), report)
    assert not report.findings, report.render()


def test_a_digest_pinned_matrix_image_matches_its_release():
    """Workflows pin images to a digest; build-targets.yaml names the release
    (the 2026-12-28 audit called alpine:3.22@sha256:... a different image)."""
    workflow = {
        "jobs": {
            "build": {
                "strategy": {
                    "matrix": {
                        "image": ["alpine:3.22@sha256:" + "4" * 64, "almalinux:8"],
                        "include": [{"image": "ubuntu:22.04@sha256:" + "f" * 64}],
                    }
                }
            }
        }
    }
    got = SOURCES.matrix_values(workflow, {"job": "build", "key": "image"})
    assert got == ["alpine:3.22", "almalinux:8", "ubuntu:22.04"]
