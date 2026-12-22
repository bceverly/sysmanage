# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
This module contains the API implementation for OpenBAO (Vault) management in the system.
"""

import contextlib
import logging
import os
import platform
import re
import subprocess  # nosec B404  # required for OpenBAO process management
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException

from backend.api.error_constants import SCHTASKS_PATH, error_openbao_not_running
from backend.api.role_required import role_required
from backend.auth.auth_bearer import JWTBearer, require_authenticated_user
from backend.config import config
from backend.i18n import _
from backend.security.roles import SecurityRoles

router = APIRouter()
logger = logging.getLogger(__name__)


def _project_dir() -> str:
    """Return the project root (three levels above this file)."""
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _not_running_status(status: str, message: str) -> Dict[str, Any]:
    """Build the status payload for an OpenBAO server that is not running."""
    return {
        "running": False,
        "status": status,
        "message": message,
        "pid": None,
        "server_url": None,
        "health": None,
        "sealed": None,
    }


def _read_pid_file(pid_file: str) -> Optional[int]:
    """Read the PID from ``pid_file``; None if it is unreadable or invalid."""
    try:
        with open(pid_file, "r", encoding="utf-8") as f:
            return int(f.read().strip())
    except (ValueError, IOError):
        return None


def _is_process_running(pid: int) -> bool:
    """Return True if a process with ``pid`` exists."""
    try:
        if platform.system() == "Windows":
            # Windows-specific process check using tasklist with full path
            result = subprocess.run(  # nosec B603
                [
                    "C:\\Windows\\System32\\tasklist.exe",
                    "/FI",
                    f"PID eq {pid}",
                    "/FO",
                    "CSV",
                    "/NH",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            # If process exists, tasklist will include it in output (check for quoted PID)
            return f'"{pid}"' in result.stdout or str(pid) in result.stdout
        # Unix-specific process check
        os.kill(pid, 0)  # NOSONAR - signal 0 checks process existence
        return True
    except (OSError, subprocess.SubprocessError):
        return False


_TABLE_SPLIT = re.compile(r"\s{2,}")


def _status_pair(line: str):
    """One ``bao status`` line as (key, value), or None.  ``bao status``
    prints a two-column table (``Sealed          false``); a value may hold
    a colon (``Build Date      2026-05-20T16:08:53Z``), so the columns are
    split first and ``Key: value`` is only the fallback."""
    columns = _TABLE_SPLIT.split(line.strip(), maxsplit=1)
    if len(columns) == 2:
        key, value = columns
    elif ":" in line:
        key, value = line.split(":", 1)
    else:
        return None
    key, value = key.strip(), value.strip()
    if not key or key == "Key" or set(key) == {"-"}:
        return None  # the table's header and its rule
    return key, value


def _parse_bao_status_output(stdout: str):
    """Parse ``bao status`` output into (health_info, seal_status)."""
    health_info = {}
    seal_status = None
    for line in stdout.strip().split("\n"):
        pair = _status_pair(line)
        if pair is None:
            continue
        key_clean, value_clean = pair
        health_info[key_clean] = value_clean
        if key_clean.lower() == "sealed":
            seal_status = value_clean.lower() in ["true", "yes", "1"]
    return health_info, seal_status


def _query_bao_health(vault_config, server_url):
    """Run ``bao status`` and return (health_info, seal_status)."""
    health_info = None
    seal_status = None
    try:
        # Find OpenBAO binary
        bao_cmd = find_bao_binary()
        if not bao_cmd:
            return health_info, seal_status
        env = os.environ.copy()
        env["BAO_ADDR"] = server_url
        env["BAO_TOKEN"] = vault_config.get("token", "")
        # bao_cmd comes from find_bao_binary() which resolves an
        # absolute path validated against an allowlist of system
        # locations + the OPENBAO_BIN env var.  OPENBAO_BIN is
        # operator-controlled (set in sysmanage.yaml or root-owned
        # /etc/environment) -- NOT request/user-controlled.  The
        # subprocess argv is a fixed list of literal strings + the
        # validated binary path; no user input reaches argv.
        #
        # Semgrep anchors ``dangerous-subprocess-use-tainted-env-args``
        # on the FIRST POSITIONAL ARGUMENT line (the ``[`` opener
        # below), NOT on the ``subprocess.run(`` call line.  Its
        # nosemgrep matcher honors comments on the SAME line OR
        # the line IMMEDIATELY before the anchor -- so the
        # suppression has to live on the ``subprocess.run(`` line
        # right above the ``[``.  Earlier placements on the
        # comment block two lines up were silently ignored.
        result = subprocess.run(  # nosec B603
            [  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-tainted-env-args.dangerous-subprocess-use-tainted-env-args
                bao_cmd,
                "status",
            ],
            capture_output=True,
            text=True,
            timeout=5,
            env=env,
            check=False,
        )

        # Exit 2 is "sealed": the table is still printed and says so.
        if result.returncode in (0, 2) and result.stdout.strip():
            return _parse_bao_status_output(result.stdout)
        health_info = {
            "error": (result.stderr.strip() if result.stderr else _("Unknown error"))
        }
        # If we can't get status due to sealed vault, try to determine seal status
        if "sealed" in result.stderr.lower():
            seal_status = True
    except (subprocess.SubprocessError, FileNotFoundError):
        health_info = {"error": _("Unable to connect to OpenBAO server")}
    return health_info, seal_status


def _recent_log_lines(log_file: str) -> list:
    """Return the last few non-blank lines of the OpenBAO log."""
    recent_logs = []
    if os.path.exists(log_file):
        try:
            with open(log_file, "r", encoding="utf-8") as f:
                lines = f.readlines()
                recent_logs = [line.strip() for line in lines[-5:] if line.strip()]
        except IOError:
            recent_logs = [_("Unable to read log file")]
    return recent_logs


def _dev_server_status(project_dir: str, log_file: str) -> Dict[str, Any]:
    """The status of the development server ``scripts/start-openbao`` runs,
    found by the PID file it writes in the project directory."""
    pid_file = os.path.join(project_dir, ".openbao.pid")

    # Check if PID file exists
    if not os.path.exists(pid_file):
        return _not_running_status("stopped", error_openbao_not_running())

    # Read PID
    pid = _read_pid_file(pid_file)
    if pid is None:
        return _not_running_status("error", _("Invalid PID file"))

    if not _is_process_running(pid):
        # Process not found, clean up stale PID file
        with contextlib.suppress(OSError):
            os.remove(pid_file)
        return _not_running_status("stopped", _("OpenBAO process not found"))

    return _running_status(pid, log_file, sealed=None)


def _running_status(pid: Optional[int], log_file: str, sealed) -> Dict[str, Any]:
    """The status of a running OpenBAO: ``bao status`` when the binary is
    here, else what the health probe saw (``sealed``)."""
    vault_config = config.get_vault_config()
    server_url = vault_config.get("url", "OPENBAO_DEFAULT_URL")

    # Try to get health status and seal status from OpenBAO API
    health_info, seal_status = _query_bao_health(vault_config, server_url)
    if seal_status is None:
        seal_status = sealed

    return {
        "running": True,
        "status": "running",
        "message": _("OpenBAO is running"),
        "pid": pid,
        "server_url": server_url,
        "health": health_info,
        "recent_logs": _recent_log_lines(log_file),
        "sealed": seal_status,
    }


def get_openbao_status() -> Dict[str, Any]:
    """
    Get the current status of the OpenBAO server.
    Returns a dictionary with status information.

    A packaged install runs OpenBAO as a system service (systemd, rc.d,
    launchd, a Windows service), with no PID file in the project directory;
    only the development server writes one.  So when there is no running
    development server, the configured address is asked, exactly as the
    app-wide banner does (``/openbao/health``, ``services/openbao_health``):
    an OpenBAO that answers is running, whoever started it.  This said "not
    running" for a healthy packaged OpenBAO (lab, 2026-12-22).
    """
    # pylint: disable=import-outside-toplevel
    from backend.services import openbao_health  # noqa: PLC0415

    project_dir = _project_dir()
    log_file = os.path.join(project_dir, "logs", "openbao.log")

    dev = _dev_server_status(project_dir, log_file)
    if dev["running"]:
        return dev
    probe = openbao_health.status()
    if probe.get("configured") and probe.get("reachable"):
        return _running_status(None, log_file, sealed=probe.get("sealed"))
    return dev


def _is_executable(path: str) -> bool:
    """Check if a file exists and is executable."""
    return os.path.isfile(path) and os.access(path, os.X_OK)


def find_bao_binary() -> Optional[str]:
    """Find the OpenBAO binary in the system.

    If the OPENBAO_BIN environment variable is set and points to an
    executable file, it is used unconditionally.  Otherwise the usual
    search locations are checked.
    """
    import shutil

    # OPENBAO_BIN environment variable takes priority
    openbao_bin = os.environ.get("OPENBAO_BIN")
    if openbao_bin:
        if _is_executable(openbao_bin):
            return openbao_bin
        logger.warning(
            "OPENBAO_BIN is set to '%s' but it is not an executable file",
            openbao_bin,
        )

    # Check if 'bao' is in PATH
    if shutil.which("bao"):
        return "bao"

    # Check common filesystem locations
    for location in [
        os.path.expanduser("~/.local/bin/bao"),
        "/usr/local/bin/bao",
        "/usr/bin/bao",
    ]:
        if _is_executable(location):
            return location

    return None


class _ScriptResult:  # pylint: disable=too-few-public-methods
    """Minimal stand-in for a CompletedProcess from a script run."""

    def __init__(self, returncode: int, stdout: str, stderr: str):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _find_control_script(project_dir: str, stem: str, not_found_detail: str) -> str:
    """Return the start/stop script path for this OS, or raise 500 if missing."""
    # Choose script based on operating system
    if platform.system() == "Windows":
        # Use PowerShell script with proper background execution
        script = os.path.join(project_dir, "scripts", f"{stem}.ps1")
        script_fallback = os.path.join(project_dir, "scripts", f"{stem}.cmd")
    else:
        script = os.path.join(project_dir, "scripts", f"{stem}.sh")
        script_fallback = None

    if os.path.exists(script):
        return script
    if script_fallback and os.path.exists(script_fallback):
        return script_fallback
    raise HTTPException(
        status_code=500,
        detail=not_found_detail,
    )


def _start_via_scheduled_task(start_script: str):
    """Start OpenBAO from a PowerShell script through a one-time scheduled task."""
    # Use scheduled task approach to completely isolate from Python process
    try:
        import time
        import uuid

        # Generate unique task name
        task_name = f"SysManage_OpenBao_Start_{uuid.uuid4().hex[:8]}"

        # Create one-time scheduled task to run the script
        schtasks_cmd = [
            SCHTASKS_PATH,
            "/create",
            "/tn",
            task_name,
            "/tr",
            f'C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe -WindowStyle Hidden -ExecutionPolicy Bypass -File "{start_script}"',
            "/sc",
            "once",
            "/st",
            "00:00",
            "/sd",
            "01/01/2025",
            "/f",  # Force overwrite if exists
        ]

        # Create the task
        create_result = subprocess.run(  # nosec B603
            schtasks_cmd, capture_output=True, text=True, check=False
        )

        if create_result.returncode != 0:
            raise RuntimeError(
                f"Failed to create scheduled task: {create_result.stderr}"
            )

        # Run the task immediately
        subprocess.run(  # nosec B603
            [
                SCHTASKS_PATH,
                "/run",
                "/tn",
                task_name,
            ],
            capture_output=True,
            text=True,
            check=False,
        )

        # Wait a moment for it to start
        time.sleep(3)

        # Clean up the task
        subprocess.run(  # nosec B603
            [
                SCHTASKS_PATH,
                "/delete",
                "/tn",
                task_name,
                "/f",
            ],
            capture_output=True,
            text=True,
            check=False,
        )

        # Create success result
        return _ScriptResult(0, "OpenBao started via scheduled task", "")

    except (
        RuntimeError,
        OSError,
    ) as _e:  # NOSONAR
        logger.exception("Failed to run PowerShell script for OpenBAO start")
        return _ScriptResult(1, "", _("Internal error occurred while starting OpenBAO"))


def _run_start_script(start_script: str, project_dir: str):
    """Run the OpenBAO start script for this OS and return its result."""
    # start_script path is validated above, located in trusted project directory
    if platform.system() != "Windows":
        # Unix shell script
        return subprocess.run(  # nosec B603
            [start_script],
            capture_output=True,
            text=True,
            timeout=30,
            cwd=project_dir,
            check=False,
        )
    if start_script.endswith(".ps1"):
        return _start_via_scheduled_task(start_script)
    # CMD script fallback - avoid shell=True for security
    return subprocess.run(  # nosec B603
        ["C:\\Windows\\System32\\cmd.exe", "/c", start_script],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=project_dir,
        check=False,
    )


def start_openbao() -> Dict[str, Any]:  # NOSONAR
    """
    Start the OpenBAO development server.
    """
    # Check if already running
    status = get_openbao_status()
    if status["running"]:
        return {
            "success": True,
            "message": _("OpenBAO is already running"),
            "status": status,
        }

    # Find project directory and script
    project_dir = _project_dir()
    start_script = _find_control_script(
        project_dir, "start-openbao", _("OpenBAO start script not found")
    )

    try:
        # Run the start script
        result = _run_start_script(start_script, project_dir)

        if result.returncode == 0:
            # Wait a moment for startup and get status
            import time

            time.sleep(2)
            new_status = get_openbao_status()

            return {
                "success": True,
                "message": _("OpenBAO started successfully"),
                "status": new_status,
                "output": result.stdout,
            }
        return {
            "success": False,
            "message": _("Failed to start OpenBAO"),
            "error": result.stderr or result.stdout,
            "status": get_openbao_status(),
        }
    except subprocess.TimeoutExpired:
        return {
            "success": False,
            "message": _("OpenBAO start timed out"),
            "status": get_openbao_status(),
        }
    except Exception:  # NOSONAR
        logger.exception("Exception occurred while starting OpenBAO", exc_info=True)
        return {
            "success": False,
            "message": _("An error occurred while starting OpenBAO"),
            "status": get_openbao_status(),
        }


def _run_stop_script(stop_script: str, project_dir: str):
    """Run the OpenBAO stop script for this OS and return its result."""
    # stop_script path is validated above, located in trusted project directory
    if platform.system() != "Windows":
        # Unix shell script
        argv = [stop_script]
    elif stop_script.endswith(".ps1"):
        # PowerShell script with full path
        argv = [
            "C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe",
            "-WindowStyle",
            "Hidden",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            stop_script,
        ]
    else:
        # CMD script fallback - avoid shell=True for security
        argv = ["C:\\Windows\\System32\\cmd.exe", "/c", stop_script]
    return subprocess.run(  # nosec B603
        argv,
        capture_output=True,
        text=True,
        timeout=15,
        cwd=project_dir,
        check=False,
    )


def stop_openbao() -> Dict[str, Any]:  # NOSONAR
    """
    Stop the OpenBAO development server.
    """
    # Check if running
    status = get_openbao_status()
    if not status["running"]:
        return {
            "success": True,
            "message": error_openbao_not_running(),
            "status": status,
        }

    # Find project directory and script
    project_dir = _project_dir()
    stop_script = _find_control_script(
        project_dir, "stop-openbao", _("OpenBAO stop script not found")
    )

    try:
        # Run the stop script
        result = _run_stop_script(stop_script, project_dir)

        if result.returncode == 0:
            # Wait a moment for shutdown and get status
            import time

            time.sleep(1)
            new_status = get_openbao_status()

            return {
                "success": True,
                "message": _("OpenBAO stopped successfully"),
                "status": new_status,
                "output": result.stdout,
            }
        else:
            return {
                "success": False,
                "message": _("Failed to stop OpenBAO"),
                "error": result.stderr or result.stdout,
                "status": get_openbao_status(),
            }
    except subprocess.TimeoutExpired:
        return {
            "success": False,
            "message": _("OpenBAO stop timed out"),
            "status": get_openbao_status(),
        }
    except Exception as e:
        logger.exception(
            "Exception occurred while stopping OpenBAO:\n%s", e, exc_info=True
        )
        return {
            "success": False,
            "message": _("An error occurred while stopping OpenBAO"),
            "status": get_openbao_status(),
        }


def seal_openbao() -> Dict[str, Any]:
    """
    Seal the OpenBAO vault.
    """
    # Check if running
    status = get_openbao_status()
    if not status["running"]:
        return {
            "success": False,
            "message": error_openbao_not_running(),
            "status": status,
        }

    # Check if already sealed
    if status.get("sealed") is True:
        return {
            "success": True,
            "message": _("OpenBAO is already sealed"),
            "status": status,
        }

    try:
        # Find OpenBAO binary
        bao_cmd = find_bao_binary()
        if not bao_cmd:
            return {
                "success": False,
                "message": _("OpenBAO binary not found"),
                "status": status,
            }

        vault_config = config.get_vault_config()
        env = os.environ.copy()
        env["BAO_ADDR"] = vault_config.get("url", "OPENBAO_DEFAULT_URL")
        env["BAO_TOKEN"] = vault_config.get("token", "")

        # bao_cmd is the operator-controlled OpenBAO binary path
        # validated by find_bao_binary (see openbao.py:128 comment).
        # No user input reaches argv.  See openbao.py:128 for why
        # the nosemgrep marker has to live on the ``subprocess.run(``
        # line -- the rule anchors on the argv list opener below.
        result = subprocess.run(  # nosec B603
            [  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-tainted-env-args.dangerous-subprocess-use-tainted-env-args
                bao_cmd,
                "operator",
                "seal",
            ],
            capture_output=True,
            text=True,
            timeout=10,
            env=env,
            check=False,
        )

        if result.returncode == 0:
            # Wait a moment and get updated status
            import time

            time.sleep(1)
            new_status = get_openbao_status()

            return {
                "success": True,
                "message": _("OpenBAO sealed successfully"),
                "status": new_status,
                "output": result.stdout,
            }
        else:
            return {
                "success": False,
                "message": _("Failed to seal OpenBAO"),
                # "error": result.stderr or result.stdout,  # Commented out to avoid exposing details
                "status": get_openbao_status(),
            }

    except subprocess.TimeoutExpired:
        return {
            "success": False,
            "message": _("OpenBAO seal operation timed out"),
            "status": get_openbao_status(),
        }
    except Exception:  # NOSONAR
        logger.exception(
            "Exception occurred while sealing OpenBAO"
        )  # Log full traceback for server-side debugging
        return {
            "success": False,
            "message": _("Error sealing OpenBAO"),
            "status": get_openbao_status(),
        }


def unseal_openbao() -> Dict[str, Any]:
    """
    Unseal the OpenBAO vault using the configured dev token.
    Note: This is for development mode only.
    """
    # Check if running
    status = get_openbao_status()
    if not status["running"]:
        return {
            "success": False,
            "message": error_openbao_not_running(),
            "status": status,
        }

    # Check if already unsealed
    if status.get("sealed") is False:
        return {
            "success": True,
            "message": _("OpenBAO is already unsealed"),
            "status": status,
        }

    vault_config = config.get_vault_config()

    # Check if we're in dev mode
    if not vault_config.get("dev_mode", False):
        return {
            "success": False,
            "message": _("Automatic unseal is only supported in development mode"),
            "status": status,
        }

    try:
        # Find OpenBAO binary
        bao_cmd = find_bao_binary()
        if not bao_cmd:
            return {
                "success": False,
                "message": _("OpenBAO binary not found"),
                "status": status,
            }

        env = os.environ.copy()
        env["BAO_ADDR"] = vault_config.get("url", "OPENBAO_DEFAULT_URL")
        env["BAO_TOKEN"] = vault_config.get("token", "")

        # In dev mode, try to use the dev token to unseal.  bao_cmd
        # is the operator-validated OpenBAO binary (see openbao.py:128
        # comment); BAO_ADDR is operator-supplied via sysmanage.yaml.
        # Neither is request/user-controlled.  See openbao.py:128 for
        # why nosemgrep lives on the ``subprocess.run(`` line.
        result = subprocess.run(  # nosec B603
            [  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-tainted-env-args.dangerous-subprocess-use-tainted-env-args
                bao_cmd,
                "operator",
                "unseal",
                "-address",
                env["BAO_ADDR"],
            ],
            capture_output=True,
            text=True,
            timeout=10,
            env=env,
            check=False,
            input="dev-only-token-change-me\n",  # Dev mode unseal key
        )

        if result.returncode == 0:
            # Wait a moment and get updated status
            import time

            time.sleep(1)
            new_status = get_openbao_status()

            return {
                "success": True,
                "message": _("OpenBAO unsealed successfully"),
                "status": new_status,
                "output": result.stdout,
            }
        else:
            return {
                "success": False,
                "message": _("Failed to unseal OpenBAO"),
                "error": result.stderr or result.stdout,
                "status": get_openbao_status(),
            }

    except subprocess.TimeoutExpired:
        return {
            "success": False,
            "message": _("OpenBAO unseal operation timed out"),
            "status": get_openbao_status(),
        }
    except Exception:  # NOSONAR
        logger.exception("Exception occurred while unsealing OpenBAO")
        return {
            "success": False,
            "message": _("Error unsealing OpenBAO"),
            "status": get_openbao_status(),
        }


@router.get("/openbao/status", dependencies=[Depends(JWTBearer())])
def get_status():
    """
    Get the current status of the OpenBAO server, and how many automation
    secret values wait to be deleted from it in this tenant (ROADMAP 28.5:
    deletes OpenBAO refused, retried in the background).
    """
    # pylint: disable=import-outside-toplevel
    from backend.services import automation_secret_deletes  # noqa: PLC0415

    status = get_openbao_status()
    status["pending_secret_deletes"] = automation_secret_deletes.pending_count()
    return status


def _vault_manager(current_user=Depends(require_authenticated_user)) -> None:
    """403 unless the user may manage OpenBAO (Start Vault or Stop Vault)."""
    if not current_user.has_any_role(
        [SecurityRoles.START_VAULT, SecurityRoles.STOP_VAULT]
    ):
        raise HTTPException(
            status_code=403,
            detail=_("Permission denied: %s role required")
            % SecurityRoles.START_VAULT.value,
        )


@router.get(
    "/openbao/health",
    dependencies=[Depends(JWTBearer()), Depends(_vault_manager)],
)
def get_health():
    """
    Whether OpenBAO needs attention, for the app-wide banner (ROADMAP 28.5,
    2026-12-21): configured, reachable, sealed, the active tenant's secret
    deletes waiting for it, which problem to show and which features need
    it.  Cheap: the probe and the count are cached server-side
    (``backend/services/openbao_health``).  Only users who may manage
    OpenBAO (Start Vault or Stop Vault) get an answer.
    """
    # pylint: disable=import-outside-toplevel
    from backend.services import openbao_health  # noqa: PLC0415

    return openbao_health.summary()


@router.post(
    "/openbao/start",
    dependencies=[Depends(JWTBearer()), role_required(SecurityRoles.START_VAULT)],
)
def start_server():
    """
    Start the OpenBAO development server.
    """
    try:
        result = start_openbao()
        # Sanitize potentially sensitive information from response
        sanitized_result = {"success": result.get("success", False)}
        if not sanitized_result["success"]:
            sanitized_result["error"] = _("Failed to start OpenBAO")
        return sanitized_result
    except HTTPException:
        raise
    except Exception:  # pylint: disable=broad-except
        # Don't log exception details to avoid information disclosure
        raise HTTPException(  # pylint: disable=raise-missing-from
            status_code=500,
            detail=_("An error occurred while starting OpenBAO"),
        )


@router.post(
    "/openbao/stop",
    dependencies=[Depends(JWTBearer()), role_required(SecurityRoles.STOP_VAULT)],
)
def stop_server():
    """
    Stop the OpenBAO development server.
    """
    try:
        result = stop_openbao()
        # Sanitize potentially sensitive information from response
        sanitized_result = {"success": result.get("success", False)}
        if not sanitized_result["success"]:
            sanitized_result["error"] = _("Failed to stop OpenBAO")
        return sanitized_result
    except HTTPException:
        raise
    except Exception:  # pylint: disable=broad-except
        # Don't log exception details to avoid information disclosure
        raise HTTPException(  # pylint: disable=raise-missing-from
            status_code=500,
            detail=_("An error occurred while stopping OpenBAO"),
        )


@router.get("/openbao/config", dependencies=[Depends(JWTBearer())])
def get_config():
    """
    Get the current OpenBAO configuration from sysmanage settings.
    """
    vault_config = config.get_vault_config()

    # Remove sensitive information
    safe_config = {
        "enabled": vault_config.get("enabled", False),
        "url": vault_config.get("url", "http://localhost:8200"),
        "mount_path": vault_config.get("mount_path", "secret"),
        "timeout": vault_config.get("timeout", 30),
        "verify_ssl": vault_config.get("verify_ssl", True),
        "dev_mode": vault_config.get("dev_mode", False),
        "has_token": bool(vault_config.get("token", "").strip()),
    }

    return safe_config


@router.post(
    "/openbao/seal",
    dependencies=[Depends(JWTBearer()), role_required(SecurityRoles.STOP_VAULT)],
)
def seal_vault():
    """
    Seal the OpenBAO vault.
    """
    try:
        result = seal_openbao()
        # Sanitize potentially sensitive information from response
        sanitized_result = {"success": result.get("success", False)}
        if not sanitized_result["success"]:
            sanitized_result["error"] = _("Failed to seal OpenBAO")
        return sanitized_result
    except HTTPException:
        raise
    except Exception:  # pylint: disable=broad-except
        # Don't log exception details to avoid information disclosure
        raise HTTPException(  # pylint: disable=raise-missing-from
            status_code=500,
            detail=_("An error occurred while sealing OpenBAO"),
        )


@router.post(
    "/openbao/unseal",
    dependencies=[Depends(JWTBearer()), role_required(SecurityRoles.START_VAULT)],
)
def unseal_vault():
    """
    Unseal the OpenBAO vault.
    """
    try:
        result = unseal_openbao()
        # Sanitize potentially sensitive information from response
        sanitized_result = {"success": result.get("success", False)}
        if not sanitized_result["success"]:
            sanitized_result["error"] = _("Failed to unseal OpenBAO")
        return sanitized_result
    except HTTPException:
        raise
    except Exception:  # pylint: disable=broad-except
        # Don't log exception details to avoid information disclosure
        raise HTTPException(  # pylint: disable=raise-missing-from
            status_code=500,
            detail=_("An error occurred while unsealing OpenBAO"),
        )


# The unseal material escrow routes (/openbao/unseal-escrow, 2026-12-22) live
# in their own module; mounted here so they share this router's prefix.
from backend.api.openbao_escrow import (  # noqa: E402  pylint: disable=wrong-import-position
    router as _escrow_router,
)

router.include_router(_escrow_router)
