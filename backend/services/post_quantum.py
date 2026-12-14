# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Moving the fleet to post-quantum key exchange (28.18).

While classical connections are allowed, every page says how many hosts are
still classical or not reporting, so an admin can push those agents their
upgrade while they can still connect.  When every host is post-quantum the
banner says so and links to "Refuse classical connections".

The setting is installation-wide (one nginx serves every tenant) and reaches
nginx with no reload: this module writes or deletes a flag file beside the
server's data, and the package-written include (render_nginx_configs.py,
``PQ_SNIPPET``) checks it on every request.  The database holds the setting;
the file follows it (``reconcile``), so a restore or a new data directory
cannot leave nginx enforcing something the settings page says is off.
"""

import logging
import os
import platform
import re
import shutil
import socket
import subprocess  # nosec B404
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from backend.config import settings_service
from backend.persistence import models
from backend.persistence.partitions import iter_host_databases
from backend.services import airgap_paths, tls_posture

logger = logging.getLogger(__name__)

SETTING = "post_quantum_required"
LEFT_OUT_SETTING = "post_quantum_left_out"
# Hosts not heard from in this long are not counted: one powered-off machine
# must not hold the "everything looks good" banner back for ever.
SEEN_WITHIN = timedelta(days=7)
LISTED = 50

# An installation made before post-quantum became the default keeps allowing
# classical connections until an admin requires post-quantum.  A NEW one has
# both requirements switched on once, at its first start
# (apply_new_install_defaults).
DEFAULT_REQUIRED = False
# server_configuration.settings: "existing" (written by migration
# q140pqdefaults where users or hosts already existed) or "applied" (the new
# installation defaults were set).  Absent = not decided yet.
DEFAULTS_SETTING = "post_quantum_defaults"


def flag_path() -> str:
    """Where nginx looks: ``<data dir>/tls/post-quantum-required``."""
    data_dir = os.path.dirname(airgap_paths.repo_root())
    return os.path.join(data_dir, "tls", "post-quantum-required")


def required() -> bool:
    """Whether classical connections are refused."""
    value = settings_service.get_setting(SETTING)
    return DEFAULT_REQUIRED if value is None else bool(value)


def write_flag(on: bool, path: Optional[str] = None) -> None:
    """Make the flag file match ``on``; raises OSError when it cannot."""
    path = path or flag_path()
    if on:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(
                "SysManage refuses classical key exchange on agent connections.\n"
                "Change it in Settings -> Configuration, not here: the server\n"
                "puts this file back to match its setting when it starts.\n"
            )
    elif os.path.exists(path):
        os.remove(path)


def _existing_installation() -> Optional[bool]:
    """True when this installation already has users, hosts or tenants;
    False when it has none; None when that cannot be told yet.

    Never "no hosts" just because a database could not be read (2026-12-12,
    production): at startup the licensed multi-tenancy engine is not loaded
    yet, so every tenant database was skipped, the empty bootstrap database
    looked like a new installation, and both post-quantum requirements were
    switched on for a fleet with an agent that cannot meet them.  A tenant
    existing at all is enough to know the installation is not new."""
    # pylint: disable-next=import-outside-toplevel
    from backend.persistence import partitions

    try:
        session = (
            partitions._open_bootstrap_session()
        )  # pylint: disable=protected-access
        try:
            for model in (models.User, models.Host):
                if session.query(model.id).first() is not None:
                    return True
        finally:
            session.close()
        # pylint: disable-next=import-outside-toplevel
        from backend.config import config

        if not config.is_multitenancy_enabled():
            return False
        # pylint: disable-next=import-outside-toplevel
        from backend.persistence.models import RegistryTenantPlacement

        with partitions.partition_session(
            partition=partitions.PARTITION_REGISTRY
        ) as registry:
            return registry.query(RegistryTenantPlacement.tenant_id).first() is not None
    except Exception:  # pylint: disable=broad-exception-caught
        logger.warning(
            "Post-quantum defaults: could not tell whether this installation is "
            "new; deciding at the next start",
            exc_info=True,
        )
        return None


def _refuse_by_default() -> bool:
    """Refuse classical connections on a new installation only where this
    server's nginx can offer post-quantum and FIPS mode does not stand in the
    way -- the same conditions the "Refuse classical connections" switch
    checks, so a default never locks out every agent."""
    nginx = server_nginx()
    if not nginx or not nginx.get("capable"):
        return False
    return not server_fips() or fips_override_allowed()


def apply_new_install_defaults() -> Optional[str]:
    """Once per installation, at its first start: on a new installation
    require the post-quantum agent channel and (where nginx can offer it)
    refuse classical key exchange.  An installation that already has hosts
    keeps what it had.  Returns what was decided, or None when it already
    was.  An admin can switch either off afterward; this never runs again."""
    if settings_service.get_setting(DEFAULTS_SETTING) is not None:
        return None
    existing = _existing_installation()
    if existing is None:
        return None  # cannot tell yet: nothing decided, asked again next start
    if existing:
        # Upgraded before migration q140pqdefaults ran: an existing one.
        settings_service.set_setting(DEFAULTS_SETTING, "existing")
        return "existing"
    set_channel_required(True)
    refuse = _refuse_by_default()
    if settings_service.get_setting(SETTING) is None:
        settings_service.set_setting(SETTING, refuse)
    settings_service.set_setting(DEFAULTS_SETTING, "applied")
    logger.info(
        "Post-quantum: new installation, so agents must use the post-quantum "
        "channel%s",
        (
            " and classical key exchange is refused"
            if refuse
            else "; classical key exchange stays allowed because this server's "
            "nginx cannot offer post-quantum (or FIPS mode is on)"
        ),
    )
    return "applied"


def reconcile() -> None:
    """At startup: the file follows the setting.  Never fatal."""
    try:
        apply_new_install_defaults()
    except Exception as error:  # pylint: disable=broad-exception-caught
        logger.warning("Post-quantum: new-installation defaults not applied: %s", error)
    try:
        write_flag(required())
    except OSError as error:
        logger.warning(
            "Post-quantum: could not update %s to match the setting: %s",
            flag_path(),
            error,
        )


def _host_row(host, status: str, tenant_id) -> Dict:
    return {
        "id": str(host.id),
        "fqdn": host.fqdn,
        "tls_status": status,
        "tls_group": host.tls_group,
        "tls_library": host.tls_library,
        "tenant_id": str(tenant_id) if tenant_id else None,
        # A FIPS-mode host is classical by policy, not by an old agent: it
        # stays classical until validated modules include ML-KEM, and an
        # agent upgrade does not change that.
        "fips": bool(getattr(host, "fips_enabled", False)),
        # The post-quantum channel (28.23), as the server observed it.
        "pq_channel": getattr(host, "pq_channel", None),
    }


def _count_channel(host, status, tenant_id, counts, not_ready) -> None:
    """Tally one host's post-quantum channel (28.23); list it unless it has one."""
    value = getattr(host, "pq_channel", None)
    key = value if value in ("authenticated", "none") else "unknown"
    counts[key] += 1
    if key != "authenticated":
        not_ready.append(_host_row(host, status, tenant_id))


