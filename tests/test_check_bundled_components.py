# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""scripts/check_bundled_components.py (ROADMAP 28.35): one test per failure
mode, on a small fake checkout, plus the real inventory."""

import importlib.util
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
_SPEC = importlib.util.spec_from_file_location(
    "check_bundled_components", REPO / "scripts" / "check_bundled_components.py"
)
cbc = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(cbc)

AGENT = REPO.parent / "sysmanage-agent"
DOCS = REPO.parent / "sysmanage-docs"

TARGETS = {
    "operating_systems": {
        "ubuntu": {"name": "Ubuntu", "rule": "lts"},
        "freebsd": {"name": "FreeBSD", "rule": "newest_point_per_major"},
    },
    "channels": [
        {
            "id": "agent-lp",
            "product": "agent",
            "kind": "launchpad",
            "os": "ubuntu",
            "names": {"ubuntu": "{codename}"},
            "processors": ["amd64", "arm64"],
            "targets": ["jammy", "noble"],
        },
        {
            "id": "server-fbsd",
            "product": "server",
            "kind": "workflow",
            "os": "freebsd",
            "archs": ["amd64", "riscv64"],
            "targets": ["14.5", "15.1"],
        },
    ],
}

FAKE_PINNED_PYTHON = """
import re
MIN_PYTHON = (3, 11)
def library_capable(text):
    m = re.match(r"^(OpenSSL|LibreSSL) (\\d+)\\.(\\d+)", text)
    if not m:
        return False
    floor = (3, 5) if m.group(1) == "OpenSSL" else (4, 3)
    return (int(m.group(2)), int(m.group(3))) >= floor
def probe(python):
    return None
def decide(python):
    found = probe(python)
    if found is None:
        return "bundle", "no python"
    version, library = found
    if version < MIN_PYTHON or not library_capable(library):
        return "bundle", "too old"
    return "system", "fine"
