# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Readiness checks for the SysManage container (ROADMAP 28.26).

    wait_for.py services        wait for the configuration, PostgreSQL and an
                                unsealed OpenBAO (the server's entrypoint)
    wait_for.py openbao-ready   exit 0 when OpenBAO is unsealed and the
                                server's token is in place (a healthcheck)
    wait_for.py health          exit 0 when the server answers /api/health
                                on loopback (the image's healthcheck)

Standard library plus PyYAML and psycopg from the server's own
environment.  It reads the configuration directly instead of importing
backend.config, which exits the process when the file is not there yet.
Nothing it prints contains a password or a token.
"""

import json
import os
import socket
import sys
import time
import urllib.error
import urllib.request

import yaml

CONFIG = os.environ.get("SYSMANAGE_CONFIG", "/etc/sysmanage/sysmanage.yaml")
WAIT_SECONDS = int(os.environ.get("SYSMANAGE_WAIT_SECONDS", "300"))
REPORT_EVERY = 15.0


def _say(message: str) -> None:
    print(f"wait-for: {message}", flush=True)


def _until(what: str, check, seconds: float = WAIT_SECONDS) -> bool:
    """Call ``check`` until it returns None (ready) or time runs out.
    ``check`` returns a short reason while not ready."""
    deadline = time.monotonic() + seconds
    reported = 0.0
    while True:
        reason = check()
        if reason is None:
            _say(f"{what}: ready")
            return True
        now = time.monotonic()
        if now >= deadline:
            _say(f"{what}: not ready after {int(seconds)}s ({reason})")
            return False
        if now - reported >= REPORT_EVERY:
            _say(f"{what}: waiting ({reason})")
            reported = now
        time.sleep(2)


def load_config():
    """The parsed configuration, or None while it does not exist."""
    try:
        with open(CONFIG, encoding="utf-8") as handle:
            return yaml.safe_load(handle) or {}
    except FileNotFoundError:
        return None


def _get_json(url: str, timeout: float = 5.0):
    request = urllib.request.Request(url)  # nosec B310
    try:
        # The URL is OpenBAO's or the server's own loopback, from our configuration.
        # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected
        with urllib.request.urlopen(request, timeout=timeout) as response:  # nosec B310
            return response.status, json.loads(response.read().decode() or "{}")
    except urllib.error.HTTPError as error:
        return error.code, None


def _registry(config) -> dict:
    return config.get("registry") or config.get("database") or {}


def database_check(config):
    """None once a session can run SELECT 1, else why not."""
    block = _registry(config)
    host, port = str(block.get("host", "localhost")), int(block.get("port", 5432))
    try:
        socket.create_connection((host, port), timeout=3).close()
    except OSError as error:
        return f"{host}:{port}: {error.strerror or error}"
    import psycopg  # pylint: disable=import-outside-toplevel

    try:
        with psycopg.connect(
            host=host,
            port=port,
            dbname=str(block.get("name", "sysmanage")),
            user=str(block.get("user", "sysmanage")),
            password=str(block.get("password", "")),
            connect_timeout=5,
        ) as connection:
            connection.execute("SELECT 1")
        return None
    except psycopg.Error as error:
        # The class only: a message could quote the connection settings.
        return type(error).__name__


def openbao_check(config):
    """None once OpenBAO is unsealed and the token file is readable."""
    vault = config.get("vault") or {}
    if not vault.get("enabled"):
        return None
    url = str(vault.get("url", "")).rstrip("/")
    try:
        status, body = _get_json(f"{url}/v1/sys/seal-status")
    except (urllib.error.URLError, OSError) as error:
        return f"{url}: {getattr(error, 'reason', error)}"
    if status != 200 or body is None:
        return f"{url}: HTTP {status}"
    if not body.get("initialized"):
        return "not initialized yet (the openbao-unseal service does it)"
    if body.get("sealed", True):
        return "sealed (the openbao-unseal service unseals it)"
    token_file = vault.get("token_file", "/etc/sysmanage/openbao-token")
    if not vault.get("token") and not os.access(token_file, os.R_OK):
        return f"no readable token at {token_file}"
    return None


def wait_services() -> int:
    config = {}

    def have_config():
        nonlocal config
        config = load_config()
        return None if config is not None else f"no {CONFIG} yet"

    if not _until("configuration", have_config):
        return 1
    if not _until("PostgreSQL", lambda: database_check(config)):
        return 1
    if not _until("OpenBAO", lambda: openbao_check(config)):
        return 1
    return 0


def openbao_ready() -> int:
    config = load_config()
    if config is None:
        return 1
    return 0 if openbao_check(config) is None else 1


def health() -> int:
    config = load_config() or {}
    port = int((config.get("api") or {}).get("port", 8080))
    try:
        status, _ = _get_json(f"http://127.0.0.1:{port}/api/health")
    except (urllib.error.URLError, OSError):
        return 1
    return 0 if status == 200 else 1


COMMANDS = {"services": wait_services, "openbao-ready": openbao_ready, "health": health}


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1 or argv[0] not in COMMANDS:
        print(f"usage: wait_for.py {{{'|'.join(COMMANDS)}}}", file=sys.stderr)
        return 2
    return COMMANDS[argv[0]]()


if __name__ == "__main__":
    sys.exit(main())
