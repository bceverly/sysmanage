# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""HTTP polling inside the post-quantum seal (backend/security/pq_poll.py).

``GET /api/agent/pq-poll-key`` publishes the current poll key, signed by the
server's ML-DSA-87 identity key -- the key agents pin.  It needs no login:
the document is public and its signature is what the agent trusts.

``POST /api/agent/poll-sealed`` takes one sealed poll and answers it sealed.
Inside the seal the agent sends what a plain poll sends in headers and body
(connection token, host token, the poll), so a TLS breaker sees neither the
messages nor the credentials.  Once opened, the poll goes through exactly the
same checks and queue work as a plain one (agent_poll.serve_poll).

``POST /api/agent/sealed`` does the same for the agent REST calls that
carry or return secrets -- registration (the host token), the connection
token (/api/agent/auth), a backup run's keys, cloud passwords and credentials --
dispatching an opened call to the very handler its plain path reaches, from a
fixed list (SEALED_ROUTES), and sealing that handler's status and body.

Errors are answered in the clear (there may be no shared key to seal them
with) and say nothing the attacker did not send: 409 ``pq_poll_key_stale``
(fetch the key again), 400 ``pq_poll_rejected`` (not authentic or too old),
404 when this server cannot seal polls at all.
"""

from __future__ import annotations

import json
from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy.orm import Session

from backend.api import (
    agent,
    agent_backup_key,
    agent_cloud_backup,
    agent_helper_rebind,
    agent_offsite,
    agent_package_vouch,
    host,
)
from backend.api.agent_poll import SEALED_CALL, PollRequest, serve_poll
from backend.persistence.db import get_db
from backend.security import agent_pq_auth, command_keys, poll_keys, pq_channel, pq_poll
from backend.utils.log_sanitize import scrub
from backend.utils.verbosity_logger import get_logger
from backend.websocket import pq_link

logger = get_logger(__name__)

router = APIRouter()


def _not_offered() -> HTTPException:
    return HTTPException(
        status_code=404,
        detail={
            "code": "pq_poll_unavailable",
            "message": "this server cannot seal polls (no ML-KEM / ML-DSA, or "
            "no identity key)",
        },
    )


def features() -> Dict[str, Any]:
    """What this server takes sealed, signed into the poll-key document.  An
    agent newer than its server reads the document's absence of this to know
    the server is older, without trusting anything unsigned (2026-12-11)."""
    return {
        "sealed": sorted(SEALED_ROUTES),
        "token_in_channel": pq_link.TOKEN_IN_CHANNEL_VERSION,
    }


# nosemgrep: sysmanage-route-without-auth -- publishes the signed public poll key
@router.get("/agent/pq-poll-key")
def pq_poll_key() -> Dict[str, Any]:
    """The signed poll-key document (pq_poll.publication)."""
    key = pq_link.signing_key()
    if key is None or not pq_channel.supported():
        raise _not_offered()
    try:
        document = poll_keys.publish(key, features())[0]
    except pq_channel.ChannelError as error:
        raise HTTPException(
            status_code=503, detail={"code": "pq_poll_busy", "message": str(error)}
        ) from error
    # The command-signing keys, signed by the same identity key (28.4).
    try:
        document["command_keys"] = command_keys.announcement(key)
    except OSError as error:
        logger.error("Could not publish the command-signing keys: %s", error)
    return document


def _rejected(request: Request, error: pq_channel.ChannelError) -> HTTPException:
    client = request.client.host if request.client else "unknown"
    if isinstance(error, pq_poll.StaleKey):
        return HTTPException(
            status_code=409,
            detail={"code": "pq_poll_key_stale", "message": str(error)},
        )
    # Loud: a sealed poll that fails to open is either a clock problem on the
    # agent or someone altering traffic.
    logger.warning("Sealed poll rejected from %s: %s", scrub(client), scrub(str(error)))
    return HTTPException(
        status_code=400, detail={"code": "pq_poll_rejected", "message": str(error)}
    )


# nosemgrep: sysmanage-route-without-auth -- sealed; serve_poll checks agent tokens
@router.post("/agent/poll-sealed")
def agent_poll_sealed(
    request: Request,
    envelope: Dict[str, Any] = Body(...),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Open a sealed poll, serve it as a plain one, seal the answer."""
    if pq_link.signing_key() is None or not pq_channel.supported():
        raise _not_offered()
    try:
        text, reply = pq_poll.open_request(poll_keys.keys(), envelope)
        inner = json.loads(text)
        payload = PollRequest(**inner["poll"])
    except pq_channel.ChannelError as error:
        raise _rejected(request, error) from error
    except (ValueError, KeyError, TypeError, ValidationError) as error:
        # Authentic but malformed: a bug in the agent, not an attack.
        raise HTTPException(
            status_code=422,
            detail={"code": "pq_poll_malformed", "message": "malformed sealed poll"},
        ) from error
    response = serve_poll(
        request,
        payload,
        inner.get("authorization"),
        inner.get("host_token"),
        db,
    )
    return reply.seal(response.model_dump_json())


