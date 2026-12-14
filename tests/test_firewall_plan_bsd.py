# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Firewall role ports on pf, npf and macOS -- ROADMAP 28.16 G6.

Until 28.16 these builders returned an EMPTY plan, the endpoint queued it
and reported success.  Now pf and npf get real rules and macOS a refusal.
"""

import os
import shutil
import subprocess

import pytest

from backend.services import firewall_plan_bsd as bsd
from backend.services.firewall_plan_builder import (
    build_apply_role_ports_plan,
    build_remove_role_ports_plan,
    role_ports_refusal,
)
from backend.services.platform_refusal import (
    REASON_PER_APPLICATION_FIREWALL,
    PlatformRefusal,
    plan_is_empty,
)

# These run the plans' real sed edits on BSD config files.  Windows' Git sed
# cannot rename its temp file across drives (pytest's tmp is on another one),
# and the plans only ever run on the BSDs.
needs_sed = pytest.mark.skipif(
    shutil.which("sed") is None or os.name == "nt",
    reason="needs a POSIX sed (the plans run on the BSDs)",
)

WEB = [{"port": 80, "tcp": True, "udp": False}, {"port": 53, "tcp": True, "udp": True}]


@pytest.mark.parametrize("platform", ["FreeBSD", "OpenBSD"])
def test_pf_apply_writes_the_anchor_and_loads_it(platform):
    plan = build_apply_role_ports_plan({"platform": platform}, WEB, WEB[:1])
    assert plan["flavor"] == "pf"
    assert not plan_is_empty(plan)
    (anchor,) = plan["files"]
    assert anchor["path"] == "/etc/pf.anchors/sysmanage"
    lines = anchor["content"].splitlines()
    assert bsd.pf_rule("inet", "tcp", 80) in lines
    assert bsd.pf_rule("inet", "tcp", 53) in lines
    assert bsd.pf_rule("inet", "udp", 53) in lines
    assert bsd.pf_rule("inet6", "tcp", 80) in lines
    assert bsd.pf_rule("inet6", "udp", 53) not in lines
    argvs = [c["argv"] for c in plan["commands"]]
    # Checked before it is loaded, and the anchor is loaded last.
    assert argvs.index(["pfctl", "-nf", "/etc/pf.conf"]) < argvs.index(
        ["pfctl", "-f", "/etc/pf.conf"]
    )
    assert argvs[-1] == ["pfctl", "-a", "sysmanage", "-f", "/etc/pf.anchors/sysmanage"]
    assert all(c["sudo"] for c in plan["commands"])


def test_pf_apply_with_no_ports_still_rewrites_the_anchor():
    # The server sends the FULL set; an empty set must empty the anchor.
    plan = build_apply_role_ports_plan({"platform": "OpenBSD"}, [], [])
    assert "pass in" not in plan["files"][0]["content"]
    assert not plan_is_empty(plan)


def _run_sed(argv, path):
    """Run a plan's sed argv against a scratch copy (GNU sed, same script)."""
    real = argv[:-1] + [str(path)]
    subprocess.run(real, check=True)  # noqa: S603 -- test-only, fixed argv
    return path.read_text()


@needs_sed
def test_pf_conf_gets_the_anchor_lines_exactly_once_at_the_end(tmp_path):
    conf = tmp_path / "pf.conf"
    conf.write_text("set skip on lo\nblock return\npass\n")
    argv = bsd._pf_reference_anchor_argv()  # pylint: disable=protected-access
    first = _run_sed(argv, conf)
    second = _run_sed(argv, conf)
    assert first == second
    lines = second.splitlines()
    assert lines[:3] == ["set skip on lo", "block return", "pass"]
    assert lines[3:] == [
        'anchor "sysmanage"',
        'load anchor "sysmanage" from "/etc/pf.anchors/sysmanage"',
    ]


