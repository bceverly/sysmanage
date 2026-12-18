# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""TLS to a PostgreSQL server on another machine (ROADMAP 28.4, Bryan's
decision of 2026-12-18).

libpq's default ``sslmode`` is ``prefer``: it uses TLS when the server offers
it, but checks nothing, so anyone in the network path between SysManage and a
database on another machine could read and change every query (and the
password).  A database on another machine now needs a verified connection:

* ``registry.sslmode`` (``database.sslmode`` in older files): ``verify-full`` (the default: the certificate must
  chain to a trusted CA and name the host) or ``verify-ca`` (chain only, for
  a server reached by an address its certificate does not name).  Any weaker
  mode for a non-local host is refused at startup with an error saying what
  to set.
* ``registry.sslrootcert``: the CA certificate (PEM) the server's certificate
  must chain to.  Default ``system``: the operating system's trusted CAs
  (libpq 16 and later).  A private CA's file goes here.

A local database (``localhost``, a loopback address, or a Unix socket
directory) is unchanged: nothing leaves the machine.  The same settings can
also be given in ``registry.options`` (``sslmode=...&sslrootcert=...``);
there they win over the separate keys.
"""

import ipaddress
from typing import Dict, Optional
from urllib.parse import parse_qsl, quote

VERIFYING_MODES = ("verify-full", "verify-ca")
DEFAULT_MODE = "verify-full"
DEFAULT_ROOT_CERT = "system"
_LOCAL_NAMES = ("localhost", "localhost.localdomain", "")


class DatabaseTlsError(RuntimeError):
    """A non-local database is configured without verified TLS."""


def _local_one(host: str) -> bool:
    name = host.strip()
    if name.startswith("[") and name.endswith("]"):
        name = name[1:-1]
    if name.startswith("/") or name.lower() in _LOCAL_NAMES:
        return True
    try:
        address = ipaddress.ip_address(name)
    except ValueError:
        return False
    # 0.0.0.0 / :: as a destination reach this machine (seen in configs that
    # reuse the listen address).
    return address.is_loopback or address.is_unspecified


def is_local_host(host: Optional[str]) -> bool:
    """Whether every host in ``host`` (libpq allows ``h1,h2``) is this machine."""
    if host is None:
        return True
    return all(_local_one(part) for part in str(host).split(","))


def _from_options(options) -> Dict[str, str]:
    if not options:
        return {}
    return {
        key: value
        for key, value in parse_qsl(str(options), keep_blank_values=True)
        if key in ("sslmode", "sslrootcert")
    }


def libpq_tls_params(
    host: Optional[str], db_config: Optional[dict] = None
) -> Dict[str, str]:
    """The ``sslmode`` / ``sslrootcert`` parameters a connection to ``host``
    must carry, beyond what ``database.options`` already says (``{}`` for a
    local database the administrator configured nothing for).

    Raises DatabaseTlsError when a non-local host is set to a mode that does
    not verify the server."""
    db_config = db_config or {}
    given = _from_options(db_config.get("options"))
    mode = given.get("sslmode") or db_config.get("sslmode")
    if is_local_host(host):
        params = {}
        if mode and "sslmode" not in given:
            params["sslmode"] = str(mode)
        root = db_config.get("sslrootcert")
        if root and "sslrootcert" not in given:
            params["sslrootcert"] = str(root)
        return params
    mode = str(mode or DEFAULT_MODE)
    if mode not in VERIFYING_MODES:
        raise DatabaseTlsError(
            f"The database server {host} is on another machine, so SysManage "
            f"needs a verified TLS connection to it, but sslmode is {mode!r}. "
            "In sysmanage.yaml set registry.sslmode to verify-full (or verify-ca) "
            "and registry.sslrootcert to the CA certificate file that signed the "
            "database server's certificate (default: the system's trusted CAs)."
        )
    params = {}
    if "sslmode" not in given:
        params["sslmode"] = mode
    if "sslrootcert" not in given:
        params["sslrootcert"] = str(db_config.get("sslrootcert") or DEFAULT_ROOT_CERT)
    return params


def with_tls(url: str, host: Optional[str], db_config: Optional[dict] = None) -> str:
    """``url`` with the parameters ``libpq_tls_params`` asks for appended."""
    params = libpq_tls_params(host, db_config)
    for key, value in params.items():
        url += ("&" if "?" in url else "?") + f"{key}={quote(value, safe='/')}"
    return url