def fleet(now: Optional[datetime] = None) -> Dict:
    """Counts over every host-bearing database: approved hosts seen within
    ``SEEN_WITHIN``, by key exchange, and the first ``LISTED`` not ready."""
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    cutoff = now - SEEN_WITHIN
    counts = {tls_posture.POST_QUANTUM: 0, tls_posture.CLASSICAL: 0}
    counts[tls_posture.UNKNOWN] = 0
    fips = 0
    not_ready: List[Dict] = []
    channel = {"authenticated": 0, "none": 0, "unknown": 0}
    channel_not_ready: List[Dict] = []
    restate_not_ready: List[Dict] = []
    # pylint: disable-next=import-outside-toplevel
    from backend.services import proxy_post_quantum, server_certificate

    # Which agents could validate an ML-DSA server certificate (28.29).
    certificate_agents = server_certificate.AgentTally()
    for label, tenant_id, session in iter_host_databases():
        try:
            hosts = (
                session.query(models.Host)
                .filter(
                    models.Host.approval_status == "approved",
                    models.Host.last_access >= cutoff,
                )
                .all()
            )
            for host in hosts:
                status = tls_posture.status(host)
                counts[status] += 1
                _count_channel(host, status, tenant_id, channel, channel_not_ready)
                certificate_agents.add(host, tenant_id)
                if status != tls_posture.POST_QUANTUM:
                    row = _host_row(host, status, tenant_id)
                    fips += row["fips"]
                    not_ready.append(row)
            restate_not_ready.extend(
                proxy_post_quantum.classical_clients(session, tenant_id)
            )
        except Exception:  # pylint: disable=broad-except
            logger.exception("Post-quantum: hosts in %s not counted", label)
        finally:
            session.close()
    not_ready.sort(key=lambda row: (row["tls_status"], row["fqdn"] or ""))
    channel_not_ready.sort(key=lambda row: row["fqdn"] or "")
    return {
        "post_quantum": counts[tls_posture.POST_QUANTUM],
        "classical": counts[tls_posture.CLASSICAL],
        "unknown": counts[tls_posture.UNKNOWN],
        "fips": fips,
        "not_ready": not_ready[:LISTED],
        "channel_authenticated": channel["authenticated"],
        "channel_none": channel["none"],
        "channel_unknown": channel["unknown"],
        "channel_not_ready": channel_not_ready[:LISTED],
        # Hosts whose restate a proxy requiring post-quantum would refuse.
        "restate_classical": len(restate_not_ready),
        "restate_not_ready": restate_not_ready[:LISTED],
        "certificate_agents": certificate_agents.result(),
    }


