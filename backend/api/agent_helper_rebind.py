# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""``POST /api/agent/helper-rebind`` -- the root helper of a host that was
deleted and registered again follows it to its new id (Bryan's decision
2026-12-27).

The agent's root helper obeys only commands signed for the host id it
recorded (sysmanage-agent installer/common/agent-helper-crypto): without that,
one host's signed command could be replayed through another host's helper.  A
host deleted on this server and registered again gets a new id, and its
helper refused every signed root operation until root ran
``sysmanage-agent-helper reset-pin`` (nextcloud, moved to a new machine,
2026-12-27).

The agent asks here, with its connection token and host token (as for
``/api/agent/poll``), naming the id its helper is bound to.  The answer is a
statement signed with the command-signing keys for THIS host -- message_type
and data.purpose ``helper_rebind``, data naming the old and new ids, valid for
STATEMENT_SECONDS -- issued only when the host is approved, the old id is
another one, and no host with the old id exists in any database this server
holds (it was deleted).  The helper checks the statement under the server
identity it pins and moves its record from the old id only; its ordinary
command checks refuse such a statement, and agents never obey it as a
message.  Every issued and refused statement is logged.
"""

import uuid
from typing import Iterator, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session, sessionmaker

from backend.api.agent_poll import (
    _authenticated_host_id,
    _host_session,
    _verify_host,
    refuse_plain_if_required,
)
from backend.config import config
from backend.i18n import _
from backend.persistence import partitions
from backend.persistence.db import get_db
from backend.persistence.models import Host
from backend.security import command_keys
from backend.services.audit_service import (
    ActionType,
    AuditService,
    EntityType,
    Result,
)
from backend.utils.log_sanitize import scrub
from backend.utils.verbosity_logger import get_logger

logger = get_logger(__name__)

router = APIRouter()

REBIND = "helper_rebind"
# The agent hands the statement to its helper at once; the helper accepts at
# most 900 seconds of validity (REBIND_VALIDITY) and the usual clock skew.
STATEMENT_SECONDS = 300
NO_STORE = {"Cache-Control": "no-store"}


class RebindRequest(BaseModel):
    host_id: str = Field(min_length=1, max_length=64)
    from_host_id: str = Field(min_length=1, max_length=64)


class LookupFailed(Exception):
    """A database that may hold hosts could not be searched."""


def _refuse(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


def _tenant_sessions() -> Iterator[Session]:
    """A session on every provisioned tenant database (closed after use);
    LookupFailed when the list or a tenant's database cannot be reached --
    a host there might still exist."""
    if not config.is_multitenancy_enabled():
        return
    from backend.persistence.models import (  # noqa: PLC0415
        RegistryTenantPlacement,
    )

    try:
        with partitions.partition_session(
            partition=partitions.PARTITION_REGISTRY
        ) as registry:
            rows = registry.query(RegistryTenantPlacement.tenant_id).distinct().all()
        tenant_ids = [str(tenant_id) for (tenant_id,) in rows]
    except Exception as error:  # noqa: BLE001
        raise LookupFailed("the tenant list could not be read") from error
    for tenant_id in tenant_ids:
        try:
            engine = partitions.resolve_engine(
                partition=partitions.PARTITION_TENANT, tenant_id=tenant_id
            )
        except Exception as error:  # noqa: BLE001
            raise LookupFailed(f"tenant {tenant_id} could not be reached") from error
        session = sessionmaker(autocommit=False, autoflush=False, bind=engine)()
        try:
            yield session
        finally:
            session.close()


def host_exists_anywhere(host_id: uuid.UUID, *sessions: Session) -> bool:
    """Whether a host with this id exists in ``sessions`` (the request's
    databases) or any tenant database.  LookupFailed when one could not be
    searched."""
    for session in sessions:
        if session.query(Host.id).filter(Host.id == host_id).first() is not None:
            return True
    try:
        for session in _tenant_sessions():
            if session.query(Host.id).filter(Host.id == host_id).first() is not None:
                return True
    except LookupFailed:
        raise
    except Exception as error:  # noqa: BLE001
        raise LookupFailed("a tenant database could not be searched") from error
    return False


def _old_id(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError as error:
        raise _refuse(
            400, "bad_from_host", _("The old host id is not a valid host id")
        ) from error


def _check(host, host_id: str, old: uuid.UUID, *sessions: Session) -> None:
    """Refuse unless the statement may be issued (see the module)."""
    if host.approval_status != "approved":
        raise _refuse(403, "host_not_approved", _("This host is not approved yet"))
    if old == uuid.UUID(host_id):
        raise _refuse(
            409, "same_host", _("The root helper is already bound to this host")
        )
    try:
        exists = host_exists_anywhere(old, *sessions)
    except LookupFailed as error:
        logger.error("Helper rebind: host lookup failed: %s", scrub(str(error)))
        raise _refuse(
            503,
            "lookup_failed",
            _("The server could not check whether the old host still exists"),
        ) from error
    if exists:
        raise _refuse(
            409,
            "from_host_exists",
            _(
                "The host the root helper is bound to still exists on this "
                "server; delete it first, or run 'sysmanage-agent-helper "
                "reset-pin' as root on this host"
            ),
        )


def statement_envelope(host_id: str, old: uuid.UUID) -> dict:
    """The unsigned rebind statement for ``host_id`` from ``old``."""
    return {
        "message_type": REBIND,
        "message_id": str(uuid.uuid4()),
        "data": {
            "purpose": REBIND,
            "from_host_id": str(old),
            "to_host_id": str(uuid.UUID(host_id)),
        },
    }


def _audit(db: Session, host, old: str, result: Result, reason: str) -> None:
    try:
        AuditService.log(
            db=db,
            user_id=None,
            action_type=ActionType.UPDATE,
            entity_type=EntityType.HOST,
            entity_id=str(host.id),
            entity_name=host.fqdn,
            description="Root helper rebind statement "
            + ("issued" if result == Result.SUCCESS else "refused"),
            result=result,
            details={"from_host_id": old, "reason": reason},
        )
    except Exception as error:  # noqa: BLE001 - the answer does not depend on it
        logger.warning("Helper rebind: could not write the audit entry: %s", error)


def _issue(db: Session, host_db: Session, host, host_id: str, old_text: str):
    """The signed statement, or the HTTPException refusing it (logged)."""
    try:
        old = _old_id(old_text)
        _check(host, host_id, old, *{id(s): s for s in (db, host_db)}.values())
        signed = command_keys.sign_statement(
            statement_envelope(host_id, old), host_id, STATEMENT_SECONDS
        )
        if signed is None:
            raise _refuse(
                503,
                "cannot_sign",
                _("This server cannot sign the rebind statement (no ML-DSA)"),
            )
    except HTTPException as refused:
        code = refused.detail.get("code") if isinstance(refused.detail, dict) else ""
        logger.warning(
            "Refused a root helper rebind for host %s from %s: %s",
            scrub(host_id),
            scrub(old_text),
            code,
        )
        _audit(db, host, old_text[:64], Result.FAILURE, str(code))
        raise
    logger.info(
        "Issued a root helper rebind statement for host %s from deleted host %s",
        scrub(host_id),
        scrub(str(old)),
    )
    _audit(db, host, str(old), Result.SUCCESS, "from_host_deleted")
    return signed


# Agent route: the connection token (_authenticated_host_id) and the host's
# own token (_verify_host) authenticate it; no user login exists here.
# nosemgrep: sysmanage-route-without-auth -- agent tokens checked in the handler
@router.post("/agent/helper-rebind")
def agent_helper_rebind(
    request: Request,
    payload: RebindRequest,
    authorization: Optional[str] = Header(default=None),
    x_host_token: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
) -> JSONResponse:
    """The signed statement that moves this host's root helper from the id
    of a deleted host to this one."""
    refuse_plain_if_required()  # sealed by agent_poll_sealed.py
    host_id = _authenticated_host_id(request, payload, authorization)
    host_db = _host_session(host_id, db)
    try:
        host = _verify_host(host_db, host_id, x_host_token, request)
        signed = _issue(db, host_db, host, host_id, payload.from_host_id)
    finally:
        if host_db is not db:
            host_db.close()
    return JSONResponse({"statement": signed}, headers=NO_STORE)
