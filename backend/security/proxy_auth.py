# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Believe nginx's headers only when nginx sent them (2026-12-22).

nginx is the only listener anybody else can reach, and it tells the backend
things the backend cannot see for itself: the agent's client certificate
(``X-SSL-Client-Cert``, agent mutual TLS) and the real client address
(``X-Forwarded-For``, ``X-Real-IP``, ``X-Forwarded-Proto``).  But the
backend's own port is on loopback, and loopback is open to every process on
the machine: another user, or a compromised local service, holding a host's
token and its PUBLIC certificate could send the certificate header itself
and pass the client-certificate check without ever holding the private key.

So nginx proves who it is.  The package writes a random secret, once, into
``agent-mtls-proxy-auth.conf`` beside the other agent snippets -- matched by
the ``agent-mtls*.conf`` include every packaged site already has -- as

    set $sysmanage_proxy_auth "<64 hex digits>";

and the site sends it on every request it proxies
(``proxy_set_header X-SysManage-Proxy-Auth $sysmanage_proxy_auth;``).  The
file is root's, readable by the service's group only, so other local users
cannot read it.  This module reads the same file and compares in constant
time.  The middleware (startup/proxy_auth_middleware.py) then:

  * passes ``X-SSL-Client-Cert`` on only from a request carrying the secret;
    from any other it is removed, exactly as if no certificate was presented;
  * believes the address headers only from a request carrying the secret --
    with one allowance for a server upgraded before its nginx site was: until
    this process has seen nginx send the secret at all, a request without it
    is treated as nginx's (the address headers are believed, as before).
    Otherwise an old site would put every client behind 127.0.0.1 and one
    bad actor's failures would throttle everyone.  A request carrying a WRONG
    secret is never nginx's and is never believed;
  * removes the secret header itself, so nothing downstream logs it.

Where the file lives: beside the agent-mtls snippet on each platform
(``scripts/render_nginx_configs.py``; a test holds the two tables together),
``$SNAP_DATA/nginx`` in the snap, or ``security.proxy_auth_file`` in
sysmanage.yaml / ``SYSMANAGE_PROXY_AUTH_FILE`` (the container image).
"""

import hmac
import logging
import os
import platform
import re
import threading
import time
from typing import Mapping, Optional, Tuple

logger = logging.getLogger(__name__)

HEADER = "x-sysmanage-proxy-auth"
SNIPPET_NAME = "agent-mtls-proxy-auth.conf"
ENV_VAR = "SYSMANAGE_PROXY_AUTH_FILE"
CONFIG_KEY = "proxy_auth_file"  # under security:

_DEFAULT_DIR = "/etc/sysmanage/nginx"
_DIR_BY_SYSTEM = {
    "darwin": "/usr/local/etc/sysmanage/nginx",
    "freebsd": "/usr/local/etc/sysmanage/nginx",
    "netbsd": "/usr/pkg/etc/sysmanage/nginx",
    "windows": "C:/ProgramData/SysManage/nginx",
}

# The one line the backend believes.  fullmatch (never ``$``, which passes a
# trailing newline): anything else in the file is a comment or is ignored.
_LINE = re.compile(r'\s*set\s+\$sysmanage_proxy_auth\s+"([0-9a-f]{64})"\s*;\s*')

# Verdicts on one request.
VERIFIED = "verified"
NO_SECRET = "no_secret"  # this server has no (readable) secret file
MISSING = "missing"  # the request carried none
WRONG = "wrong"  # it carried one that is not ours (or several)

# How often the file is looked at again: an upgrade that writes it while the
# server runs is picked up without a restart.
_RECHECK_SECONDS = 30.0


def secret_path(
    app_config: Optional[dict] = None,
    system: Optional[str] = None,
    environ: Optional[Mapping[str, str]] = None,
) -> str:
    """Where this server reads the proxy secret."""
    environ = os.environ if environ is None else environ
    override = environ.get(ENV_VAR)
    if override:
        return override
    if app_config is None:
        try:
            from backend.config import config  # pylint: disable=import-outside-toplevel

            app_config = config.get_config()
        except Exception:  # pylint: disable=broad-exception-caught
            app_config = {}
    configured = ((app_config or {}).get("security") or {}).get(CONFIG_KEY)
    if isinstance(configured, str) and configured.strip():
        return configured.strip()
    snap_data = environ.get("SNAP_DATA")
    if snap_data and environ.get("SNAP_NAME", "sysmanage") == "sysmanage":
        return snap_data.rstrip("/") + "/nginx/" + SNIPPET_NAME
    system = (system or platform.system()).lower()
    return _DIR_BY_SYSTEM.get(system, _DEFAULT_DIR) + "/" + SNIPPET_NAME


def parse_secret(text: str) -> Optional[str]:
    """The secret in a snippet's text, or None."""
    for line in text.splitlines():
        found = _LINE.fullmatch(line)
        if found:
            return found.group(1)
    return None


