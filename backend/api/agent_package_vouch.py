# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""``POST /api/agent/package-hashes`` -- a host asks for the server's signed
word on the SHA-256 of a package it is about to install as root (ROADMAP
28.3, Bryan's decision 2026-12-18).

The agent authenticates exactly as it does for ``/api/agent/poll``: its
connection token, and its host token in ``X-Host-Token``.  The hash comes
from the package's publisher (``services/package_vouch``), never from the
agent, and only for the newest release.  The answer is a ``package_hashes``
command signed for this host with the command-signing keys; the root helper
installs the file only when that signature and the hash of its own copy of
the file both check.
"""

from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.api.agent_poll import (
    _authenticated_host_id,
    _host_session,
    _verify_host,
    refuse_plain_if_required,
)
from backend.persistence.db import get_db
from backend.security import command_keys
from backend.services import package_vouch
from backend.utils.verbosity_logger import get_logger

logger = get_logger(__name__)

router = APIRouter()


class HashRequest(BaseModel):
    host_id: str = Field(min_length=1, max_length=64)
    kind: Literal["restate", "agent"]
    names: List[str] = Field(min_length=1, max_length=package_vouch.MAX_NAMES)
    channel: Optional[str] = Field(default=None, max_length=64)


# Agent route: the connection token (_authenticated_host_id) and the host's
# own token (_verify_host) authenticate it; no user login exists here.
# nosemgrep: sysmanage-route-without-auth -- agent tokens checked in the handler
@router.post("/agent/package-hashes")
def agent_package_hashes(
    request: Request,
    payload: HashRequest,
    authorization: Optional[str] = Header(default=None),
    x_host_token: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
) -> JSONResponse:
    """The signed checksums (SHA-512 and / or SHA-256) of these published
    package files, for this host."""
    refuse_plain_if_required()  # sealed by agent_poll_sealed.py
    host_id = _authenticated_host_id(request, payload, authorization)
    host_db = _host_session(host_id, db)
    try:
        _verify_host(host_db, host_id, x_host_token, request)
    finally:
        if host_db is not db:
            host_db.close()
    try:
        version, sums = package_vouch.vouched(
            payload.kind, payload.names, payload.channel
        )
    except package_vouch.VouchRefused as refused:
        logger.warning("No package hash for host %s: %s", host_id, refused.code)
        raise HTTPException(
            status_code=refused.status, detail=refused.code
        ) from refused
    signed = command_keys.sign_envelope(
        package_vouch.envelope(payload.kind, version, sums), host_id
    )
    if "signature" not in signed:
        # The helper installs nothing unsigned: say so rather than send it.
        raise HTTPException(status_code=503, detail="cannot_sign")
    logger.info(
        "Vouched for %s %s package(s) for host %s", payload.kind, version, host_id
    )
    return JSONResponse({"envelope": signed}, headers={"Cache-Control": "no-store"})
