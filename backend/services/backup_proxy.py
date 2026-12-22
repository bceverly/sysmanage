# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""restate-proxy: how hosts reach a target's storage (ROADMAP 25.5, 28.10).

restate-proxy is the only way hosts reach a target's storage: it runs on the
storage host and hosts reach their repositories at
``https://<proxy_host>:<proxy_port>/v1/<client>``.  SysManage no longer
supports NFS for backups (28.10): a target still on ``nfs`` after an upgrade
is sent nothing -- no job files, no jobs -- until it is switched to
restate-proxy (``nfs_retired``), and the Backups page says so.

* **Clients and grants.**  A host's client name is its host id, and
  ``<host id>.previous`` reads the repository before Pro+ encryption.  The
  storage host's agent writes one grant file per client from what
  ``storage_proxy`` sends, and removes the ones it no longer gets.
* **Tokens are the host's own.**  The backed-up host makes each token
  itself, keeps it root's alone, and reports only its SHA-256; the grant
  names that hash.  No token is ever in a command, the queue or a database.
  A new hash keeps the one before it in the grant for one more configure,
  so a job started with the old token still finishes.
* **Everything goes through the proxy.**  Captures, restores, browsing and
  comparisons: the host is told ``capture``, mounts nothing, and its storage
  host makes no export for it (``export: false``); the storage host's
  prepare makes the repository, since through a proxy restate cannot.
"""

import ipaddress
import json
import re
from typing import Any, Dict, List, Optional

from cryptography import x509
from sqlalchemy.orm import Session, object_session

from backend.persistence import models

# A target left on NFS from before 28.10: nothing is sent for it.
NFS = "nfs"
PROXY = "proxy"
TRANSPORTS = (PROXY,)
DEFAULT_PORT = 8443
# The host's restate can read a repository through the proxy (3.1.0.0),
# and capture into one through it (3.2.0.0): kept with its abilities.
REMOTE_ABILITY = "remote_repository"
REMOTE_CAPTURE = "remote_capture"
# Why a host on a target still on NFS is sent nothing (its reason code).
NFS_RETIRED = "nfs_retired"
NFS_REFUSED = "SysManage no longer supports NFS for backups. Use restate-proxy."
PREVIOUS_SUFFIX = ".previous"
# Grants: the current repository is appended to and read; the one before
# Pro+ encryption only read.
CURRENT_OPERATIONS = ["append", "read"]
PREVIOUS_OPERATIONS = ["read"]
MAX_CA_BYTES = 64 * 1024

_HOSTNAME = re.compile(
    r"^(?=.{1,253}\Z)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*\Z"
)
_SHA256 = re.compile(r"^[0-9a-f]{64}\Z")
_CERT = "-----BEGIN CERTIFICATE-----"


class ProxySettingsRefused(ValueError):
    """A transport setting that cannot be used; the message says why."""


def check_host(value: Any) -> str:
    """The proxy's name or address, as hosts will reach it."""
    text = (value or "").strip() if isinstance(value, str) else ""
    try:
        return str(ipaddress.ip_address(text.strip("[]")))
    except ValueError:
        pass
    if not _HOSTNAME.match(text):
        raise ProxySettingsRefused("The proxy address is not a host name or IP address")
    return text.lower()


def _check_port(port: Optional[int]) -> int:
    port = DEFAULT_PORT if port is None else port
    if not isinstance(port, int) or not 1 <= port <= 65535:
        raise ProxySettingsRefused("The proxy port must be between 1 and 65535")
    return port


def _check_pin(pin: Optional[str]) -> Optional[str]:
    pin = (pin or "").strip().lower() or None
    if pin is not None and not _SHA256.match(pin):
        raise ProxySettingsRefused(
            "The pinned key must be a SHA-256 in hex (64 characters)"
        )
    return pin


def _check_ca(ca_pem: Optional[str]) -> Optional[str]:
    ca_pem = (ca_pem or "").strip() or None
    if ca_pem is None:
        return None
    if len(ca_pem) > MAX_CA_BYTES or not ca_pem.startswith(_CERT):
        raise ProxySettingsRefused("The proxy's CA must be a PEM certificate")
    try:
        # UnicodeEncodeError (non-ASCII text) is a ValueError too.
        x509.load_pem_x509_certificate(ca_pem.encode("ascii"))
    except ValueError as error:
        raise ProxySettingsRefused(
            "The proxy's CA must be a PEM certificate"
        ) from error
    return ca_pem + "\n"


