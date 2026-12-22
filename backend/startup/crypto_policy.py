# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Post-quantum key exchange under a system-wide crypto policy (ROADMAP 28.18).

The server's own outbound connections (license phone-home, engine downloads,
federation, a remote PostgreSQL) use the TLS library of its Python.  On RHEL 9
and its rebuilds, Amazon Linux 2023 and other Red Hat-family systems that
Python links OpenSSL 3.5, yet their DEFAULT crypto policy
(``/etc/crypto-policies/back-ends/opensslcnf.config``) offers no ML-KEM group,
so every such connection stayed classical (Rocky 9.9, python3.12 with OpenSSL
3.5.9: a handshake with a server that offers only X25519MLKEM768 failed,
2026-12-22).  A bundled Python obeys the policy too: it reads the system's
openssl.cnf.

The same answer as the agent's ``src/sysmanage_agent/crypto_policy.py``
(sysmanage-agent; decided 2026-12-06, Bryan, option 1): the server writes a
private copy of the system OpenSSL configuration whose crypto-policy include
points at a copy of the policy with X25519MLKEM768 put first.  Every other
setting the administrator's policy makes (protocols, ciphers, signature
algorithms, the other groups) is kept, and nothing else on the host changes.
Left alone:

- a host in FIPS mode -- its policy is a compliance requirement -- unless
  sysmanage.yaml says ``security:`` / ``post_quantum_in_fips: true``;
- a policy that already offers an ML-KEM group (Fedora 43, DEFAULT:PQ);
- an OPENSSL_CONF the operator set themselves;
- a system with no crypto-policies, or a layout this does not recognize.

