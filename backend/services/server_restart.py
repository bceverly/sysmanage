# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Ask the host to restart SysManage, from the engine-update banner.

An engine update downloaded after startup only runs once SysManage restarts
(``backend.licensing.engine_restart``).  An administrator can ask for that
restart from the UI, but the server never restarts itself and holds no
sudo / doas: it only writes a request file in its own state directory.  A
root-side watcher that each package installs performs the restart outside
the server's process tree:

* systemd (deb, rpm, openSUSE, Arch): ``sysmanage-restart.path`` watches the
  file and starts the one-shot ``sysmanage-restart.service``.
* macOS: the ``com.sysmanage.restart`` LaunchDaemon watches the file.
* FreeBSD, OpenBSD, NetBSD, Alpine: a root cron entry, every minute.
* Windows: the ``SysManageRestartHelper`` scheduled task, every minute.

Each of them runs the restart helper (``installer/restart-helper``), which
trusts nothing in the file: it refuses a symlink, a file not owned by the
server's account or one older than ten minutes, deletes it, then restarts
the ``sysmanage`` service by its fixed name.  The helper is installed only
together with its watcher, so its presence is how the server knows the
button can work.  A development checkout, the snap and Homebrew install no
helper, and the UI shows the restart command instead.

The container image (container/Dockerfile, ROADMAP 28.26) is the one place
the server does stop itself: it sets ``SYSMANAGE_CONTAINER=1``, there is no
watcher and no service manager inside it, and the compose file's restart
policy (``unless-stopped``) starts a container whose server exited.  So a
request there ends the server cleanly (SIGTERM to the uvicorn main process,
a moment after the answer has gone out) and Docker brings it back, which
also runs the migrations again, as every container start does.
"""

import json
import logging
import os
import platform
import signal
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Mapping, Optional

logger = logging.getLogger(__name__)

REQUEST_NAME = "restart-request"

# Set by the container image; the restart policy is then the watcher.
CONTAINER_ENV = "SYSMANAGE_CONTAINER"
# Long enough for the answer to the request to reach the browser.
CONTAINER_EXIT_DELAY_SECONDS = 2.0
# The uvicorn worker count backend.main exports (backend/startup/workers.py).
_WORKERS_ENV = "SYSMANAGE_UVICORN_WORKERS"
# The scheduled exit in this process, once a request has been accepted.
_container_exit: Optional[threading.Timer] = None

# A request younger than this is still waiting for the watcher (a cron
# watcher can take up to a minute); a second one is refused.
PENDING_SECONDS = 5 * 60

_DEFAULT_STATE_DIR = "/var/lib/sysmanage"
_STATE_DIR_BY_SYSTEM = {
    # The OpenBSD rc script makes /var/db/sysmanage (SYSMANAGE_DB_DIR).
    "openbsd": "/var/db/sysmanage",
    "windows": "C:/ProgramData/SysManage",
}

_DEFAULT_HELPER = "/usr/sbin/sysmanage-restart-helper"
_LOCAL_SBIN_HELPER = "/usr/local/sbin/sysmanage-restart-helper"
_HELPER_BY_SYSTEM = {
    "darwin": _LOCAL_SBIN_HELPER,
    "freebsd": _LOCAL_SBIN_HELPER,
    "openbsd": _LOCAL_SBIN_HELPER,
    "netbsd": "/usr/pkg/sbin/sysmanage-restart-helper",
    "windows": "C:/Program Files/SysManage Server/sysmanage-restart-helper.ps1",
}


class RestartHelperMissing(RuntimeError):
    """No restart helper (and so no watcher) is installed on this host."""


class RestartAlreadyPending(RuntimeError):
    """A request is already waiting for the watcher."""


def _system(system: Optional[str]) -> str:
    return (system or platform.system()).lower()


def _is_snap(environ: Optional[Mapping[str, str]]) -> bool:
    environ = os.environ if environ is None else environ
    return bool(environ.get("SNAP_DATA")) and (
        environ.get("SNAP_NAME", "sysmanage") == "sysmanage"
    )


def in_container(environ: Optional[Mapping[str, str]] = None) -> bool:
    """Whether this server runs in the SysManage container image."""
    environ = os.environ if environ is None else environ
    return environ.get(CONTAINER_ENV, "") == "1"


def server_pid(environ: Optional[Mapping[str, str]] = None) -> int:
    """The process whose exit stops the whole server: uvicorn's main process.

    With one worker uvicorn serves in the main process itself; with more,
    each worker is a child of it, and ending only a worker would just have
    uvicorn start another one.
    """
    environ = os.environ if environ is None else environ
    try:
        workers = int(environ.get(_WORKERS_ENV, "1"))
    except ValueError:
        workers = 1
    return os.getppid() if workers > 1 else os.getpid()


def _stop_server() -> None:
    os.kill(server_pid(), signal.SIGTERM)


def _schedule_container_exit(user: str) -> str:
    """Accept a restart in the container: exit shortly, Docker restarts us."""
    global _container_exit  # pylint: disable=global-statement
    if _container_exit is not None:
        raise RestartAlreadyPending()
    request_id = str(uuid.uuid4())
    logger.info(
        "Restart %s requested by %s: the server exits and the container's "
        "restart policy starts it again",
        request_id,
        user,
    )
    timer = threading.Timer(CONTAINER_EXIT_DELAY_SECONDS, _stop_server)
    timer.daemon = True
    _container_exit = timer
    timer.start()
    return request_id


def request_path(system: Optional[str] = None) -> str:
    """Where the request file goes on this platform."""
    state_dir = _STATE_DIR_BY_SYSTEM.get(_system(system), _DEFAULT_STATE_DIR)
    return state_dir + "/" + REQUEST_NAME


def helper_path(
    system: Optional[str] = None, environ: Optional[Mapping[str, str]] = None
) -> Optional[str]:
    """The restart helper's path here, or None where none can exist (snap)."""
    if _is_snap(environ):
        return None
    return _HELPER_BY_SYSTEM.get(_system(system), _DEFAULT_HELPER)


