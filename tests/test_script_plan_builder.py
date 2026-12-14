# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Tests for the open-source script plan builder.
"""

# pylint: disable=missing-class-docstring,missing-function-docstring

import pytest

from backend.services.script_plan_builder import (
    SUPPORTED_SHELLS,
    build_adhoc_script_plan,
)


class TestBuildAdhocScriptPlan:
    def test_bash_default_plan_shape(self):
        plan = build_adhoc_script_plan("echo hi")
        assert "files" in plan and "commands" in plan
        assert plan["files"][0]["mode"] == 0o700
        assert plan["files"][0]["path"].startswith("/tmp/sysmanage_script_")
        assert plan["files"][0]["path"].endswith(".sh")
        assert plan["files"][0]["content"] == "echo hi"
        # First command runs the interpreter, second cleans up.
        assert plan["commands"][0]["argv"][0] == "/bin/bash"
        assert plan["commands"][1]["argv"][0] == "rm"

    def test_powershell_plan(self):
        plan = build_adhoc_script_plan("Write-Host hi", shell="powershell")
        assert plan["files"][0]["path"].endswith(".ps1")
        assert plan["files"][0]["path"].startswith("C:/Windows/Temp/")
        assert plan["commands"][0]["argv"][0] == "powershell"
        assert "Bypass" in plan["commands"][0]["argv"]

    def test_cmd_plan(self):
        plan = build_adhoc_script_plan("echo hi", shell="cmd")
        assert plan["files"][0]["path"].endswith(".bat")
        assert plan["commands"][0]["argv"][0] == "cmd.exe"

    def test_param_substitution(self):
        plan = build_adhoc_script_plan(
            "echo ${who}",
            parameter_values={"who": "alice"},
        )
        assert plan["files"][0]["content"] == "echo alice"

    def test_unknown_placeholder_left_alone(self):
        plan = build_adhoc_script_plan("echo ${unset}")
        assert plan["files"][0]["content"] == "echo ${unset}"

    def test_timeout_passed_through(self):
        plan = build_adhoc_script_plan("echo hi", timeout_seconds=42)
        assert plan["commands"][0]["timeout"] == 42

    def test_unsupported_shell_rejected(self):
        with pytest.raises(ValueError):
            build_adhoc_script_plan("echo hi", shell="fish")

    def test_all_documented_shells_accepted(self):
        for shell in SUPPORTED_SHELLS:
            # Should not raise -- each supported shell produces a valid plan
            plan = build_adhoc_script_plan("noop", shell=shell)
            assert "commands" in plan and "files" in plan

    def test_the_plan_is_marked_as_a_script(self):
        """The agent of a host that requires approval refuses a plan of this
        kind without an approval id; an ad-hoc plan never has one."""
        plan = build_adhoc_script_plan("echo hi")
        assert plan["kind"] == "script"
        assert "approval_id" not in plan


# --- 28.16 G13: the interpreter lives where the host keeps it -----------------


def _host(platform, release=""):
    return {"platform": platform, "platform_release": release}


def test_bsd_bash_and_zsh_come_from_their_package_prefix():
    from backend.services.script_plan_builder import (  # noqa: PLC0415
        build_adhoc_script_plan,
    )

    cases = {
        ("FreeBSD", "bash"): "/usr/local/bin/bash",
        ("OpenBSD", "zsh"): "/usr/local/bin/zsh",
        ("NetBSD", "bash"): "/usr/pkg/bin/bash",
        ("OpenBSD", "ksh"): "/bin/ksh",
        ("Linux", "bash"): "/bin/bash",
        ("macOS", "zsh"): "/bin/zsh",
    }
    for (platform, shell), path in cases.items():
        plan = build_adhoc_script_plan("echo", shell=shell, host_info=_host(platform))
        assert plan["commands"][0]["argv"][0] == path, (platform, shell)


def test_powershell_off_windows_is_pwsh_from_tmp():
    from backend.services.script_plan_builder import (  # noqa: PLC0415
        build_adhoc_script_plan,
    )

    plan = build_adhoc_script_plan(
        "Get-Date", shell="powershell", host_info=_host("Linux", "Ubuntu 24.04")
    )
    argv = plan["commands"][0]["argv"]
    assert argv[0] == "pwsh" and argv[-1].startswith("/tmp/")
    assert plan["commands"][1]["argv"][:2] == ["rm", "-f"]
    windows = build_adhoc_script_plan(
        "Get-Date", shell="powershell", host_info=_host("Windows", "11")
    )
    assert windows["commands"][0]["argv"][0] == "powershell"


def test_without_host_info_the_plan_is_unchanged():
    from backend.services.script_plan_builder import (  # noqa: PLC0415
        build_adhoc_script_plan,
    )

    assert build_adhoc_script_plan("x", shell="zsh")["commands"][0]["argv"][0] == (
        "/bin/zsh"
    )
    plan = build_adhoc_script_plan("x", shell="powershell")
    assert plan["files"][0]["path"].startswith("C:/Windows/Temp/")