OpenSSL reads its configuration once, when the process first loads it, and
Python's own start-up already has.  So the first call writes the files and
re-executes the server with OPENSSL_CONF set.  Unlike the agent, the server
KEEPS OPENSSL_CONF in its environment: its workers are fresh interpreters
(multiprocessing "spawn") that must read the same configuration, and the
configuration only adds a group to what the system policy allows.
``backend/main.py`` calls ``apply()`` before importing anything else;
standard library only.
"""

import os
import sys
import tempfile

POLICY = "/etc/crypto-policies/back-ends/opensslcnf.config"
SYSTEM_CONFIGS = ("/etc/pki/tls/openssl.cnf", "/etc/ssl/openssl.cnf")
FIPS_FLAG = "/proc/sys/crypto/fips_enabled"
FIPS_OVERRIDE_KEY = "post_quantum_in_fips"
# Its own key-share tuple ahead of the policy's groups; "?" lets an OpenSSL
# that does not know the name skip it rather than refuse the configuration.
PQ_TUPLE = "*?X25519MLKEM768/"
# Set on the re-executed process: the configuration it is to load.
MARKER = "SYSMANAGE_OPENSSL_CONF"


def _read(path: str):
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    except OSError:
        return None


def _fips(path: str = FIPS_FLAG) -> bool:
    return (_read(path) or "").strip() == "1"


def _yaml_true(value: str) -> bool:
    value = value.split("#", 1)[0].strip().strip("'\"").lower()
    return value in ("true", "yes", "on", "1")


def server_config_path(environ=None) -> str:
    """The configuration file backend/config/config.py reads first."""
    environ = os.environ if environ is None else environ
    return (
        environ.get("SYSMANAGE_CONFIG_PATH")
        or environ.get("SYSMANAGE_CONFIG")
        or "/etc/sysmanage.yaml"
    )


def _security_setting(text: str, wanted: str):
    """The raw value of ``security.<wanted>`` in a block-style YAML file."""
    in_security = False
    for line in text.splitlines():
        bare = line.split("#", 1)[0].rstrip()
        if not bare.strip():
            continue
        if not line[0].isspace():
            in_security = bare.strip() == "security:"
            continue
        key, sep, value = bare.strip().partition(":")
        if in_security and sep and key.strip() == wanted:
            return value
    return None


def fips_override(config_path=None) -> bool:
    """Whether sysmanage.yaml sets ``security.post_quantum_in_fips``.

    Anything this small reader does not understand counts as not set, which
    keeps the FIPS policy (backend/config/config.py's
    is_post_quantum_in_fips_allowed reads the same key for the UI).
    """
    text = _read(config_path or server_config_path())
    if text is None:
        return False
    value = _security_setting(text, FIPS_OVERRIDE_KEY)
    return value is not None and _yaml_true(value)


def augmented_policy(text: str):
    """The policy with ML-KEM put first, or None if it needs no change."""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        name, sep, value = line.partition("=")
        if not sep or name.strip().lower() != "groups":
            continue
        if "mlkem" in value.lower():
            return None
        lines[index] = f"{name.rstrip()} = {PQ_TUPLE}{value.strip()}"
        return "\n".join(lines) + "\n"
    return None  # no Groups line: OpenSSL's own defaults already offer it


def _state_dirs(environ):
    base = environ.get("SYSMANAGE_DB_DIR") or "/var/lib/sysmanage"
    return (os.path.join(base, "crypto-policy"),)


def _writable_dir(environ):
    for path in _state_dirs(environ):
        try:
            # Holds only this server's own openssl.cnf: owner only.
            os.makedirs(path, mode=0o700, exist_ok=True)
            if os.access(path, os.W_OK):
                return path
        except OSError:
            continue
    return tempfile.mkdtemp(prefix="sysmanage-tls-")


def _write(path: str, text: str) -> None:
    fresh = f"{path}.new"
    # Created 0600, never wider even for a moment.
    descriptor = os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.chmod(fresh, 0o600)  # an older file of that name kept its own mode
    os.replace(fresh, path)


def _load(environ) -> str:
    """In the re-executed process: load the configuration now."""
    # Imported here, after OPENSSL_CONF is in place: creating a context makes
    # OpenSSL read its configuration, once for the whole process.
    import ssl  # pylint: disable=import-outside-toplevel

    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    environ.pop(MARKER, None)
    return "fips-override" if _fips() else "augmented"


def _first_config(configs):
    """The text of the first system OpenSSL configuration that exists."""
    for config in configs:
        system = _read(config)
        if system is not None:
            return system
    return None


def _write_own(environ, policy: str, augmented: str, system: str):
    """Write this server's policy and configuration; the configuration's
    path, or None when they could not be written."""
    try:
        directory = _writable_dir(environ)
        own_policy = os.path.join(directory, "opensslcnf.config")
        own_config = os.path.join(directory, "openssl.cnf")
        _write(own_policy, augmented)
        _write(own_config, system.replace(policy, own_policy))
    except OSError:
        return None
    return own_config


def _reexec(environ) -> None:
    """Start this program again, same interpreter and arguments, so OpenSSL
    reads OPENSSL_CONF from the beginning (the pid stays the same)."""
    argv = list(getattr(sys, "orig_argv", None) or [sys.executable] + sys.argv)
    # The server re-running ITSELF: its own interpreter and arguments, and its
    # own environment plus OPENSSL_CONF naming a file this module just wrote
    # where only the server can write (its state directory, or a private
    # mkdtemp).  Nothing from the network or another user reaches it.
    # nosemgrep: python.lang.security.audit.dangerous-os-exec-tainted-env-args.dangerous-os-exec-tainted-env-args
    os.execve(sys.executable, argv, dict(environ))  # nosec B606


def _unchanged_reason(environ, policy: str):
    """Why the policy is left as it is, or None when it is to be augmented."""
    if not sys.platform.startswith("linux"):
        return "not-linux"
    if environ.get("OPENSSL_CONF"):
        return "operator-config"
    if _read(policy) is None:
        return "no-policy"
    if _fips() and not fips_override(server_config_path(environ)):
        return "fips"
    return None


def apply(
    environ=None, policy: str = POLICY, configs=SYSTEM_CONFIGS, reexec=None
) -> str:
    """Point this process at the policy plus ML-KEM; returns what it did."""
    environ = os.environ if environ is None else environ
    if environ.get(MARKER) and environ.get(MARKER) == environ.get("OPENSSL_CONF"):
        return _load(environ)
    reason = _unchanged_reason(environ, policy)
    if reason:
        return reason
    augmented = augmented_policy(_read(policy) or "")
    if augmented is None:
        return "already-post-quantum"
    system = _first_config(configs)
    if system is None:
        return "no-system-config"
    if policy not in system:
        return "unrecognized-config"
    own_config = _write_own(environ, policy, augmented, system)
    if own_config is None:
        return "not-written"
    environ["OPENSSL_CONF"] = own_config
    environ[MARKER] = own_config
    (reexec or _reexec)(environ)
    return "augmented"
