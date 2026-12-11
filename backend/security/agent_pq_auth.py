# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""An agent's proof of its own ML-DSA key when it asks for a connection token
(ROADMAP 28.4 / 28.23; the agent half is src/security/agent_pq_key.py).

A host token is a classical shared secret: a copy of it was enough to get
connection tokens as that host.  Agents now also hold an ML-DSA-87 key and
sign ``signed_command.auth_proof_bytes`` (their host id and the time) with
each /agent/auth request, sealed inside the post-quantum seal where the
server offers it.

* A host with no key on record yet: the first valid proof that comes WITH
  its host token records the key (``host.agent_pq_key``).  Existing hosts
  enroll that way on their next connection; agents too old to send a proof
  keep working as before.
* A host with a key on record: no connection token without a valid, fresh
  proof from that key -- the host token alone is refused (403).  There is no
  way back short of an administrator clearing the key
  (``python -m backend.security.agent_pq_auth --forget <host id>``), for a
  host that really lost its key file.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import sys
import time
import uuid
from typing import Any, Mapping, Optional

from cryptography.exceptions import InvalidSignature
from fastapi.responses import JSONResponse

from backend.i18n import _
from backend.persistence.models import Host
from backend.security import pq_channel, signed_command
from backend.security.agent_identity import verified_host_id
from backend.utils.verbosity_logger import get_logger

logger = get_logger("backend.security.agent_pq_auth")

HEADER_KEY = "x-agent-pq-key"
HEADER_PROOF = "x-agent-pq-proof"
HEADER_TIME = "x-agent-pq-time"
_MLDSA_PK = 2592
_MLDSA_SIG = 4627


def _session_for(host_id: str):
    from sqlalchemy.orm import sessionmaker  # pylint: disable=import-outside-toplevel

    from backend.persistence.db import (  # pylint: disable=import-outside-toplevel
        get_engine,
    )
    from backend.persistence.partitions import (  # pylint: disable=import-outside-toplevel
        tenant_engine_for_host,
    )

    return sessionmaker(bind=tenant_engine_for_host(host_id) or get_engine())()


def _decode(value: Any, length: int) -> Optional[bytes]:
    if not isinstance(value, str):
        return None
    try:
        raw = base64.b64decode(value.encode("ascii"), validate=True)
    except (binascii.Error, UnicodeEncodeError):
        return None
    return raw if len(raw) == length else None


def proof_is_valid(
    public: bytes, headers: Mapping[str, Any], host_id: str, now: int
) -> bool:
    """Whether ``headers`` carry a fresh proof by ``public`` for ``host_id``."""
    found = pq_channel.modules()
    signature = _decode(headers.get(HEADER_PROOF), _MLDSA_SIG)
    try:
        timestamp = int(str(headers.get(HEADER_TIME)))
    except ValueError:
        return False
    if found is None or signature is None:
        return False
    if abs(now - timestamp) > signed_command.MAX_AUTH_SKEW_SECONDS:
        return False
    try:
        found[1].MLDSA87PublicKey.from_public_bytes(public).verify(
            signature, signed_command.auth_proof_bytes(host_id, timestamp)
        )
    except (InvalidSignature, ValueError):
        return False
    return True


def _refused(code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=403, content={"detail": {"code": code, "message": message}}
    )


def check(
    headers: Mapping[str, Any], now: Optional[int] = None, enroll: bool = True
) -> Optional[JSONResponse]:
    """None when the request may have a connection token; else the refusal.

    Records the key of a host that has none yet (see the module doc) unless
    ``enroll`` is False: a plain request while the channel is required (the
    upgrade lane) never enrolls one -- a middleman could offer its own."""
    host_id = verified_host_id(headers.get("x-host-id"), headers.get("x-host-token"))
    if host_id is None:
        return None  # not a verified host: the existing rules apply
    current = int(time.time()) if now is None else now
    with _session_for(host_id) as session:
        host = session.query(Host).filter(Host.id == uuid.UUID(host_id)).first()
        if host is None:
            return None
        stored = _decode(host.agent_pq_key, _MLDSA_PK) if host.agent_pq_key else None
        if host.agent_pq_key:
            if stored is not None and proof_is_valid(stored, headers, host_id, current):
                return None
            logger.warning(
                "Refused host %s at /agent/auth: no valid proof from its "
                "post-quantum identity key",
                host_id,
            )
            return _refused(
                "agent_pq_proof_required",
                _(
                    "This host must prove it holds its post-quantum identity key; "
                    "its host token alone is not enough."
                ),
            )
        offered = _decode(headers.get(HEADER_KEY), _MLDSA_PK) if enroll else None
        if offered is not None and proof_is_valid(offered, headers, host_id, current):
            host.agent_pq_key = headers.get(HEADER_KEY)
            session.commit()
            logger.info("Recorded the post-quantum identity key of host %s", host_id)
    return None


def issue(issue_fn, request, headers: Mapping[str, Any], enroll: bool = True):
    """``issue_fn``'s connection token answer, after the proof check."""
    refusal = check(headers, enroll=enroll)
    if refusal is not None:
        return refusal
    return issue_fn(
        request,
        headers.get("x-agent-hostname"),
        headers.get("x-host-id"),
        headers.get("x-host-token"),
    )


def forget(host_id: str) -> bool:
    """Clear a host's recorded key (it lost its key file).  True if it had one."""
    host_uuid = uuid.UUID(str(host_id))
    with _session_for(str(host_uuid)) as session:
        host = session.query(Host).filter(Host.id == host_uuid).first()
        if host is None or not host.agent_pq_key:
            return False
        host.agent_pq_key = None
        session.commit()
    logger.warning("Cleared the post-quantum identity key of host %s", host_uuid)
    return True


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description=_("Forget the post-quantum identity key a host enrolled.")
    )
    parser.add_argument(
        "--forget",
        metavar="HOST_ID",
        required=True,
        help=_(
            "the host that lost its key: it enrolls a new one when it next connects"
        ),
    )
    args = parser.parse_args(argv)
    if forget(args.forget):
        print(_("Cleared. The host enrolls its new key when it next connects."))
        return 0
    print(_("That host has no post-quantum identity key on record."), file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())


def issue_plain(issue_fn, request):
    """``issue`` for a plain (unsealed) /agent/auth.  With the channel
    required it serves only the upgrade lane, and enrolls no key there."""
    # pylint: disable-next=import-outside-toplevel
    from backend.websocket import pq_link

    return issue(issue_fn, request, request.headers, enroll=not pq_link.required())
