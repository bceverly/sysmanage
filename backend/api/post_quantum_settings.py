# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Post-quantum key exchange: where the fleet stands, and the switch (28.18).

``GET  /api/security/post-quantum``          -- the banner and settings card.
``POST /api/security/post-quantum/require``  -- refuse classical connections.
``POST /api/security/post-quantum/require-channel`` / ``allow-channel`` --
refuse agents without the post-quantum channel (28.23), or accept them again.
``POST /api/security/post-quantum/allow``    -- allow them again.

Installation-wide: one nginx serves every tenant.  Changing it takes an
administrator.  Turning the requirement on is refused

- by nginx itself, from a browser whose own connection is classical (the
  package-written include gates ``/require``), so an admin cannot lock
  themselves out -- ``/allow`` is never gated;
- here, while this server runs in FIPS mode: its validated TLS library has
  no ML-KEM yet, so the two cannot both be on -- unless sysmanage.yaml sets
  ``security.post_quantum_in_fips`` (the operator's call, warned about);
- here, until a host has connected post-quantum (proof that this server's
  nginx can) or when this server's nginx is known not to;
- here, while hosts are not ready, unless ``force``: they are then listed on
  the settings page, because once refused they look merely "down".
"""

import os
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import sessionmaker

from backend.api.user import _is_administrator
from backend.auth.auth_bearer import JWTBearer, get_current_user
from backend.i18n import _
from backend.persistence import db as db_module
from backend.services import post_quantum, pq_refusals, server_certificate
from backend.utils.verbosity_logger import get_logger

logger = get_logger("backend.api.post_quantum_settings")

router = APIRouter()


class HostRef(BaseModel):
    id: str
    fqdn: Optional[str] = None
    tls_status: str
    tls_group: Optional[str] = None
    tls_library: Optional[str] = None
    tenant_id: Optional[str] = None
    fips: bool = False
    pq_channel: Optional[str] = None


class RestateRef(BaseModel):
    """A host whose restate a proxy requiring post-quantum would refuse."""

    id: str
    fqdn: Optional[str] = None
    restate_version: Optional[str] = None
    tenant_id: Optional[str] = None


class FleetCounts(BaseModel):
    post_quantum: int
    classical: int
    unknown: int
    fips: int = 0
    not_ready: List[HostRef]
    channel_authenticated: int = 0
    channel_none: int = 0
    channel_unknown: int = 0
    channel_not_ready: List[HostRef] = []
    restate_classical: int = 0
    restate_not_ready: List[RestateRef] = []


class Refusal(BaseModel):
    """A classical agent connection refused while the requirement is on."""

    host_id: Optional[str] = None
    verified: bool = False
    name: Optional[str] = None
    address: Optional[str] = None
    path: Optional[str] = None
    first_seen: Optional[str] = None
    last_seen: Optional[str] = None
    count: int = 0


class ChannelStatus(BaseModel):
    offered: bool = False
    required: bool = False
    key_sha256: Optional[str] = None


class PostQuantumStatus(BaseModel):
    required: bool
    hosts: FleetCounts
    server_tls_library: Optional[str] = None
    server_capable: Optional[bool] = None
    server_fips: bool = False
    server_fips_override: bool = False
    left_out: List[HostRef]
    channel: Optional[ChannelStatus] = None
    can_change: bool
    # sysmanage.yaml security.post_quantum_banner; there is no UI switch.
    banner: bool = True
    refused: List[Refusal] = []
    server_fqdn: Optional[str] = None
    # The server's own TLS certificate and the banner about it (28.29).
    server_certificate: Optional[Dict[str, Any]] = None


class RequireRequest(BaseModel):
    force: bool = False


def _admin(user: str) -> bool:
    with sessionmaker(bind=db_module.get_engine())() as session:
        return _is_administrator(session, user)


def _status(user: str) -> PostQuantumStatus:
    return PostQuantumStatus(**post_quantum.summary(), can_change=_admin(user))


def _refuse(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(
        status_code=status, detail={"code": code, "message": message, **extra}
    )


def _require_admin(user: str) -> None:
    if not _admin(user):
        raise _refuse(
            403,
            "admin_required",
            _(
                "Only an administrator can change how SysManage treats classical connections."
            ),
        )


def _apply(on: bool, user: str, left_out=None) -> None:
    try:
        post_quantum.set_required(on, left_out)
    except OSError as error:
        logger.error(
            "Post-quantum: could not write %s: %s", post_quantum.flag_path(), error
        )
        raise _refuse(
            500,
            "flag_not_written",
            _(
                "SysManage could not write %s, so nginx cannot enforce the setting. Check that the SysManage service can write to that directory."
            )
            % post_quantum.flag_path(),
        ) from error
    logger.info(
        "Post-quantum key exchange %s by %s", "required" if on else "allowed", user
    )


@router.get("/security/post-quantum", dependencies=[Depends(JWTBearer())])
def get_post_quantum(user: str = Depends(get_current_user)) -> PostQuantumStatus:
    """Where the fleet stands, and whether classical connections are refused."""
    return _status(user)


@router.post("/security/post-quantum/require", dependencies=[Depends(JWTBearer())])
def require_post_quantum(
    payload: RequireRequest, user: str = Depends(get_current_user)
) -> PostQuantumStatus:
    """Refuse classical connections from now on."""
    _require_admin(user)
    summary = post_quantum.summary()
    if summary["server_fips"] and not summary.get("server_fips_override"):
        raise _refuse(
            409,
            "server_fips",
            _(
                "This server runs in FIPS mode. Its validated TLS library has no post-quantum key exchange yet, so connections to it stay classical and post-quantum cannot be required. FIPS mode and post-quantum key exchange cannot both be on until validated modules include ML-KEM."
            )
            + " "
            + _(
                "To allow it anyway, set security.post_quantum_in_fips: true in sysmanage.yaml and restart SysManage. Connections that use post-quantum key exchange are then outside the FIPS boundary."
            ),
        )
    if summary["server_fips"]:
        logger.warning(
            "Post-quantum required on a FIPS server by %s "
            "(security.post_quantum_in_fips is set)",
            user,
        )
    if summary["server_capable"] is False:
        raise _refuse(
            409,
            "server_not_capable",
            _(
                "This server's nginx uses %s, which cannot offer post-quantum key exchange. Upgrade the server's operating system or nginx to one with OpenSSL 3.5 or later (or LibreSSL 4.3 or later) first."
            )
            % summary["server_tls_library"],
        )
    hosts = summary["hosts"]
    if not hosts["post_quantum"]:
        raise _refuse(
            409,
            "no_post_quantum_host",
            _(
                "No host has connected with post-quantum key exchange yet, so SysManage cannot tell that this server offers it. Upgrade an agent and wait for it to report first."
            ),
        )
    waiting = hosts["classical"] + hosts["unknown"]
    restate = hosts.get("restate_classical", 0)
    if (waiting or restate) and not payload.force:
        reasons = []
        if waiting:
            reasons.append(
                _(
                    "%d host(s) still connect with classical key exchange or do not report it. Refusing classical connections now cuts them off until their agents are upgraded by hand."
                )
                % waiting
            )
        if restate:
            reasons.append(
                _(
                    "%d host(s) back up through restate-proxy with a restate older than 5.3.0.3, which offers no post-quantum key exchange. Their backups stop until restate is upgraded."
                )
                % restate
            )
        raise _refuse(
            409,
            "hosts_not_ready",
            " ".join(reasons),
            count=waiting + restate,
        )
    _apply(True, user, hosts["not_ready"] if waiting else [])
    return _status(user)


@router.post("/security/post-quantum/allow", dependencies=[Depends(JWTBearer())])
def allow_classical(user: str = Depends(get_current_user)) -> PostQuantumStatus:
    """Allow classical connections again (readmits the hosts left out)."""
    _require_admin(user)
    _apply(False, user)
    return _status(user)


@router.post(
    "/security/post-quantum/refused/clear", dependencies=[Depends(JWTBearer())]
)
def clear_refused(user: str = Depends(get_current_user)) -> PostQuantumStatus:
    """Forget the recorded refused classical connections (dealt with)."""
    _require_admin(user)
    try:
        pq_refusals.clear()
    except OSError as error:
        logger.error("Post-quantum: could not clear %s: %s", pq_refusals.path(), error)
        raise _refuse(
            500,
            "refused_not_cleared",
            _("SysManage could not clear the list of refused connections."),
        ) from error
    logger.info("Post-quantum: %s cleared the refused classical connections", user)
    return _status(user)


@router.post(
    "/security/post-quantum/require-channel", dependencies=[Depends(JWTBearer())]
)
def require_channel(
    payload: RequireRequest, user: str = Depends(get_current_user)
) -> PostQuantumStatus:
    """Refuse agents that do not open the post-quantum channel (28.23)."""
    _require_admin(user)
    summary = post_quantum.summary()
    if not summary["channel"]["offered"]:
        raise _refuse(
            409,
            "channel_not_offered",
            _(
                "This server cannot run the post-quantum channel: its crypto library has no ML-KEM or ML-DSA, or its ML-DSA identity key is missing. Agents could not connect at all."
            ),
        )
    hosts = summary["hosts"]
    if not hosts["channel_authenticated"]:
        raise _refuse(
            409,
            "no_channel_host",
            _(
                "No host has connected through the post-quantum channel yet. Upgrade an agent and wait for it to connect first."
            ),
        )
    waiting = hosts["channel_none"] + hosts["channel_unknown"]
    if waiting and not payload.force:
        raise _refuse(
            409,
            "hosts_not_ready",
            _(
                "%d host(s) do not connect through the post-quantum channel yet. Once it is required, they are sent only the agent update and their reports are not stored until their agents are upgraded."
            )
            % waiting,
            count=waiting,
        )
    _set_channel(True, user)
    return _status(user)


@router.post(
    "/security/post-quantum/allow-channel", dependencies=[Depends(JWTBearer())]
)
def allow_without_channel(user: str = Depends(get_current_user)) -> PostQuantumStatus:
    """Accept agents without the post-quantum channel again."""
    _require_admin(user)
    _set_channel(False, user)
    return _status(user)


def _set_channel(on: bool, user: str) -> None:
    try:
        post_quantum.set_channel_required(on)
    except OSError as error:
        logger.error("Post-quantum channel: could not change the flag: %s", error)
        raise _refuse(
            500,
            "flag_not_written",
            _(
                "SysManage could not write %s. Check that the SysManage service can write to that directory."
            )
            % os.path.dirname(post_quantum.flag_path()),
        ) from error
    logger.info("Post-quantum channel %s by %s", "required" if on else "optional", user)


@router.post(
    "/security/server-certificate/refresh", dependencies=[Depends(JWTBearer())]
)
def refresh_server_certificate(
    user: str = Depends(get_current_user),
) -> PostQuantumStatus:
    """Read the server's TLS certificate again now (after replacing it)."""
    if not _admin(user):
        raise _refuse(
            403,
            "admin_required",
            _("Only an administrator can check the server certificate again."),
        )
    server_certificate.refresh()
    return _status(user)