def check_settings(
    transport: str,
    host: Optional[str],
    port: Optional[int],
    pin: Optional[str],
    ca_pem: Optional[str],
) -> Dict[str, Any]:
    """The target's transport columns, checked.  restate-proxy is the only
    transport: a switch to NFS is refused (28.10)."""
    if transport == NFS:
        raise ProxySettingsRefused(NFS_REFUSED)
    if transport not in TRANSPORTS:
        raise ProxySettingsRefused("Unknown transport")
    port = _check_port(port)
    pin = _check_pin(pin)
    ca_pem = _check_ca(ca_pem)
    return {"transport": PROXY, "proxy_host": check_host(host), "proxy_port": port,
            "proxy_pin_sha256": pin, "proxy_ca_pem": ca_pem}  # fmt: skip


class ProxyNotSetUp(RuntimeError):
    """A backup job for a target on restate-proxy that has no proxy address
    yet, or for a target still on NFS: nothing may be sent for it."""


def on_proxy(target: Optional[models.BackupTarget]) -> bool:
    """The target's transport is restate-proxy, set up or not."""
    return target is not None and getattr(target, "transport", None) == PROXY


def uses_proxy(target: Optional[models.BackupTarget]) -> bool:
    """On restate-proxy, with the address hosts reach it at."""
    return on_proxy(target) and bool(getattr(target, "proxy_host", None))


def proxy_pending(target: Optional[models.BackupTarget]) -> bool:
    """On restate-proxy, but with no proxy address yet: a provider pool's
    target (27.4) before the tenant has chosen the storage host that runs
    restate-proxy.  Its hosts are sent no job files and no jobs until it
    has one (2026-12-05)."""
    return on_proxy(target) and not getattr(target, "proxy_host", None)


def nfs_retired(target: Optional[models.BackupTarget]) -> bool:
    """A target still on NFS from before SysManage dropped it (28.10): its
    hosts are sent no job files and no jobs until it is switched to
    restate-proxy."""
    return target is not None and not on_proxy(target)


def held(target: Optional[models.BackupTarget]) -> bool:
    """Nothing may be sent for this target: restate-proxy is not set up yet,
    or it is still on NFS."""
    return proxy_pending(target) or nfs_retired(target)


def refuse_pending(target: Optional[models.BackupTarget]) -> None:
    """Raise ProxyNotSetUp for a target nothing may be sent for."""
    if nfs_retired(target):
        raise ProxyNotSetUp(f"backup target {getattr(target, 'id', None)}: "
                            "still on NFS, which SysManage no longer supports")  # fmt: skip
    if proxy_pending(target):
        raise ProxyNotSetUp(f"backup target {getattr(target, 'id', None)}: "
                            "restate-proxy is not set up yet")  # fmt: skip


def adopt_storage_host(
    target: models.BackupTarget, storage: Optional[models.Host]
) -> bool:
    """A target whose proxy is not set up yet takes its storage host's name
    as the proxy address once one is chosen: restate-proxy runs on the
    storage host, and its certificate is issued for that name.  True when
    the target took it; from then on it is a proxy target like any other."""
    if not proxy_pending(target) or storage is None:
        return False
    try:
        target.proxy_host = check_host(storage.fqdn)
    except ProxySettingsRefused:
        return False  # not a usable name: the operator sets the address
    target.proxy_port = target.proxy_port or DEFAULT_PORT
    return True


def base_url(target: models.BackupTarget) -> str:
    host = target.proxy_host
    if ":" in host:  # an IPv6 address
        host = f"[{host}]"
    return f"https://{host}:{target.proxy_port or DEFAULT_PORT}"


def client_name(host: models.Host) -> str:
    return str(host.id)


def abilities(policy: models.BackupPolicy) -> List[str]:
    try:
        found = json.loads(policy.host_abilities or "[]")
    except ValueError:
        return []
    return found if isinstance(found, list) else []