def _read_snippet(path: str) -> Tuple[Optional[str], str]:
    """``(text, why)``: the snippet's text, or None and why it could not be
    read."""
    try:
        with open(path, "r", encoding="ascii", errors="replace") as handle:
            return handle.read(4096), ""
    except FileNotFoundError:
        return None, "absent"
    except OSError as exc:
        return None, f"unreadable ({exc.strerror or exc})"


def _why_not(text: Optional[str], why: str, found: bool) -> str:
    """Why no secret was taken from a snippet ("" when one was).  Worked out
    from the read and a yes/no, never from the secret itself, so the reason
    that is logged carries nothing of it."""
    if text is None:
        return why
    return "" if found else "malformed"


def read_secret(path: str) -> Tuple[Optional[str], str]:
    """``(secret, why)``: the secret, or None and why not."""
    text, why = _read_snippet(path)
    secret = parse_secret(text) if text is not None else None
    return secret, _why_not(text, why, secret is not None)


class _State:
    """The cached secret, and what this process has seen."""

    def __init__(self):
        self.lock = threading.Lock()
        self.path: Optional[str] = None
        self.secret: Optional[bytes] = None
        self.why = ""
        self.checked = 0.0
        self.nginx_seen = False
        self.logged = set()


_state = _State()


def _secret() -> Optional[bytes]:
    now = time.monotonic()
    with _state.lock:
        if _state.path is not None and now - _state.checked < _RECHECK_SECONDS:
            return _state.secret
    path = secret_path()
    # Read and parse here rather than through read_secret(): the reason kept
    # for the log must not come out of the same tuple as the secret.
    text, read_why = _read_snippet(path)
    secret = parse_secret(text) if text is not None else None
    why = _why_not(text, read_why, secret is not None)
    with _state.lock:
        _state.path = path
        _state.secret = secret.encode("ascii") if secret else None
        _state.why = why
        _state.checked = now
        return _state.secret


def check(values) -> str:
    """The verdict on the secret header values one request carried."""
    secret = _secret()
    if secret is None:
        return NO_SECRET
    if not values:
        return MISSING
    if len(values) != 1:
        return WRONG
    if hmac.compare_digest(values[0].strip(), secret):
        with _state.lock:
            _state.nginx_seen = True
        return VERIFIED
    return WRONG


def nginx_seen() -> bool:
    """Has this process had a request carrying the secret?"""
    with _state.lock:
        return _state.nginx_seen


def addresses_believed(verdict: str) -> bool:
    """Are a trusted peer's address headers believed?  See the module
    docstring for the allowance before nginx has been seen."""
    if verdict == VERIFIED:
        return True
    if verdict == WRONG:
        return False
    return not nginx_seen()


_MESSAGES = {
    NO_SECRET: (
        "No nginx proxy secret could be read from %s (%s): client "
        "certificates forwarded by nginx are ignored until it exists.  "
        "Reinstall or upgrade the package to create it."
    ),
    MISSING: (
        "A request reached the server without nginx's proxy secret but with "
        "a client certificate: the certificate was ignored.  If nginx serves "
        "this server, its site configuration predates the secret: add "
        "'proxy_set_header X-SysManage-Proxy-Auth $sysmanage_proxy_auth;' to "
        "its proxied locations (the packaged site file has it), then reload "
        "nginx.  Secret file: %s"
    ),
    "missing_after_seen": (
        "A request reached the server's own port directly (not through "
        "nginx) carrying proxy headers; they were ignored.  Secret file: %s"
    ),
    WRONG: (
        "A request carried a proxy secret that is not this server's; its "
        "client certificate and address headers were ignored.  Secret file: %s"
    ),
}


def note_refused(verdict: str) -> None:
    """Log, once per cause per process, why forwarded headers were refused."""
    cause = verdict
    if verdict == MISSING and nginx_seen():
        cause = "missing_after_seen"
    with _state.lock:
        if cause in _state.logged:
            return
        _state.logged.add(cause)
        path, why = _state.path, _state.why
    message = _MESSAGES.get(cause)
    if message is None:
        return
    if cause == NO_SECRET:
        logger.warning(message, path, why)
    else:
        logger.warning(message, path)


def status(verdict: Optional[str]) -> str:
    """For the Settings card, from the verdict on the request asking (it came
    through nginx): ``ok`` (nginx sent the secret), ``not_sent`` (this server
    has one; nginx did not send it), ``not_configured`` (no secret file)."""
    if verdict == VERIFIED:
        return "ok"
    if verdict == NO_SECRET:
        return "not_configured"
    return "not_sent"


def reset_for_tests() -> None:
    """Forget the cached secret and everything seen (tests only)."""
    global _state  # pylint: disable=global-statement
    _state = _State()