# --- this server's own nginx -----------------------------------------------

_NGINX_CACHE: Dict[str, object] = {}
_NGINX_TTL = 3600.0
_LIBRARY = re.compile(r"(OpenSSL|LibreSSL) (\d+)\.(\d+)(?:\.(\d+))?")


def library_capable(name: str, major: int, minor: int) -> bool:
    """OpenSSL 3.5+ or LibreSSL 4.3+ can negotiate X25519MLKEM768."""
    if name == "OpenSSL":
        return (major, minor) >= (3, 5)
    return (major, minor) >= (4, 3)


def parse_nginx_v(text: str) -> Optional[Dict]:
    """The TLS library nginx runs with, from ``nginx -V``."""
    running = re.search(r"running with ((?:OpenSSL|LibreSSL) [\d.]+)", text)
    found = _LIBRARY.search(running.group(1) if running else text)
    if not found:
        return None
    name, major, minor = found.group(1), int(found.group(2)), int(found.group(3))
    return {
        "library": found.group(0),
        "capable": library_capable(name, major, minor),
    }


# The compose stack (container/, ROADMAP 28.26) runs nginx in its own
# container, so there is no binary here to ask: the nginx container writes
# its ``nginx -V`` to a shared volume and the server image names the file.
NGINX_V_FILE_ENV = "SYSMANAGE_NGINX_V_FILE"


def _nginx_v_from_file() -> Optional[str]:
    """``nginx -V`` as recorded by the nginx container, or None."""
    path = os.environ.get(NGINX_V_FILE_ENV)
    if not path:
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read(65536)
    except OSError as error:
        logger.debug("Post-quantum: %s unreadable: %s", path, error)
        return None


def server_nginx() -> Optional[Dict]:
    """``{"library", "capable"}`` for this host's nginx, or None (no nginx
    here -- a development server, or nginx on another machine).  Cached."""
    cached = _NGINX_CACHE.get("value")
    if cached is not None and time.monotonic() - _NGINX_CACHE["at"] < _NGINX_TTL:
        return cached or None
    value: Dict = {}
    binary = shutil.which("nginx") or next(
        (
            path
            for path in (
                "/usr/sbin/nginx",
                "/usr/local/sbin/nginx",
                "/usr/pkg/sbin/nginx",
            )
            if os.path.exists(path)
        ),
        None,
    )
    if binary:
        try:
            # A fixed argv (nginx -V), no shell.
            done = subprocess.run(  # nosec B603
                [binary, "-V"], capture_output=True, text=True, timeout=10, check=False
            )
            value = parse_nginx_v(done.stderr + done.stdout) or {}
        except (OSError, subprocess.SubprocessError) as error:
            logger.debug("Post-quantum: nginx -V failed: %s", error)
    else:
        value = parse_nginx_v(_nginx_v_from_file() or "") or {}
    _NGINX_CACHE.update(value=value, at=time.monotonic())
    return value or None


def server_fips(
    proc_path: str = "/proc/sys/crypto/fips_enabled", system: Optional[str] = None
) -> bool:
    """Whether this server runs in FIPS mode (Linux kernel flag, Windows policy).

    A FIPS installation keeps the system nginx and its validated TLS library,
    which has no ML-KEM yet: FIPS and post-quantum exclude each other until
    validated modules include it (28.18).
    """
    system = system or platform.system()
    if system == "Windows":
        try:
            import winreg  # pylint: disable=import-outside-toplevel,import-error

            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SYSTEM\CurrentControlSet\Control\Lsa\FipsAlgorithmPolicy",
            ) as key:
                return winreg.QueryValueEx(key, "Enabled")[0] == 1
        except OSError:
            return False
    try:
        with open(proc_path, encoding="ascii") as handle:
            return handle.read().strip() == "1"
    except OSError:
        return False


