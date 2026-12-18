# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Where nginx sends an agent it refuses for classical key exchange (28.18).

With "Refuse classical connections" on, nginx rewrites an agent request that
arrived over a classical connection to this route (the original query string
dropped, so a token in a WebSocket URL is never passed on or logged), and this
answers it with the same 426 nginx used to send -- after recording who tried
(backend/services/pq_refusals.py), so the admin sees it.

Public, like every agent route.  Only an attempt while the requirement is on
is recorded; a host counts as known only when its host id and token verify;
anything else is kept as a claim with its address.
"""

import json
import os
from typing import Optional

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from backend.security.agent_identity import verified_host_id
from backend.security.client_address import request_client_address
from backend.services import post_quantum, pq_refusals
from backend.utils.verbosity_logger import get_logger

logger = get_logger(__name__)

router = APIRouter()

MESSAGE = "This server requires post-quantum key exchange: upgrade this agent."
MAX_BODY = 64 * 1024


async def _bounded_body(request: Request) -> Optional[bytes]:
    """The body when it is at most MAX_BODY bytes, else None -- read no further
    than that (28.5: this route answers unauthenticated callers, and reading
    the whole body first let one hold the worker's memory)."""
    declared = request.headers.get("content-length")
    if declared and (not declared.isdigit() or int(declared) > MAX_BODY):
        return None
    chunks = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BODY:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


async def _claimed_name(request: Request, headers) -> Optional[str]:
    """The host name the agent gave: its auth header, or registration's body."""
    name = headers.get("x-agent-hostname")
    if name or request.method != "POST":
        return name
    body = await _bounded_body(request)
    if body is None:
        return None
    try:
        data = json.loads(body)
    except ValueError:
        return None
    return data.get("fqdn") or data.get("hostname") if isinstance(data, dict) else None


def _record(request: Request, name, path_tried) -> None:
    headers = request.headers
    claim = headers.get("x-host-id")
    host_id = verified_host_id(claim, headers.get("x-host-token")) if claim else None
    entry = pq_refusals.record(
        request_client_address(request),
        path_tried,
        str(host_id) if host_id else claim,
        name,
        verified=bool(host_id),
    )
    logger.warning(
        "Refused a classical connection from %s (%s, %s)",
        entry.get("address"),
        entry.get("name") or "no name given",
        "known host" if host_id else "not a verified host",
    )


# nosemgrep: sysmanage-route-without-auth -- nginx refusal target, answers 426 only
@router.api_route(
    "/agent/pq-refused",
    methods=["GET", "POST", "PUT", "DELETE"],
    include_in_schema=False,  # nginx rewrite target; one id per method otherwise
)
async def agent_pq_refused(request: Request) -> JSONResponse:
    """Record a classical agent connection nginx refused, and refuse it."""
    if os.path.exists(post_quantum.flag_path()):  # what nginx reads
        name = await _claimed_name(request, request.headers)
        path_tried = request.query_params.get("path")
        try:
            await run_in_threadpool(_record, request, name, path_tried)
        except OSError as error:  # never turn a refusal into a 500
            logger.error("Could not record a refused connection: %s", error)
    return JSONResponse(
        status_code=426,
        content={"detail": {"code": "pq_key_exchange_required", "message": MESSAGE}},
    )
