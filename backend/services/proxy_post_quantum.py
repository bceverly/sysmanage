# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""restate-proxy follows "Refuse classical connections" (ROADMAP 28.18).

restate 5.3.0.0 gave restate-proxy a setting, ``post_quantum_tls = prefer |
require`` in ``/etc/restate/proxy.conf``, read again within seconds of a
change.  While the installation refuses classical connections, every storage
host whose proxy can take the setting is sent ``require``; otherwise
``prefer``.  The storage agent reports the ``proxy_post_quantum`` storage
ability only when both it and its restate-proxy understand the key, so an
older agent (whose configure refuses unknown keys) is never sent it.

Which hosts would be cut off is known before the setting is turned on: a
restate older than 5.3.0.3 reaches the proxy through curl, which offers no
post-quantum group on several systems (Windows' Schannel never does), so a
host whose target is on a proxy counts as not ready until its restate is
5.3.0.3 or later -- or until it reports a version at all.  5.3.0.3, not
5.3.0.0: the first release on every channel (the Launchpad PPA); 5.3.0.1-.3
changed no interface (restate session, 2026-12-10).
"""

import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from backend.persistence import models

logger = logging.getLogger(__name__)

ABILITY = "proxy_post_quantum"
MIN_RESTATE = (5, 3, 0, 3)
_VERSION = re.compile(r"^(\d+)\.(\d+)(?:\.(\d+))?(?:\.(\d+))?")


def restate_version(text: Any) -> Optional[Tuple[int, int, int, int]]:
    """``(major, minor, patch, build)`` from a reported version, or None."""
    match = _VERSION.match(text) if isinstance(text, str) else None
    if not match:
        return None
    return tuple(int(part or 0) for part in match.groups())  # type: ignore[return-value]


def client_ready(version: Any) -> bool:
    """A restate that offers post-quantum key exchange to its proxy."""
    parsed = restate_version(version)
    return parsed is not None and parsed >= MIN_RESTATE


def mode() -> str:
    """What every capable restate-proxy is told: follows the setting."""
    # pylint: disable-next=import-outside-toplevel
    from backend.services import post_quantum

    return "require" if post_quantum.required() else "prefer"


def storage_block(abilities: Optional[List[str]]) -> Dict[str, str]:
    """``{"post_quantum_tls": mode}`` for a storage host whose reported
    ``abilities`` include it, else nothing (an older storage agent refuses a
    key it does not know)."""
    if ABILITY not in (abilities or ()):
        return {}
    return {"post_quantum_tls": mode()}


def _proxy_policies(session: Session):
    """``(policy, target, host)`` for every host whose target is on a proxy:
    each holds a grant there, so captures or restores through it."""
    # pylint: disable-next=import-outside-toplevel
    from backend.services import backup_proxy

    rows = (
        session.query(models.BackupPolicy, models.BackupTarget, models.Host)
        .join(
            models.BackupTarget, models.BackupTarget.id == models.BackupPolicy.target_id
        )
        .join(models.Host, models.Host.id == models.BackupPolicy.host_id)
        .all()
    )
    for policy, target, host in rows:
        if backup_proxy.uses_proxy(target):
            yield policy, target, host


def classical_clients(session: Session, tenant_id: Any = None) -> List[Dict]:
    """Hosts whose restate would be refused by a proxy that requires
    post-quantum key exchange: listed before the setting is turned on."""
    rows: Dict[str, Dict] = {}
    for _policy, _target, host in _proxy_policies(session):
        version = getattr(host, "restate_version", None)
        if client_ready(version):
            continue
        rows[str(host.id)] = {
            "id": str(host.id),
            "fqdn": host.fqdn,
            "restate_version": version,
            "tenant_id": str(tenant_id) if tenant_id else None,
        }
    return sorted(rows.values(), key=lambda row: row["fqdn"] or "")


def resend(session: Session) -> int:
    """Re-configure every storage host that takes the setting, so a change
    reaches its proxy on the next scheduler tick.  Returns how many."""
    # pylint: disable-next=import-outside-toplevel
    from backend.services import backup_jobs

    bumped = 0
    seen = set()
    for policy, _target, _host in _proxy_policies(session):
        if policy.id in seen or ABILITY not in backup_jobs.storage_abilities(policy):
            continue
        seen.add(policy.id)
        policy.config_version += 1
        bumped += 1
    session.commit()
    return bumped


def resend_everywhere() -> int:
    """:func:`resend` in every host-bearing database (each tenant's too)."""
    # pylint: disable-next=import-outside-toplevel
    from backend.services.post_quantum import iter_host_databases

    total = 0
    for label, _, session in iter_host_databases():
        try:
            total += resend(session)
        except Exception:  # pylint: disable=broad-except
            session.rollback()
            logger.exception("restate-proxy setting not re-sent in %s", label)
        finally:
            session.close()
    return total