def fips_override_allowed() -> bool:
    """sysmanage.yaml allows post-quantum on a FIPS server (see config)."""
    # pylint: disable-next=import-outside-toplevel
    from backend.config import config

    return config.is_post_quantum_in_fips_allowed()


def warn_if_fips_override(log=None) -> bool:
    """At start: say so loudly when a FIPS server allows post-quantum."""
    if not (server_fips() and fips_override_allowed()):
        return False
    (log or logger).warning(
        "This server runs in FIPS mode, but sysmanage.yaml sets "
        "security.post_quantum_in_fips: post-quantum key exchange (ML-KEM) may "
        "be required and served. ML-KEM is in no FIPS 140-3 validated module "
        "yet, so those connections are outside the FIPS boundary. Remove the "
        "setting to keep this server FIPS-only."
    )
    return True


def summary() -> Dict:
    """Everything the banner and the settings card show."""
    hosts = fleet()
    agents = hosts.pop("certificate_agents", None)
    nginx = server_nginx()
    fips = server_fips()
    left_out = settings_service.get_setting(LEFT_OUT_SETTING) or []
    return {
        "required": required(),
        "hosts": hosts,
        "server_tls_library": nginx["library"] if nginx else None,
        "server_capable": nginx["capable"] if nginx else None,
        "server_fips": fips,
        # sysmanage.yaml's security.post_quantum_in_fips: allowed anyway.
        "server_fips_override": fips and fips_override_allowed(),
        "left_out": left_out if required() else [],
        "channel": channel_summary(),
        # sysmanage.yaml's security.post_quantum_banner (no UI switch).
        "banner": banner_shown(),
        # Classical agents refused while the requirement is on (pq_refusals).
        "refused": _refused(),
        "server_fqdn": socket.getfqdn(),
        # The certificate nginx presents, and whether a stronger one exists.
        "server_certificate": _server_certificate(agents),
    }


def _server_certificate(agents) -> Optional[Dict]:
    # pylint: disable-next=import-outside-toplevel
    from backend.services import server_certificate

    try:
        return server_certificate.view(agents)
    except Exception:  # pylint: disable=broad-exception-caught
        logger.exception("Server certificate: status not built")
        return None


def banner_shown() -> bool:
    """sysmanage.yaml shows the migration banner (see config)."""
    # pylint: disable-next=import-outside-toplevel
    from backend.config import config

    return config.is_post_quantum_banner_shown()


def _refused() -> List[Dict]:
    # pylint: disable-next=import-outside-toplevel
    from backend.services import pq_refusals

    return pq_refusals.recent()


def channel_summary() -> Dict:
    """The post-quantum channel (28.23): offered, required, and the SHA-256
    of the ML-DSA key agents pin -- shown so an operator can compare it with
    what an agent logged, or put it in an agent's configuration up front."""
    # pylint: disable-next=import-outside-toplevel
    from backend.websocket import pq_link

    return {
        "offered": pq_link.offered(),
        "required": pq_link.required(),
        "key_sha256": pq_link.key_sha256(),
    }


def set_channel_required(on: bool) -> None:
    """Create or remove the flag every worker checks on each new connection."""
    # pylint: disable-next=import-outside-toplevel
    from backend.websocket import pq_link

    path = pq_link.required_flag_path()
    if on:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("refuse agents without the post-quantum channel\n")
    elif os.path.exists(path):
        os.remove(path)


def set_required(on: bool, left_out: Optional[List[Dict]] = None) -> None:
    """Store the setting and move the flag file with it.  The file is written
    first: a setting nginx cannot see would be a lie on the settings page."""
    write_flag(on)
    settings_service.set_setting(SETTING, bool(on))
    settings_service.set_setting(LEFT_OUT_SETTING, list(left_out or []) if on else [])
    # Every restate-proxy that can take it follows (restate 5.3.0.0).
    # pylint: disable-next=import-outside-toplevel
    from backend.services import proxy_post_quantum

    proxy_post_quantum.resend_everywhere()
