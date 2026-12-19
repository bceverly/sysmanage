# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Free-tier (open-source) script plan builder.

Generates declarative script-execution plans for ad-hoc, single-shot
script runs against ONE host.  The plans use the same shape that the
Pro+ automation_engine.build_script_command_plan emits, so the agent
receives one consistent message type via the generic
``apply_deployment_plan`` handler.

Plan shape:

    {
        "files":    [{"path": "/tmp/.../script.sh", "content": "...", "mode": 0o700}],
        "commands": [
            {"argv": [interpreter, script_path], "timeout": N, "ignore_errors": False, ...},
            {"argv": ["rm", "-f", script_path], "timeout": 10, "ignore_errors": True, ...},
        ],
    }

Pro+ licensees get the richer engine in
sysmanage-professional-plus/module-source/automation_engine which adds:
  * Saved-script library with version history
  * Multi-host execution
  * Scheduled execution
  * Approval workflows for privileged scripts
  * Per-execution stdout/stderr capture and rollup status
  * Typed parameter declarations + validated value substitution
"""

from typing import Any, Dict, Optional
from uuid import uuid4

from backend.services import os_family

SUPPORTED_SHELLS = ("bash", "zsh", "sh", "ksh", "powershell", "cmd")
# The deploy-plan "kind" the agent treats as a script (operations/script_approval.py).
SCRIPT_PLAN_KIND = "script"
# Where a POSIX ad-hoc script lands on the agent; build_adhoc_script_plan
# explains why /tmp is safe for a uuid4-named, atomically written file.
_POSIX_SCRIPT_PREFIX = "/tmp/sysmanage_script_"  # NOSONAR - uuid4 name  # nosec B108
# The same for a Windows script: C:/Windows/Temp lets users create files but
# not read or replace other users' files, and the name is a uuid4 too.
_WINDOWS_SCRIPT_PREFIX = "C:/Windows/Temp/sysmanage_script_"  # NOSONAR - uuid4 name

# Where each POSIX shell lives, by OS family (ROADMAP 28.16 G13): bash, zsh
# and ksh93 are packages on the BSDs, under /usr/local (FreeBSD, OpenBSD) or
# /usr/pkg (NetBSD); OpenBSD and NetBSD ship ksh in base.  Anything not
# listed is /bin/<shell>, which is right on Linux and macOS.
_SHELL_PATHS = {
    (os_family.FREEBSD, "bash"): "/usr/local/bin/bash",
    (os_family.FREEBSD, "zsh"): "/usr/local/bin/zsh",
    (os_family.FREEBSD, "ksh"): "/usr/local/bin/ksh",
    (os_family.OPENBSD, "bash"): "/usr/local/bin/bash",
    (os_family.OPENBSD, "zsh"): "/usr/local/bin/zsh",
    (os_family.NETBSD, "bash"): "/usr/pkg/bin/bash",
    (os_family.NETBSD, "zsh"): "/usr/pkg/bin/zsh",
}


def interpreter_for(shell: str, host_info: Optional[Dict[str, Any]] = None) -> str:
    """The interpreter path for ``shell`` on the host ``host_info`` describes."""
    family = os_family.resolve(host_info or {}).family
    return _SHELL_PATHS.get((family, shell), f"/bin/{shell}")


def _powershell(host_info: Optional[Dict[str, Any]]) -> tuple:
    """``(script_path, argv, cleanup)``: Windows PowerShell on Windows, the
    cross-platform ``pwsh`` from /tmp everywhere else."""
    family = os_family.resolve(host_info or {}).family
    if host_info and family not in (os_family.WINDOWS, os_family.UNKNOWN):
        path = f"{_POSIX_SCRIPT_PREFIX}{uuid4().hex}.ps1"
        return path, ["pwsh", "-NoProfile", "-File", path], ["rm", "-f", path]
    path = f"{_WINDOWS_SCRIPT_PREFIX}{uuid4().hex}.ps1"
    argv = ["powershell", "-ExecutionPolicy", "Bypass", "-File", path]
    return path, argv, ["powershell", "-Command", f"Remove-Item -Force '{path}'"]


def build_adhoc_script_plan(
    content: str,
    shell: str = "bash",
    timeout_seconds: int = 300,
    parameter_values: Optional[Dict[str, Any]] = None,
    host_info: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Build a one-shot script execution plan.

    Args:
        content: The script body.  Supports ``${name}`` placeholders that
                 are substituted from ``parameter_values`` before dispatch.
        shell: One of bash, zsh, sh, ksh, powershell, cmd.
        timeout_seconds: How long the agent waits for the script to finish.
        host_info: The target's ``platform`` / ``platform_release`` /
                   ``os_details``, when known: picks the interpreter's path
                   (bash on the BSDs) and pwsh off Windows.  Without it the
                   plan keeps the historical /bin/<shell> and Windows paths.
        parameter_values: Optional dict of ``{name: value}`` substitutions.
                          Unknown placeholders are left untouched.

    Returns:
        A deploy plan dict the agent's ``apply_deployment_plan`` handler
        understands directly.

    Raises:
        ValueError: if the shell is not supported.
    """
    if shell not in SUPPORTED_SHELLS:
        raise ValueError(
            f"Unsupported shell '{shell}'; must be one of {SUPPORTED_SHELLS}"
        )

    rendered = _render(content, parameter_values or {})

    if shell == "powershell":
        script_path, argv, cleanup = _powershell(host_info)
    elif shell == "cmd":
        script_path = f"{_WINDOWS_SCRIPT_PREFIX}{uuid4().hex}.bat"
        argv = ["cmd.exe", "/c", script_path]
        cleanup = ["cmd.exe", "/c", "del", script_path]
    else:
        # POSIX shells.  /tmp is fine here despite Sonar S5443: the path uses
        # uuid4().hex (128 bits of cryptographic randomness, unpredictable to
        # any local attacker) and the agent's deploy_files handler writes the
        # file atomically (sibling-temp + rename) with mode 0o700 set before
        # the rename -- a pre-existing symlink at this exact path is
        # essentially impossible AND would cause the rename to fail rather
        # than overwrite, so symlink attacks don't apply.
        script_path = f"{_POSIX_SCRIPT_PREFIX}{uuid4().hex}.sh"
        argv = [interpreter_for(shell, host_info), script_path]
        cleanup = ["rm", "-f", script_path]

    return {
        # A script: the agent of a host that requires approval for scripts
        # refuses a plan of this kind without an approval_id (an ad-hoc run
        # never has one).
        "kind": SCRIPT_PLAN_KIND,
        "files": [
            {
                "path": script_path,
                "content": rendered,
                "mode": 0o700,
            }
        ],
        "commands": [
            {
                "argv": argv,
                "timeout": int(timeout_seconds),
                "ignore_errors": False,
                "description": f"run ad-hoc sysmanage script via {shell}",
            },
            {
                "argv": cleanup,
                "timeout": 10,
                "ignore_errors": True,
                "description": "remove temporary script file",
            },
        ],
    }


def _render(template: str, values: Dict[str, Any]) -> str:
    """Substitute ``${name}`` placeholders left-to-right."""
    rendered = template
    for name, value in values.items():
        rendered = rendered.replace("${" + name + "}", str(value))
    return rendered