def trust_ca(target: models.BackupTarget) -> Optional[str]:
    """The CA hosts trust the proxy through: the operator's site CA, or the
    SysManage CA once the server has issued the proxy's certificate."""
    # pylint: disable=import-outside-toplevel
    from backend.services import backup_proxy_cert  # noqa: PLC0415

    return target.proxy_ca_pem or backup_proxy_cert.host_ca(target)


def is_sha256(value: Any) -> bool:
    return isinstance(value, str) and bool(_SHA256.match(value))


def trust(target: models.BackupTarget) -> Dict[str, Any]:
    """How a client trusts the target's proxy: a pinned key and / or a CA."""
    return _trust(target)


def _trust(target: models.BackupTarget) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    if target.proxy_pin_sha256:
        out["pin_sha256"] = target.proxy_pin_sha256
    ca = trust_ca(target)
    if ca:
        out["ca"] = ca
    return out


def host_proxy(
    policy: models.BackupPolicy, target: models.BackupTarget, host: models.Host
) -> Dict[str, Any]:
    """``{"proxy": {...}}`` for the host's target, or ``{}`` when it is not
    on a set-up proxy: where it reads and captures its repository, and
    whether the one before Pro+ encryption is there too."""
    if not uses_proxy(target):
        return {}
    url = f"{base_url(target)}/v1/{client_name(host)}"
    out: Dict[str, Any] = {"url": url, **_trust(target), "capture": True}
    if policy.previous_repository_dir:
        out["previous_url"] = url + PREVIOUS_SUFFIX
    if getattr(policy, "proxy_token_sha256_next", None):
        # Only while a rotation is under way: an agent too old to rotate
        # takes no such key (and never reports a next token).
        out["granted"] = storage_granted(policy, host)
    return {"proxy": out}


def _configure_runs(policy: models.BackupPolicy):
    db = object_session(policy)
    if db is None:
        return []
    return (
        db.query(models.BackupRun)
        .filter(
            models.BackupRun.policy_id == policy.id,
            models.BackupRun.action == "configure",
            models.BackupRun.status == "ok",
        )
        .order_by(models.BackupRun.queued_at.desc())
        .limit(20)
        .all()
    )


def _storage_params(run) -> Optional[Dict[str, Any]]:
    """A configure run's parameters when it was the storage host's, else None."""
    try:
        params = json.loads(run.parameters or "{}")
    except ValueError:
        return None
    if not isinstance(params, dict) or params.get("role") != "storage":
        return None
    return params


def _grant_hashes(params: Dict[str, Any], client: str) -> List[str]:
    """The token hashes of ``client``'s grant in a storage configure."""
    grants = ((params.get("target") or {}).get("proxy") or {}).get("grants") or []
    for grant in grants:
        if isinstance(grant, dict) and grant.get("client") == client:
            return [h for h in grant.get("token_sha256") or [] if isinstance(h, str)]
    return []


def storage_granted(policy: models.BackupPolicy, host: models.Host) -> List[str]:
    """The token hashes the storage host's grant for this host holds: those
    of the newest storage configure it acknowledged.  A host switches to its
    next token only once that is in it (token rotation, 2026-11-13)."""
    client = client_name(host)
    for run in _configure_runs(policy):
        params = _storage_params(run)
        if params is not None:
            return _grant_hashes(params, client)
    return []


def release_next(db: Session, policy: Optional[models.BackupPolicy]) -> bool:
    """Once the storage host holds the host's next token and both sides have
    the current job files, send them again so the host learns it may switch.
    True when re-sent.  Only then: the host's switch ends the rotation."""
    if policy is None or not getattr(policy, "proxy_token_sha256_next", None):
        return False
    if (policy.host_acked_version or 0) < policy.config_version or (
        policy.storage_acked_version or 0
    ) < policy.config_version:
        return False
    db.flush()  # the acknowledged run's status, for storage_granted
    host = db.query(models.Host).filter(models.Host.id == policy.host_id).first()
    if host is None or policy.proxy_token_sha256_next not in storage_granted(
        policy, host
    ):
        return False
    policy.config_version += 1
    return True


