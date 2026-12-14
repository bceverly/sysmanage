# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Write the container's sysmanage.yaml once, from the environment.

Runs as root in the compose stack's one-shot ``config-init`` service, before
the server starts.  The configuration is the packages' minimal bootstrap
file -- where the database and OpenBAO are, where the API listens -- and the
install-time secrets are made by the packages' own tool
(backend/config/install_secrets.py), so a container installation gets its
jwt_secret, password_salt and recovery password the same way a deb or rpm
does.

* A configuration that exists is never touched: it is the administrator's
  (mounted, or written by an earlier start), and replacing jwt_secret or
  password_salt on a live installation would lock every user out.
* The database password comes from a file (a compose secret), never from an
  environment variable, which ``docker inspect`` would show to anyone with
  access to the Docker socket.
* Nothing secret is printed.  The file is root's, readable by the server's
  group only (0640), as the packages leave /etc/sysmanage.yaml.
"""

import grp
import json
import os
import sys
import tempfile

sys.path.insert(0, os.environ.get("SYSMANAGE_HOME", "/opt/sysmanage"))

# pylint: disable=wrong-import-position
from backend.config import install_secrets  # noqa: E402

PLACEHOLDER = "CHANGE_ME_GENERATED_AT_INSTALL"

TEMPLATE = """\
# SysManage server configuration, written by the container's first start
# (container/server/config_init.py).  It is yours from now on: later starts
# never rewrite it.  To change it, copy it out, edit the copy, and put it
# back with its owner and mode (see container/README.md):
#   docker compose cp sysmanage:/etc/sysmanage/sysmanage.yaml ./sysmanage.yaml
#   docker compose run --rm --no-deps -v "$PWD/sysmanage.yaml:/in.yaml:ro" \
#       config-init --replace /in.yaml
#   docker compose restart sysmanage

api:
  # Loopback only: nginx, whose network this container shares, is the one
  # listener anybody can reach.
  host: "127.0.0.1"
  port: 8080

registry:
  host: {db_host}
  port: {db_port}
  name: {db_name}
  user: {db_user}
  password: {db_password}

vault:
  enabled: {vault_enabled}
  url: {vault_url}
  # Written by the openbao-unseal service: root's, readable by this group.
  token_file: "/etc/sysmanage/openbao-token"

security:
  admin_userid: {admin_userid}
  admin_password: {admin_password}
  password_salt: "CHANGE_ME_IN_PRODUCTION_USE_RANDOM_STRING"
  jwt_secret: "CHANGE_ME_IN_PRODUCTION_USE_RANDOM_SECRET"
  jwt_algorithm: "HS256"

logging:
  level: {log_level}
  format: "%(asctime)s - %(name)s - %(levelname)s - %(message)s"

multitenancy:
  enabled: false
"""


class ConfigError(Exception):
    """The environment cannot make a configuration; the message says why."""


def _quoted(value: str) -> str:
    """A YAML double-quoted scalar (a JSON string is one)."""
    return json.dumps(value)


def _read_secret(path: str, what: str, required: bool) -> str:
    if not path or not os.path.isfile(path):
        if required:
            raise ConfigError(
                f"{what}: no file at {path or '(unset)'}.  Run container/setup.sh "
                "first: it writes secrets/db_password and secrets/admin_password."
            )
        return ""
    with open(path, encoding="utf-8") as handle:
        value = handle.read().strip()
    if required and not value:
        raise ConfigError(f"{what}: {path} is empty")
    return value


def render(environ) -> str:
    """The configuration text for ``environ`` (placeholders for the secrets
    install_secrets generates)."""
    password = _read_secret(
        environ.get("SYSMANAGE_DB_PASSWORD_FILE", "/run/secrets/db_password"),
        "database password",
        required=True,
    )
    admin_password = _read_secret(
        environ.get("SYSMANAGE_ADMIN_PASSWORD_FILE", "/run/secrets/admin_password"),
        "recovery admin password",
        required=False,
    )
    vault_url = environ.get("SYSMANAGE_VAULT_URL", "http://openbao:8200").strip()
    return TEMPLATE.format(
        db_host=_quoted(environ.get("SYSMANAGE_DB_HOST", "postgres")),
        db_port=int(environ.get("SYSMANAGE_DB_PORT", "5432")),
        db_name=_quoted(environ.get("SYSMANAGE_DB_NAME", "sysmanage")),
        db_user=_quoted(environ.get("SYSMANAGE_DB_USER", "sysmanage")),
        db_password=_quoted(password),
        vault_enabled="true" if vault_url else "false",
        vault_url=_quoted(vault_url or "http://127.0.0.1:8200"),
        admin_userid=_quoted(
            environ.get("SYSMANAGE_ADMIN_EMAIL", "admin@example.com").strip()
        ),
        admin_password=_quoted(admin_password or PLACEHOLDER),
        log_level=_quoted(
            environ.get("SYSMANAGE_LOG_LEVEL", "INFO|WARNING|ERROR|CRITICAL")
        ),
    )


def write(path: str, text: str, group: str) -> None:
    """Create ``path`` (root:group 0640) without following a link."""
    directory = os.path.dirname(path)
    handle, temp = tempfile.mkstemp(prefix=".sysmanage-", dir=directory)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            os.fchmod(out.fileno(), 0o640)
            try:
                os.fchown(out.fileno(), 0, grp.getgrnam(group).gr_gid)
            except (KeyError, PermissionError):
                pass  # not root (a test): the mode still keeps others out
            out.write(text)
        os.replace(temp, path)
    except BaseException:
        if os.path.exists(temp):
            os.unlink(temp)
        raise


def replace(path: str, source: str, group: str) -> int:
    """Install an edited copy as the configuration (root:group 0640)."""
    try:
        with open(source, encoding="utf-8") as handle:
            text = handle.read()
    except OSError as error:
        print(f"config-init: cannot read {source}: {error}", file=sys.stderr)
        return 1
    write(path, text, group)
    print(f"{path} replaced; restart the server: docker compose restart sysmanage")
    return 0


def main(argv=None, environ=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    environ = os.environ if environ is None else environ
    path = environ.get("SYSMANAGE_CONFIG", "/etc/sysmanage/sysmanage.yaml")
    group = environ.get("SYSMANAGE_USER", "sysmanage")
    if argv[:1] == ["--replace"] and len(argv) == 2:
        return replace(path, argv[1], group)
    if argv:
        print("usage: sysmanage-config-init [--replace FILE]", file=sys.stderr)
        return 2
    if os.path.lexists(path):
        print(f"{path} exists; left as it is.")
        return 0
    try:
        text = render(environ)
    except (ConfigError, ValueError) as error:
        print(f"config-init: {error}", file=sys.stderr)
        return 1
    write(path, text, group)
    # The packages' generator: only CHANGE_ME placeholders are replaced, and
    # it names where the recovery password is, never the password itself.
    print(install_secrets.apply_to_file(path))
    return 0


if __name__ == "__main__":
    sys.exit(main())
