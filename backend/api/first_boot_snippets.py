# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""First-boot enrollment snippets for customers' own images (ROADMAP 28.27).

Every edition.  An admin gets three ready-to-paste snippets -- ``#cloud-config``
for Linux, a PowerShell first-logon script for Windows and a POSIX shell
script for everything else -- that install the agent from the same recipes
the server's own provisioning uses (see
:mod:`backend.services.first_boot_recipes`) and enroll it.

What the snippet carries depends on the installation:

* **Multi-tenant:** a tenant enrollment token, either generated in the same
  request (its plaintext exists only then, as everywhere else) or pasted by
  the admin.  Gated on Manage Tenants, like token management.
* **Single-tenant / Community:** no token exists.  The snippet enrolls with
  no credential and the host waits for approval like any new agent, or with
  a pasted registration key (which can approve it automatically).  Gated on
  Approve Host Registration, the permission that lets new hosts in.

Each generation and each copy is audit-logged; the credential never is.
"""

import logging
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.api.provisioning_bundle import _expires_at
from backend.auth.auth_bearer import JWTBearer, require_authenticated_user
from backend.config import config
from backend.config.public_url import build_public_base_url
from backend.config.runtime_mode import is_dev_mode
from backend.i18n import _
from backend.licensing.module_loader import module_loader
from backend.persistence import models
from backend.persistence.partitions import get_tenant_db
from backend.persistence.tenant_context import get_active_tenant
from backend.security import secret_digest
from backend.security.roles import SecurityRoles
from backend.services import enrollment_service
from backend.services import first_boot_recipes as recipes_mod
from backend.services import first_boot_snippets as snippets_mod
from backend.services.audit_service import ActionType, AuditService, EntityType, Result

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/enrollment/first-boot-snippets",
    dependencies=[Depends(JWTBearer())],
)


def _wrong_credential() -> str:
    return _(
        "This server takes an enrollment token when multi-tenancy is on, "
        "and a registration key otherwise."
    )


class GenerateTokenSpec(BaseModel):
    """A new tenant enrollment token, made for these snippets."""

    tenant_id: Optional[str] = None  # default: the active tenant
    label: str = Field(..., min_length=1, max_length=120)
    # None: the default lifetime (30 days); never only with never_expires (28.4).
    expires_in_days: Optional[int] = Field(None, ge=1)
    never_expires: bool = False
    max_uses: Optional[int] = Field(None, ge=1)


class FirstBootSnippetRequest(BaseModel):
    server_url: Optional[str] = None
    enrollment_token: Optional[str] = None
    registration_key: Optional[str] = None
    generate: Optional[GenerateTokenSpec] = None


class FirstBootSnippetResponse(BaseModel):
    server_url: str
    multitenant: bool
    credential: str  # enrollment_token | registration_key | none
    token: Optional[str] = None  # plaintext, only when generated now
    token_generated: bool = False
    requires_approval: bool
    recipe_source: str  # engine | database
    families: List[str]
    cloud_config: str
    powershell: str
    shell: str


class FirstBootContext(BaseModel):
    multitenant: bool
    server_url: str
    recipe_source: str
    families: List[str]
    can_generate_token: bool
    credential: str  # what a pasted value is: enrollment_token | registration_key


class SnippetCopied(BaseModel):
    snippet: Literal["cloud_config", "powershell", "shell"]


def _multitenant() -> bool:
    return bool(config.is_multitenancy_enabled())


def _require_snippet_admin(user) -> None:
    """Manage Tenants with multi-tenancy (as for tokens), else the permission
    that admits new hosts."""
    if _multitenant():
        role, name = SecurityRoles.MANAGE_TENANTS, "MANAGE_TENANTS"
    else:
        role, name = (
            SecurityRoles.APPROVE_HOST_REGISTRATION,
            "APPROVE_HOST_REGISTRATION",
        )
    if not user.has_role(role):
        raise HTTPException(
            status_code=403,
            detail=_("Permission denied: %s role required") % name,
        )


def _default_server_url() -> str:
    """The origin agents connect to: the console's public URL (nginx serves
    the agent API on the same origin), or the backend itself on a dev box."""
    from backend.api.password_reset import (  # noqa: PLC0415
        get_dynamic_hostname,
    )

    app_config = config.get_config()
    if is_dev_mode(app_config):
        port = (app_config.get("api") or {}).get("port") or 8080
        # A dev box's backend listens in plain HTTP (no nginx, no cert);
        # production goes through build_public_base_url (https) below.
        return f"http://{get_dynamic_hostname()}:{port}"  # NOSONAR - dev-only plain-HTTP backend
    return build_public_base_url(app_config, get_dynamic_hostname)


def _pq_fingerprint() -> Optional[str]:
    from backend.websocket import pq_link  # noqa: PLC0415  (crypto on demand)

    try:
        return pq_link.key_sha256()
    except Exception:  # pylint: disable=broad-exception-caught
        return None


def _bad_request(message: str) -> HTTPException:
    return HTTPException(status_code=400, detail=message)


def _generate_token(spec: GenerateTokenSpec, username: str) -> tuple:
    """``(plaintext, tenant_id)`` for a new token, or 400."""
    from backend.persistence.partitions import (  # noqa: PLC0415
        PARTITION_REGISTRY,
        partition_session,
    )

    tenant_id = spec.tenant_id or get_active_tenant()
    if not tenant_id:
        raise _bad_request(_("Choose the tenant the new hosts should join."))
    try:
        with partition_session(partition=PARTITION_REGISTRY) as session:
            plaintext, _row = enrollment_service.generate_token(
                session,
                tenant_id,
                label=spec.label,
                expires_at=_expires_at(spec.expires_in_days, spec.never_expires),
                max_uses=spec.max_uses,
                created_by=username,
            )
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _bad_request(
            _("Could not mint an enrollment token for that tenant.")
        ) from exc
    return plaintext, tenant_id


def _check_pasted_token(token: str) -> Optional[str]:
    """The tenant a pasted token names (without using it up), or 400."""
    from backend.multitenancy import seam  # noqa: PLC0415
    from backend.persistence.partitions import (  # noqa: PLC0415
        PARTITION_REGISTRY,
        partition_session,
    )

    engine = seam.engine_module()
    if engine is None or not hasattr(engine, "resolve_token"):
        # An older engine can only check a token by consuming a use of it.
        return None
    with partition_session(partition=PARTITION_REGISTRY) as session:
        placement = enrollment_service.resolve(session, token)
    if not placement:
        raise _bad_request(_("Invalid or expired enrollment token"))
    return placement.get("tenant_id")


def _check_registration_key(db: Session, key: str) -> None:
    row = db.query(models.RegistrationKey).filter(
        models.RegistrationKey.key.in_(secret_digest.lookup_forms(key))
    )
    found = row.first()
    if found is None or not found.is_usable():
        raise _bad_request(_("Invalid or expired registration key"))


def _credentials(body: FirstBootSnippetRequest, db: Session, username: str) -> dict:
    """Which credential the snippet carries, checked for this installation."""
    out = {"enrollment_token": None, "registration_key": None}
    out.update(token_generated=False, tenant_id=None, kind="none")
    try:
        snippets_mod.check_credential(body.enrollment_token)
        snippets_mod.check_credential(body.registration_key)
    except snippets_mod.SnippetInputError as exc:
        raise _bad_request(
            _("The credential contains characters that are not allowed.")
        ) from exc
    if _multitenant():
        if body.registration_key:
            raise _bad_request(_wrong_credential())
        if body.generate is not None:
            token, tenant = _generate_token(body.generate, username)
            out.update(enrollment_token=token, token_generated=True, tenant_id=tenant)
        elif body.enrollment_token:
            out["tenant_id"] = _check_pasted_token(body.enrollment_token)
            out["enrollment_token"] = body.enrollment_token
        if out["enrollment_token"]:
            out["kind"] = "enrollment_token"
        return out
    if body.generate is not None or body.enrollment_token:
        raise _bad_request(_wrong_credential())
    if body.registration_key:
        _check_registration_key(db, body.registration_key)
        out.update(registration_key=body.registration_key, kind="registration_key")
    return out


def _audit(db: Session, user, description: str, details: dict) -> None:
    AuditService.log(
        db=db,
        action_type=ActionType.CREATE,
        entity_type=EntityType.AGENT,
        entity_name="first-boot snippets",
        description=description,
        user_id=user.id,
        username=user.userid,
        result=Result.SUCCESS,
        details=details,
    )


@router.get("/context", response_model=FirstBootContext)
def first_boot_context(
    db: Session = Depends(get_tenant_db),
    user=Depends(require_authenticated_user),
):
    """What the "Use in your images" dialog needs before generating."""
    _require_snippet_admin(user)
    recipes, source, _mirrors = recipes_mod.load_recipes(module_loader, db, models)
    multitenant = _multitenant()
    return FirstBootContext(
        multitenant=multitenant,
        server_url=_default_server_url(),
        recipe_source=source,
        families=sorted(recipes),
        can_generate_token=multitenant,
        credential="enrollment_token" if multitenant else "registration_key",
    )


@router.post("", response_model=FirstBootSnippetResponse)
def create_first_boot_snippets(
    body: FirstBootSnippetRequest,
    db: Session = Depends(get_tenant_db),
    user=Depends(require_authenticated_user),
):
    """Render the three snippets (and, if asked, the token they carry)."""
    _require_snippet_admin(user)
    try:
        server_url = snippets_mod.normalize_server_url(
            body.server_url or _default_server_url()
        )
    except snippets_mod.SnippetInputError as exc:
        raise _bad_request(
            _("The server address must be an https:// (or http://) host and port.")
        ) from exc
    creds = _credentials(body, db, user.userid)
    recipes, source, mirrors = recipes_mod.load_recipes(module_loader, db, models)
    rendered = snippets_mod.render_all(
        recipes,
        server_url,
        enrollment_token=creds["enrollment_token"],
        registration_key=creds["registration_key"],
        pq_key_sha256=_pq_fingerprint(),
    )
    _audit(
        db,
        user,
        _("Generated first-boot enrollment snippets"),
        {
            "server_url": server_url,
            "credential": creds["kind"],
            "token_generated": creds["token_generated"],
            "token_label": body.generate.label if body.generate else None,
            "tenant_id": creds["tenant_id"],
            "recipe_source": source,
            "mirrored_channels": sorted(mirrors),
        },
    )
    return FirstBootSnippetResponse(
        server_url=server_url,
        multitenant=_multitenant(),
        credential=creds["kind"],
        token=creds["enrollment_token"] if creds["token_generated"] else None,
        token_generated=creds["token_generated"],
        requires_approval=creds["kind"] == "none",
        recipe_source=source,
        families=sorted(recipes),
        **rendered,
    )


@router.post("/copied")
def first_boot_snippet_copied(
    body: SnippetCopied,
    db: Session = Depends(get_tenant_db),
    user=Depends(require_authenticated_user),
):
    """Record that an admin copied a snippet (it carries a secret)."""
    _require_snippet_admin(user)
    _audit(
        db,
        user,
        _("Copied a first-boot enrollment snippet"),
        {"snippet": body.snippet},
    )
    return {"ok": True}