def _grants(policy: models.BackupPolicy, host: models.Host) -> List[Dict[str, Any]]:
    """This host's grants: the current repository's, and the one before Pro+
    encryption's (named by its directory) -- each once the host has made
    its token."""
    current = [h for h in (policy.proxy_token_sha256, policy.proxy_token_sha256_old,
                           getattr(policy, "proxy_token_sha256_next", None))
               if h]  # fmt: skip
    if not current:
        return []
    client = client_name(host)
    grants: List[Dict[str, Any]] = [
        {"client": client, "token_sha256": current, "operations": CURRENT_OPERATIONS}
    ]
    # pylint: disable-next=import-outside-toplevel
    from backend.services import backup_rekey  # noqa: PLC0415

    rekey_to = backup_rekey.grant_rekey_to(policy)
    if rekey_to:
        # While a rekey onto the post-quantum key is under way (28.18): the
        # proxy lets it replace key packets sealed to these ids, nothing else.
        grants[0]["operations"] = CURRENT_OPERATIONS + ["rekey"]
        grants[0]["rekey_to"] = rekey_to
    if policy.previous_repository_dir and policy.proxy_previous_token_sha256:
        grants.append({
            "client": client + PREVIOUS_SUFFIX,
            "token_sha256": [policy.proxy_previous_token_sha256],
            "operations": PREVIOUS_OPERATIONS,
            "repo_dir": policy.previous_repository_dir,
        })  # fmt: skip
    return grants


def target_clients(db: Session, target: models.BackupTarget) -> List[str]:
    """Every client the target's storage host may keep a grant for: each
    backed-up host there is (a deleted host's policy goes with it), and its
    previous repository's."""
    if not uses_proxy(target):
        return []
    clients = set()
    rows = (
        db.query(models.BackupPolicy, models.Host)
        .join(models.Host, models.Host.id == models.BackupPolicy.host_id)
        .filter(models.BackupPolicy.target_id == target.id)
        .all()
    )
    for policy, host in rows:
        clients.add(client_name(host))
        if policy.previous_repository_dir:
            clients.add(client_name(host) + PREVIOUS_SUFFIX)
    # Off-site copies into this target (27.3): their grants stay too.
    # pylint: disable=import-outside-toplevel
    from backend.services import backup_replicas  # noqa: PLC0415

    clients.update(backup_replicas.target_clients(db, target))
    return sorted(clients)


def sync_clients(db: Session, target: models.BackupTarget) -> bool:
    """Re-send the storage host's grants when the target's clients changed
    since it was last told -- a host joined, left or was deleted -- so a
    grant never outlives its host.  True when they were re-sent."""
    clients = json.dumps(target_clients(db, target))
    if (target.proxy_clients or "[]") == clients:
        return False
    target.proxy_clients = clients
    for policy in (
        db.query(models.BackupPolicy)
        .filter(models.BackupPolicy.target_id == target.id)
        .all()
    ):
        policy.config_version += 1
    for replica in (
        db.query(models.BackupReplica)
        .filter(models.BackupReplica.target_id == target.id)
        .all()
    ):
        replica.config_version += 1
    for move in (
        db.query(models.BackupMove)
        .filter(models.BackupMove.target_id == target.id)
        .all()
    ):
        move.config_version += 1  # a host moving in (backup_moves)
    return True


def _limited_grants(
    policy: models.BackupPolicy, target: models.BackupTarget, host: models.Host
) -> List[Dict[str, Any]]:
    """This host's grants with the target's bandwidth rules (Pro+), when its
    storage host can apply them."""
    # pylint: disable=import-outside-toplevel
    from backend.services import backup_proxy_limits  # noqa: PLC0415

    return backup_proxy_limits.with_rules(
        _grants(policy, host), backup_proxy_limits.grant_rules(policy, target)
    )


def storage_proxy(
    db: Session,
    policy: models.BackupPolicy,
    target: models.BackupTarget,
    host: models.Host,
) -> Dict[str, Any]:
    """``{"proxy": {...}}`` for the storage side of one host's repository,
    the grants its agent writes for this host, and every client the target
    has, so the agent removes the grants it wrote for any other.  Always
    ``export: false``: hosts capture through the proxy and mount nothing."""
    enabled = uses_proxy(target)
    out: Dict[str, Any] = {
        "target_id": str(target.id),
        "enabled": enabled,
        "grants": _limited_grants(policy, target, host) if enabled else [],
        "clients": target_clients(db, target),
        "export": False,
    }
    # pylint: disable=import-outside-toplevel
    from backend.services import backup_proxy_cert  # noqa: PLC0415
    from backend.services import backup_jobs, proxy_post_quantum  # noqa: PLC0415

    if enabled:
        # Its restate-proxy follows "Refuse classical connections" (28.18).
        out.update(
            proxy_post_quantum.storage_block(backup_jobs.storage_abilities(policy))
        )

    cert = backup_proxy_cert.storage_block(target) if enabled else None
    if cert is not None:
        out["cert"] = cert  # only then: an older storage agent takes no such key
    return {"proxy": out}