def _credentialed(handler, model):
    """A handler that takes the agent's credentials and a JSON body."""

    def run(request, inner, db):
        return handler(
            request=request,
            payload=model(**inner["body"]),
            authorization=inner.get("authorization"),
            x_host_token=inner.get("host_token"),
            db=db,
        )

    return run


def _auth(request, inner, _db):
    """/api/agent/auth: what the plain call sends as headers travels inside."""
    headers = inner.get("headers") or {}
    # With the agent's proof of its own ML-DSA key (28.4).
    return agent_pq_auth.issue(agent.issue_connection_token, request, headers)


def _register(request, inner, _db):
    """/api/host/register: no credentials yet; the reply holds the host token.
    The client certificate nginx forwarded names a renamed host (25.10)."""
    return host.register_host(
        host.HostRegistration(**inner["body"]),
        client_cert=request.headers.get("x-ssl-client-cert"),
        # The failed-credential limit counts per client address (28.4).
        request=request,
    )


# The agent REST calls that may travel sealed: path -> runner.  Only these;
# the path inside a sealed call cannot reach anything else.
SEALED_ROUTES = {
    "/api/agent/auth": _auth,
    "/api/host/register": _register,
    "/api/agent/backup-key": _credentialed(
        agent_backup_key.agent_backup_key, agent_backup_key.KeyRequest
    ),
    "/api/agent/cloud-backup-secret": _credentialed(
        agent_cloud_backup.agent_cloud_backup_secret, agent_cloud_backup.SecretRequest
    ),
    "/api/agent/cloud-backup-code": _credentialed(
        agent_cloud_backup.agent_cloud_backup_code, agent_cloud_backup.RunRequest
    ),
    "/api/agent/offsite-cloud-secret": _credentialed(
        agent_offsite.agent_offsite_cloud_secret, agent_cloud_backup.RunRequest
    ),
    "/api/agent/package-hashes": _credentialed(
        agent_package_vouch.agent_package_hashes, agent_package_vouch.HashRequest
    ),
    "/api/agent/helper-rebind": _credentialed(
        agent_helper_rebind.agent_helper_rebind, agent_helper_rebind.RebindRequest
    ),
}


def _dispatch(request: Request, inner: Dict[str, Any], db: Session):
    """``(status, body)`` of the handler an opened sealed call names."""
    token = SEALED_CALL.set(True)
    try:
        response = SEALED_ROUTES[inner["path"]](request, inner, db)
    except HTTPException as error:
        return error.status_code, {"detail": error.detail}
    except ValidationError as error:
        # The body inside the seal failed its model, as a plain call's would.
        return 422, {"detail": json.loads(error.json(include_url=False))}
    finally:
        SEALED_CALL.reset(token)
    if isinstance(response, JSONResponse):
        return response.status_code, json.loads(bytes(response.body))
    # As FastAPI would encode it for the plain call (UUIDs, datetimes, models).
    return 200, jsonable_encoder(response)


# nosemgrep: sysmanage-route-without-auth -- sealed; only SEALED_ROUTES, each checks
@router.post("/agent/sealed")
def agent_sealed_call(
    request: Request,
    envelope: Dict[str, Any] = Body(...),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Open a sealed agent REST call, run its handler, seal the outcome."""
    if pq_link.signing_key() is None or not pq_channel.supported():
        raise _not_offered()
    try:
        text, reply = pq_poll.open_request(poll_keys.keys(), envelope)
        inner = json.loads(text)
        if inner.get("path") not in SEALED_ROUTES:
            raise KeyError(inner.get("path"))
        status, body = _dispatch(request, inner, db)
    except pq_channel.ChannelError as error:
        raise _rejected(request, error) from error
    except (ValueError, KeyError, TypeError, ValidationError) as error:
        raise HTTPException(
            status_code=422,
            detail={"code": "pq_sealed_malformed", "message": "malformed sealed call"},
        ) from error
    return reply.seal(json.dumps({"status": status, "body": body}))