def helper_installed(
    system: Optional[str] = None, environ: Optional[Mapping[str, str]] = None
) -> bool:
    """Whether a package installed the restart helper (and its watcher), or
    the container's restart policy stands in for both."""
    if in_container(environ):
        return True
    path = helper_path(system, environ)
    return bool(path) and os.path.isfile(path)


def request_pending(system: Optional[str] = None, now: Optional[float] = None) -> bool:
    """Whether a request younger than PENDING_SECONDS is still waiting (in
    the container: whether this process has already accepted one)."""
    if in_container():
        return _container_exit is not None
    try:
        written = os.lstat(request_path(system)).st_mtime
    except OSError:
        return False
    now = time.time() if now is None else now
    return now - written < PENDING_SECONDS


def write_request(user: str, system: Optional[str] = None) -> str:
    """Write the request file atomically and return its request id.

    Raises RestartHelperMissing when no helper is installed, and
    RestartAlreadyPending when an earlier request is still waiting.  The
    content is for the record only: the helper never reads it.  In the
    container no file is written: the server schedules its own exit.
    """
    if in_container():
        return _schedule_container_exit(user)
    if not helper_installed(system):
        raise RestartHelperMissing()
    if request_pending(system):
        raise RestartAlreadyPending()
    target = request_path(system)
    request_id = str(uuid.uuid4())
    body = json.dumps(
        {
            "request_id": request_id,
            "user": user,
            "requested_at": datetime.now(timezone.utc).isoformat(),
        }
    )
    directory = os.path.dirname(target)
    handle, temp = tempfile.mkstemp(prefix=".restart-", dir=directory)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(body + "\n")
        os.replace(temp, target)
    except BaseException:
        if os.path.exists(temp):
            os.unlink(temp)
        raise
    return request_id


def restart_command(system: Optional[str] = None) -> str:
    """How an operator restarts SysManage by hand on this platform."""
    if in_container():
        return "docker compose restart sysmanage"
    name = _system(system)
    if name == "windows":
        return "Restart-Service SysManageServer"
    if name == "openbsd":
        return "doas rcctl restart sysmanage"
    if name in ("freebsd", "netbsd"):
        return "sudo service sysmanage restart"
    if name == "darwin":
        if os.path.exists("/Library/LaunchDaemons/com.sysmanage.server.plist"):
            return "sudo launchctl kickstart -k system/com.sysmanage.server"
        return "sudo brew services restart sysmanage"
    if os.path.exists("/etc/alpine-release"):
        return "sudo rc-service sysmanage restart"
    return "sudo systemctl restart sysmanage"


# --- Agent mutual TLS on a fresh install (28.4, Bryan 2026-12-18) -----------
#
# nginx can ask agents for client certificates only once the SysManage CA
# exists, and the server makes the CA at its first start, after the package's
# post-install ran: the snippet used to wait for the next upgrade.  Now the
# server asks the same root-side watcher: it writes MTLS_REQUEST_NAME beside
# the restart request, and the helper writes the snippet (kept only if
# ``nginx -t`` passes) and reloads nginx.  Nothing in the file is read.

MTLS_REQUEST_NAME = "nginx-mtls-request"
# The CA the package's snippet names on every platform with the helper.
PACKAGED_CA = "/etc/sysmanage/certs/ca.crt"
_DEFAULT_MTLS_SNIPPET = "/etc/sysmanage/nginx/agent-mtls.conf"
_MTLS_SNIPPET_BY_SYSTEM = {
    "darwin": "/usr/local/etc/sysmanage/nginx/agent-mtls.conf",
    "freebsd": "/usr/local/etc/sysmanage/nginx/agent-mtls.conf",
    "netbsd": "/usr/pkg/etc/sysmanage/nginx/agent-mtls.conf",
}


def mtls_snippet_path(system: Optional[str] = None) -> str:
    """Where the package's nginx reads the agent-mtls snippet here."""
    return _MTLS_SNIPPET_BY_SYSTEM.get(_system(system), _DEFAULT_MTLS_SNIPPET)


def request_nginx_mtls(ca_path: str, system: Optional[str] = None) -> bool:
    """Ask the root helper to turn on agent certificates in nginx; True when
    a request was written.

    Only where it can help: a packaged server (the helper is installed; not
    Windows, the snap or the container), the CA in the place the package's
    snippet names, and no snippet yet."""
    name = _system(system)
    if name == "windows" or in_container() or not helper_installed(system):
        return False
    if os.path.realpath(ca_path) != os.path.realpath(PACKAGED_CA):
        return False
    if not os.path.isfile(ca_path) or os.path.lexists(mtls_snippet_path(system)):
        return False
    state_dir = os.path.dirname(request_path(system))
    target = state_dir + "/" + MTLS_REQUEST_NAME
    try:
        handle, temp = tempfile.mkstemp(prefix=".mtls-", dir=state_dir)
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(datetime.now(timezone.utc).isoformat() + "\n")
        os.replace(temp, target)
    except OSError as exc:
        logger.warning("Could not ask for agent certificates in nginx: %s", exc)
        return False
    logger.info(
        "Asked the restart helper to have nginx request agent certificates (%s)",
        target,
    )
    return True
