# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""What a backed-up host's configure reply says about its restate (Phase 24,
25.9): the quiesce hooks it finds present, what it can do beyond the 2.0
contract, and its network shares -- stored on the policy, and the server's
own capture job re-sent when they change it.  With restate-proxy (25.5): the
hashes of the proxy tokens the host made for itself -- a change re-sends both
sides' jobs."""

import json
import re
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from backend.persistence import models
from backend.services import backup_jobs as jobs
from backend.services import backup_network_mounts as network_mounts
from backend.services import backup_proxy as proxy
from backend.services import backup_server_paths as server_paths
from backend.services import backup_tick

_HOOK_NAME = re.compile(r"^[a-z0-9_-]{1,32}\Z")


def store_hooks(policy: Optional[models.BackupPolicy], hooks: Any) -> None:
    """The quiesce hooks the host's restate finds present (older agents and
    restates send none: the dialog then takes names as typed)."""
    if policy is not None and isinstance(hooks, list):
        names = sorted({h for h in hooks if isinstance(h, str) and _HOOK_NAME.match(h)})
        policy.available_hooks = json.dumps(names[:64])


_ABILITIES = (
    "list",
    "status",
    "cache",
    "decrypt",
    "verify",
    "diff",
    "packages",
    "hook_option",
    proxy.REMOTE_ABILITY,
    proxy.REMOTE_CAPTURE,
    # Restores and browses its off-site copy through that target's proxy
    # (27.3); the server then sends ``offsite`` in the host's configure.
    "offsite_read",
    # Whether a restore reinstalls this host's packages (``reinstall``) or
    # restate only lists them (``package_list``), from restate's own
    # ``restore_package_managers`` (2026-11-30): the coverage shown.
    "reinstall",
    "package_list",
    # restate 5.1+ seals to (and reads with) post-quantum keys, and this
    # agent takes them: the Pro+ engine makes ML-KEM keys only then.
    "post_quantum_keys",
    # restate 5.4 checks both of a dual-signed snapshot's signatures: the
    # signer's post-quantum public key is sent then (28.18).
    "dual_signatures",
    # ...and this agent stores that key (agent 3.16.1.52): sent only then.
    "trusted_pq_file",
    # restate 5.5 rekeys through the proxy and signs again what it rewrites:
    # the move onto the post-quantum key may be offered (backup_rekey).
    "rekey",
    # restate 6.0.0.15 ``rekey --rewrap``: files sealed to another
    # post-quantum key move too (a tenant's own key in place, 28.5).
    "rekey_rewrap",
)
# Abilities whose arrival changes what the host's configure holds.
_RESEND = ("offsite_read", "dual_signatures", "trusted_pq_file")


def store_abilities(policy: Optional[models.BackupPolicy], found: Any) -> None:
    """Browse / what changed / write cache: what the host's restate offers.
    An agent that newly reads off-site copies gets their addresses next, and
    one that newly checks both signatures the signer's post-quantum key."""
    if policy is not None and isinstance(found, list):
        could = set(jobs.abilities(policy)) & set(_RESEND)
        policy.host_abilities = json.dumps(sorted(set(found) & set(_ABILITIES)))
        if (set(jobs.abilities(policy)) & set(_RESEND)) - could:
            policy.config_version += 1


def store_refused(db: Session, run: models.BackupRun, message: Any) -> None:
    """A REFUSED host configure's abilities (2026-11-24): its agent says what
    its restate can do even when it refuses, and they are kept.  (Its job
    files no longer depend on them: every host captures through the proxy
    since 28.10.)"""
    reply = message.get("result") if isinstance(message, dict) else None
    if run.action != jobs.CONFIGURE or not isinstance(reply, dict):
        return
    try:
        parameters = json.loads(run.parameters or "{}")
    except ValueError:
        return
    if not isinstance(parameters, dict) or parameters.get("role") not in (
        "host",
        jobs.SELF_ROLE,
    ):
        return
    policy = (
        db.query(models.BackupPolicy)
        .filter(models.BackupPolicy.id == run.policy_id)
        .first()
    )
    if policy is None:
        return
    store_abilities(policy, reply.get("abilities"))


def store(
    db: Session, policy: Optional[models.BackupPolicy], reply: Dict[str, Any]
) -> None:
    """The host side's hooks, abilities and network shares.  When they change
    the server's own capture job -- the ``openbao`` hook found, an agent that
    takes ``hook_option`` -- its job files are re-sent now: the first
    configure could not know them (25.9)."""
    before = jobs.capture_hooks(policy) if policy is not None else None
    store_hooks(policy, reply.get("hooks"))
    store_abilities(policy, reply.get("abilities"))
    network_mounts.store_configured(policy, reply.get("network_mounts"))
    tokens_changed = proxy.store_tokens(policy, reply)
    # pylint: disable-next=import-outside-toplevel
    from backend.services import backup_replicas  # noqa: PLC0415

    if backup_replicas.store_read_tokens(db, policy, reply):
        backup_tick.configure_now(db)  # the off-site grant takes the token
    if policy is None:
        return
    if (
        server_paths.server_policy(policy) and jobs.capture_hooks(policy) != before
    ) or tokens_changed:
        policy.config_version += 1
        backup_tick.configure_now(db)