@needs_sed
def test_pf_remove_deletes_only_the_given_rules(tmp_path):
    anchor = tmp_path / "sysmanage"
    plan = build_apply_role_ports_plan({"platform": "FreeBSD"}, WEB, [])
    anchor.write_text(plan["files"][0]["content"])
    remove = build_remove_role_ports_plan(
        {"platform": "FreeBSD"}, [{"port": 80, "tcp": True}], []
    )
    text = _run_sed(remove["commands"][0]["argv"], anchor)
    assert bsd.pf_rule("inet", "tcp", 80) not in text
    assert bsd.pf_rule("inet", "tcp", 53) in text
    assert remove["commands"][-1]["argv"][:3] == ["pfctl", "-a", "sysmanage"]


def test_pf_remove_skips_preserved_ports():
    remove = build_remove_role_ports_plan(
        {"platform": "OpenBSD"}, [{"port": 22, "tcp": True}], []
    )
    assert remove["skipped_preserved_ports"] == [22]
    assert all("sed" not in c["argv"] for c in remove["commands"])


def test_npf_apply_declares_the_ruleset_flushes_and_adds():
    plan = build_apply_role_ports_plan({"platform": "NetBSD"}, WEB[:1], WEB[:1])
    assert plan["flavor"] == "npf"
    argvs = [c["argv"] for c in plan["commands"]]
    assert argvs[0][0] == "sed"
    assert ["npfctl", "validate", "/etc/npf.conf"] in argvs
    flush = argvs.index(["npfctl", "rule", "sysmanage", "flush"])
    adds = [a for a in argvs if a[:4] == ["npfctl", "rule", "sysmanage", "add"]]
    assert argvs.index(adds[0]) > flush
    assert adds[0][4:] == bsd.npf_rule("inet", "tcp", 80)
    assert "inet6" in adds[1]
    # The flush must fail the plan when npf.conf has no ruleset to flush.
    assert not plan["commands"][flush]["ignore_errors"]


@needs_sed
def test_npf_conf_gets_the_ruleset_once_inside_group_default(tmp_path):
    conf = tmp_path / "npf.conf"
    conf.write_text("group default {\n    pass final on lo0 all\n}\n")
    argv = bsd._npf_declare_ruleset_argv()  # pylint: disable=protected-access
    first = _run_sed(argv, conf)
    assert _run_sed(argv, conf) == first
    assert first.splitlines()[:2] == ["group default {", '    ruleset "sysmanage"']


def test_npf_remove_uses_rem_for_each_permit():
    plan = build_remove_role_ports_plan(
        {"platform": "NetBSD"}, [{"port": 443, "tcp": True, "udp": True}], []
    )
    argvs = [c["argv"] for c in plan["commands"]]
    assert len(argvs) == 2
    assert all(a[:4] == ["npfctl", "rule", "sysmanage", "rem"] for a in argvs)


@pytest.mark.parametrize("platform", ["macOS", "Darwin"])
def test_macos_role_ports_are_refused_with_a_reason(platform):
    host = {"platform": platform, "fqdn": "mac.example"}
    with pytest.raises(PlatformRefusal) as caught:
        build_apply_role_ports_plan(host, WEB, [])
    assert caught.value.status_code == 409
    assert caught.value.reason == REASON_PER_APPLICATION_FIREWALL
    assert "mac.example" in caught.value.detail
    assert role_ports_refusal(host).reason == REASON_PER_APPLICATION_FIREWALL


@pytest.mark.parametrize(
    "host",
    [
        {"platform": "Linux", "platform_release": "Ubuntu 24.04"},
        {"platform": "FreeBSD"},
        {"platform": "NetBSD"},
        {"platform": "Windows"},
    ],
)
def test_role_ports_apply_everywhere_else(host):
    assert role_ports_refusal(host) is None


def test_plan_is_empty():
    assert plan_is_empty({"flavor": "pf", "commands": [], "files": []})
    assert plan_is_empty(None)
    assert not plan_is_empty({"commands": [{"argv": ["true"]}]})
    assert not plan_is_empty({"packages": ["ufw"]})