def store_tokens(policy: Optional[models.BackupPolicy], reply: Any) -> bool:
    """Keep the token hashes the host reported in its configure reply
    (``proxy_tokens``: ``current``, ``previous`` and, while it rotates,
    ``next``).  A new current hash keeps the one it replaces in the grant
    until the host reports the new one again; a next hash is granted beside
    the current one before the host uses it.  True when the storage side
    needs its grants again."""
    tokens = reply.get("proxy_tokens") if isinstance(reply, dict) else None
    if policy is None or not isinstance(tokens, dict):
        return False
    current = tokens.get("current")
    previous = tokens.get("previous")
    current = current if isinstance(current, str) and _SHA256.match(current) else None
    previous = (
        previous if isinstance(previous, str) and _SHA256.match(previous) else None
    )
    nxt = tokens.get("next")
    nxt = (
        nxt if isinstance(nxt, str) and _SHA256.match(nxt) and nxt != current else None
    )
    before = (policy.proxy_token_sha256, policy.proxy_token_sha256_old,
              policy.proxy_previous_token_sha256, policy.proxy_token_sha256_next)  # fmt: skip
    if current != policy.proxy_token_sha256:
        policy.proxy_token_sha256_old = policy.proxy_token_sha256
        policy.proxy_token_sha256 = current
    else:
        policy.proxy_token_sha256_old = None  # the host kept the new token
    policy.proxy_previous_token_sha256 = previous
    policy.proxy_token_sha256_next = nxt
    return before != (policy.proxy_token_sha256, policy.proxy_token_sha256_old,
                      policy.proxy_previous_token_sha256,
                      policy.proxy_token_sha256_next)  # fmt: skip


def target_view(target: models.BackupTarget) -> Dict[str, Any]:
    """The transport, for the Backups page.  A proxy target with no proxy
    address yet is shown as restate-proxy, not set up; one still on NFS as
    ``nfs`` with ``retired`` (switch it to restate-proxy)."""
    if proxy_pending(target):
        return {
            "transport": PROXY,
            "pending": True,
            "proxy_port": target.proxy_port or DEFAULT_PORT,
        }
    if not uses_proxy(target):
        return {"transport": NFS, "retired": True}
    return {
        "transport": PROXY,
        "proxy_host": target.proxy_host,
        "proxy_port": target.proxy_port or DEFAULT_PORT,
        "proxy_pin_sha256": target.proxy_pin_sha256,
        "proxy_ca": bool(target.proxy_ca_pem),
        "url": base_url(target),
        "certificate": _certificate_view(target),
    }


def _certificate_view(target: models.BackupTarget) -> Optional[Dict[str, Any]]:
    # pylint: disable=import-outside-toplevel
    from backend.services import backup_proxy_cert  # noqa: PLC0415

    return backup_proxy_cert.view(target)


def resend_if_down(
    db: Session, policy: Optional[models.BackupPolicy], audit: Any
) -> bool:
    """A storage host's audit (agent start, daily, Request Host Data) saying
    its restate-proxy is not running re-sends its configure: the fix for a
    broken proxy -- an account made, a key given back, a package repaired --
    is installed by a configure, and nothing else sent one.  Saving the
    policy is refused while hosts cannot reach the proxy (air-gap lab,
    2026-11-24).  One configure per audit, never a loop: a configure's own
    reply stores its audit without coming here."""
    if policy is None or not isinstance(audit, list):
        return False
    down = any(
        isinstance(f, dict)
        and f.get("code") == "proxy_running"
        and f.get("level") == "error"
        for f in audit
    )
    if not down:
        return False
    # pylint: disable-next=import-outside-toplevel
    from backend.services import backup_tick  # noqa: PLC0415

    policy.config_version += 1
    backup_tick.configure_now(db)
    return True