"""


def _component(**over):
    entry = {
        "id": "agent-python",
        "name": "Python",
        "product": "agent",
        "kind": "runtime",
        "platforms": [{"os": "ubuntu", "releases": ["22.04"], "processors": "all"}],
        "reason": "Its OpenSSL is 3.0.",
        "pins": [
            {
                "repo": "agent",
                "file": "installer/python/pinned_python.py",
                "var": "PBS_PYTHON",
            }
        ],
        "watch": "none",
        "needed_by": ["ubuntu 22.04 jammy"],
    }
    entry.update(over)
    return entry


def _server_component(**over):
    entry = {
        "id": "server-sudo",
        "name": "sudo",
        "product": "server",
        "kind": "tool",
        "platforms": [
            {"os": "freebsd", "releases": ["15.1"], "processors": ["riscv64"]}
        ],
        "reason": "No repository on riscv64.",
        "pins": [
            {
                "repo": "server",
                "file": "installer/cross/pins",
                "var": "SUDO_VERSION",
                "same": "sudo",
            }
        ],
        "watch": "none",
        "needed_by": ["freebsd 15 on riscv64"],
    }
    entry.update(over)
    return entry


@pytest.fixture(name="tree")
def fixture_tree(tmp_path):
    """server/, agent/ and docs/ checkouts with one component each."""
    server, agent, docs = tmp_path / "server", tmp_path / "agent", tmp_path / "docs"
    (server / "installer" / "cross").mkdir(parents=True)
    (server / "installer" / "cross" / "pins").write_text(
        "SUDO_VERSION=1.9.17p2\nSUDO_SHA256=abcdef0123\n"
    )
    (server / "build-targets.yaml").write_text(yaml.safe_dump(TARGETS))
    (agent / "installer" / "python").mkdir(parents=True)
    (agent / "installer" / "python" / "pinned_python.py").write_text(
        'PBS_PYTHON = "3.12.16"\n' + FAKE_PINNED_PYTHON
    )
    (docs / "data").mkdir(parents=True)
    inventory = {
        "schema": 1,
        "shared_files": [],
        "components": [_component(), _server_component()],
        "build_tools": [],
    }
    write(server, docs, inventory)
    return server, agent, docs


def write(server, docs, inventory):
    text = yaml.safe_dump(inventory, sort_keys=False)
    (server / "bundled-components.yaml").write_text(text)
    (docs / "data" / "bundled-components.yaml").write_text(text)


def errors(tree):
    server, agent, docs = tree
    report = cbc.run(server, agent, docs)
    return [what for what, _whose, _steps in report.errors], report


def inventory_of(tree):
    return yaml.safe_load((tree[0] / "bundled-components.yaml").read_text())


def test_clean_tree_passes(tree):
    found, report = errors(tree)
    assert not found, report.render()


def test_schema_missing_reason_fails(tree):
    inv = inventory_of(tree)
    del inv["components"][0]["reason"]
    write(tree[0], tree[2], inv)
    found, _ = errors(tree)
    assert any("'reason' is missing" in e for e in found)


def test_schema_unknown_os_and_product_fail(tree):
    inv = inventory_of(tree)
    inv["components"][0]["platforms"][0]["os"] = "plan9"
    inv["components"][1]["product"] = "both"
    write(tree[0], tree[2], inv)
    found, _ = errors(tree)
    assert any("plan9" in e for e in found)
    assert any("product must be server or agent" in e for e in found)


def test_missing_pin_fails(tree):
    (tree[0] / "installer" / "cross" / "pins").write_text("OTHER=1\n")
    found, _ = errors(tree)
    assert any("SUDO_VERSION is not there" in e for e in found)


def test_pins_that_must_agree_differ_fails(tree):
    inv = inventory_of(tree)
    (tree[0] / "installer" / "cross" / "build-sudo.sh").write_text(
        "SUDO_VERSION=1.9.16\n"
    )
    inv["components"][1]["pins"].append(
        {
            "repo": "server",
            "file": "installer/cross/build-sudo.sh",
            "var": "SUDO_VERSION",
            "same": "sudo",
        }
    )
    write(tree[0], tree[2], inv)
    found, _ = errors(tree)
    assert any("same: sudo" in e and "1.9.16" in e for e in found)


def test_retired_bundle_fails(tree):
    inv = inventory_of(tree)
    inv["components"][1]["needed_by"] = ["freebsd 13", "freebsd 15 on powerpc64le"]
    write(tree[0], tree[2], inv)
    found, report = errors(tree)
    assert any("must go" in e for e in found)
    steps = [s for what, _w, s in report.errors if "must go" in what][0]
    assert any("Delete the entry 'server-sudo'" in s for s in steps)


def test_one_retired_release_is_only_a_notice(tree):
    inv = inventory_of(tree)
    inv["components"][1]["needed_by"] = ["freebsd 13", "freebsd 15 on riscv64"]
    write(tree[0], tree[2], inv)
    found, report = errors(tree)
    assert not found
    assert any("freebsd 13" in n for n in report.notices)


def test_codename_and_major_match():
    need = cbc.parse_need("ubuntu 22.04 jammy")
    assert need[:3] == ("ubuntu", "22.04", "jammy")
    assert cbc._release_matches("22.04", "jammy", "codename:jammy")
    assert cbc._release_matches("14", None, "14.5")
    assert not cbc._release_matches("14", None, "15.1")


def test_decide_system_fails(tree):
    inv = inventory_of(tree)
    inv["components"][0]["system_python"] = {
        "ubuntu 22.04 jammy": {"python": "3.14", "tls": "OpenSSL 3.5", "source": "test"}
    }
    write(tree[0], tree[2], inv)
    found, _ = errors(tree)
    assert any("decides 'system'" in e for e in found)


def test_decide_bundle_passes(tree):
    inv = inventory_of(tree)
    inv["components"][0]["system_python"] = {
        "ubuntu 22.04 jammy": {"python": "3.10", "tls": "OpenSSL 3.0", "source": "test"}
    }
    write(tree[0], tree[2], inv)
    found, report = errors(tree)
    assert not found, report.render()


def test_unlisted_manifest_pin_fails(tree):
    (tree[0] / "installer" / "nginx-pq").mkdir()
    (tree[0] / "installer" / "nginx-pq" / "pins").write_text("NGINX_VERSION=1.30.8\n")
    found, report = errors(tree)
    assert any(
        "installer/nginx-pq/pins pins NGINX_VERSION" in e for e in found
    ), report.render()


def test_unlisted_powershell_and_pbs_pins_fail(tree):
    win = tree[1] / "installer" / "windows"
    win.mkdir(parents=True)
    (win / "build-msi.ps1").write_text('$FooVersion = "1.2.3"\n')
    (tree[1] / "installer" / "python" / "helper.sh").write_text('PBS_TAG="20261201"\n')
    found, _ = errors(tree)
    assert any("$FooVersion" in e for e in found)
    assert any("helper.sh pins PBS_TAG" in e for e in found)


def test_build_tool_covers_its_pin(tree):
    (tree[0] / "installer" / "cross" / "pins").write_text(
        "SUDO_VERSION=1.9.17p2\nRUST_TOOLCHAIN=nightly-2026-12-01\n"
    )
    found, _ = errors(tree)
    assert any("RUST_TOOLCHAIN" in e for e in found)
    inv = inventory_of(tree)
    inv["build_tools"] = [{
        "id": "rust", "name": "Rust", "product": "both", "used_for": "cross builds",
        "watch": "none",
        "pins": [{"repo": "server", "file": "installer/cross/pins", "var": "RUST_TOOLCHAIN"}],
    }]  # fmt: skip
    write(tree[0], tree[2], inv)
    found, report = errors(tree)
    assert not found, report.render()


def test_docs_copy_mismatch_fails(tree):
    (tree[2] / "data" / "bundled-components.yaml").write_text("stale\n")
    found, _ = errors(tree)
    assert any("is not a copy" in e for e in found)


def test_without_agent_repo_agent_pins_are_skipped(tree):
    report = cbc.run(tree[0], None, tree[2])
    assert not report.errors, report.render()
    assert any("--agent-repo" in n for n in report.notices)


def test_main_exit_codes(tree, capsys):
    assert (
        cbc.main(
            [
                "--root",
                str(tree[0]),
                "--agent-repo",
                str(tree[1]),
                "--docs-repo",
                str(tree[2]),
            ]
        )
        == 0
    )
    (tree[2] / "data" / "bundled-components.yaml").write_text("stale\n")
    assert cbc.main(["--root", str(tree[0]), "--docs-repo", str(tree[2])]) == 1
    assert "Fix:" in capsys.readouterr().out


def test_real_inventory_passes_for_this_repository():
    report = cbc.run(REPO)
    assert not report.errors, report.render()


@pytest.mark.skipif(
    not AGENT.is_dir(), reason="sysmanage-agent checkout not beside this one"
)
def test_real_inventory_passes_with_the_agent():
    report = cbc.run(REPO, AGENT)
    assert not report.errors, report.render()


@pytest.mark.skipif(not (AGENT / "installer" / "python" / "pinned_python.py").is_file(),
                    reason="sysmanage-agent checkout not beside this one")  # fmt: skip
def test_real_pinned_python_decides_on_facts():
    module = cbc.load_pinned_python(AGENT)
    assert (
        cbc.decide_on_facts(module, "r", {"python": "3.14", "tls": "OpenSSL 3.5"})[0]
        == "system"
    )
    assert (
        cbc.decide_on_facts(module, "r", {"python": "3.12", "tls": "OpenSSL 3.0"})[0]
        == "bundle"
    )
    assert (
        cbc.decide_on_facts(module, "r", {"python": "3.9", "tls": "LibreSSL 2.8"})[0]
        == "bundle"
    )


@pytest.mark.skipif(not (DOCS / "data" / "bundled-components.yaml").is_file(),
                    reason="sysmanage-docs checkout not beside this one")  # fmt: skip
def test_docs_copy_is_current():
    report = cbc.Report()
    cbc.check_docs_copy(REPO, DOCS, report)
    assert not report.errors, report.render()
