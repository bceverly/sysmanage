# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Content Lifecycle Management -- promotion + rollback API (Phase 16, Slice 4).

The content-lifecycle state machine.  Promotion rebinds an environment to a
published content-view version.  In this release an environment is served by a
SINGLE mirror host (design decision #1), so promote/rollback move NO bytes --
they are pure binding rebinds in the TENANT partition (the shared version store
already holds every version's bytes, pinned so a bound version is never
reclaimed).  Only forward promotion along the ordered path is allowed; rollback
rebinds to the immediately-prior version.

Split out of ``backend.api.content_lifecycle`` (which owns environment + content
-view CRUD + publish) to keep each module under the line-count cap; it reuses
that module's gate + lookup helpers and mounts on its own router.
"""

import logging
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.api import content_lifecycle_roles as clm_roles
from backend.api.content_lifecycle import (
    _check_clm_module,
    _get_cv_or_404,
    _get_env_or_404,
    _host_fqdn,
    _require_role,
    _resolve_cv_serving_host,
)
from backend.api.engine_errors import engine_errors
from backend.auth.auth_bearer import JWTBearer, require_authenticated_user
from backend.i18n import _
from backend.licensing.module_loader import module_loader
from backend.persistence import models
from backend.persistence.models.content_lifecycle import (
    CVV_DEPRECATED,
    CVV_PUBLISHED,
    PROMOTION_PROMOTE,
    PROMOTION_ROLLBACK,
)
from backend.persistence.partitions import get_shared_db, get_tenant_db
from backend.security.roles import SecurityRoles
from backend.services import fleet_rate_hold
from backend.services.content_lifecycle_result_handlers import dispatch_env_symlink

logger = logging.getLogger(__name__)

router = APIRouter()


def _repoint_env_symlink(
    cv, shared_db: Session, tenant_db: Session, env_name: str, version: int
) -> None:
    """Physically repoint an environment's serving symlink after a DB rebind.

    Best-effort: promote/rollback already committed, so ANY resolve/dispatch
    failure (serving host unresolved, mirror settings absent, queue hiccup) must
    not fail the response -- it is logged and reconciled on the next
    publish/promote (the serving symlink is idempotent)."""
    try:
        host_id, mirror_root, _mirrors = _resolve_cv_serving_host(
            cv, shared_db, tenant_db
        )
        dispatch_env_symlink(host_id, mirror_root, str(cv.id), env_name, version)
    # serving repoint is best-effort, never fatal: logged and reconciled next run
    except Exception:  # noqa: BLE001
        logger.warning(
            "content_lifecycle: env %s serving symlink not repointed for cv %s "
            "(serving host unresolved or dispatch failed)",
            env_name,
            cv.id,
            exc_info=True,
        )


def _announced_site_hosts(to_env, tenant_db: Session) -> list:
    """The host count of each enrolled site a promotion of ``to_env`` is
    announced to (``announce_promotion_to_sites``): its federation command
    is held as a whole request aimed at that many hosts."""
    # pylint: disable=import-outside-toplevel
    from sqlalchemy.orm import sessionmaker  # noqa: PLC0415

    from backend.persistence import db as db_module  # noqa: PLC0415
    from backend.services.server_config_service import (  # noqa: PLC0415
        get_federation_role,
    )

    if get_federation_role() != "coordinator":
        return []
    site_ids = [
        sub.site_id
        for sub in tenant_db.query(models.EnvironmentSiteSubscription).filter(
            models.EnvironmentSiteSubscription.environment_id == to_env.id
        )
    ]
    if not site_ids:
        return []
    with sessionmaker(bind=db_module.get_engine())() as main:
        sites = main.query(models.FederationSite).filter(
            models.FederationSite.id.in_(site_ids),
            models.FederationSite.status == "enrolled",
        )
        return [site.host_count or 0 for site in sites]


def _hold_before_commit(cv, shared_db: Session, tenant_db: Session, to_env=None):
    """Promote and rollback commit, then repoint the serving host's symlink
    (a command) and, for a promotion, announce it to subscribed sites (a
    federation command).  The four-eyes rate hold is checked for both before
    the commit, so a held request has written nothing and approving it does
    not promote twice (Bryan's decision 24, 2026-12-18)."""
    try:
        host_id = _resolve_cv_serving_host(cv, shared_db, tenant_db)[0]
    # No serving host: nothing is repointed or announced after the commit.
    except Exception:  # pylint: disable=broad-exception-caught
        return
    fleet_rate_hold.hold_before_commit(tenant_db, [host_id])
    if to_env is not None and _host_fqdn(tenant_db, host_id):
        for hosts in _announced_site_hosts(to_env, tenant_db):
            fleet_rate_hold.hold_whole_request(hosts, judge=False)


def _announce_to_subscribed_sites(cv, to_env, version, shared_db, tenant_db) -> None:
    """Federated site sync (Slice 7b): announce a promoted version to any sites
    subscribed to the target env.  Best-effort -- the promotion already
    committed, so a coordinator/announce hiccup must never fail the response."""
    try:
        from backend.services.content_lifecycle_federation_sync import (
            announce_promotion_to_sites,
        )

        announce_promotion_to_sites(cv, to_env, version, shared_db, tenant_db)
    except Exception:  # noqa: BLE001 - announcement is best-effort
        logger.warning(
            "content_lifecycle: failed to announce cv %s promotion to sites",
            cv.id,
            exc_info=True,
        )


def _add_package_denied() -> str:
    """The 403 detail for a caller without ADD_PACKAGE."""
    return _("Permission denied: ADD_PACKAGE role required")


def _now_naive() -> datetime:
    """Naive-UTC now, matching the shared/tenant timestamp convention."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class PromoteRequest(BaseModel):
    from_environment_id: str
    to_environment_id: str
    note: Optional[str] = None


class RollbackRequest(BaseModel):
    environment_id: str
    note: Optional[str] = None


def _binding_for(tenant_db: Session, env_id, cv_id):
    """The current env->CVV binding for one CV in one environment (or None)."""
    return (
        tenant_db.query(models.EnvironmentContentBinding)
        .filter(models.EnvironmentContentBinding.environment_id == env_id)
        .filter(models.EnvironmentContentBinding.content_view_id == cv_id)
        .first()
    )


def _published_cvv_or_400(shared_db: Session, cvv_id):
    """Resolve a version and require it be ``published`` (the promotion gate)."""
    cvv = (
        shared_db.query(models.SharedContentViewVersion)
        .filter(models.SharedContentViewVersion.id == cvv_id)
        .first()
    )
    if cvv is None or cvv.status != CVV_PUBLISHED:
        raise HTTPException(
            status_code=400,
            detail=_("Only a published content-view version can be promoted"),
        )
    return cvv


def _rebind_environment(tenant_db: Session, env_id, cv_id, new_cvv_id, actor):
    """Point env's binding at ``new_cvv_id``, preserving the displaced version as
    ``previous_version_id`` (enables instant rollback).  Upserts the binding."""
    binding = _binding_for(tenant_db, env_id, cv_id)
    if binding is None:
        binding = models.EnvironmentContentBinding(
            environment_id=env_id,
            content_view_id=cv_id,
            content_view_version_id=new_cvv_id,
            promoted_by=actor,
        )
        tenant_db.add(binding)
    else:
        if str(binding.content_view_version_id) != str(new_cvv_id):
            binding.previous_version_id = binding.content_view_version_id
        binding.content_view_version_id = new_cvv_id
        binding.promoted_by = actor
        binding.promoted_at = _now_naive()
    tenant_db.flush()
    return binding


def _write_promotion_audit(  # pylint: disable=too-many-arguments
    tenant_db: Session,
    cv_id,
    from_env_id,
    to_env_id,
    cvv_id,
    action: str,
    actor,
    note: Optional[str],
) -> None:
    """Append one row to the tenant promotion audit log."""
    tenant_db.add(
        models.ContentPromotionAudit(
            content_view_id=cv_id,
            from_environment_id=from_env_id,
            to_environment_id=to_env_id,
            content_view_version_id=cvv_id,
            action=action,
            actor=actor,
            note=note,
            at=_now_naive(),
        )
    )


def _binding_lane_entry(env, binding, versions: dict) -> dict:
    """One environment's lane entry: env metadata + its bound version (if any),
    enriched with the version number/status the UI needs."""
    entry = {
        "environment_id": str(env.id),
        "environment_name": env.name,
        "position": env.position,
        "is_library": env.is_library,
        "binding": None,
    }
    if binding is None:
        return entry
    cvv = versions.get(str(binding.content_view_version_id))
    prev = (
        versions.get(str(binding.previous_version_id))
        if binding.previous_version_id
        else None
    )
    entry["binding"] = {
        "id": str(binding.id),
        "content_view_version_id": str(binding.content_view_version_id),
        "version": cvv.version if cvv else None,
        "status": cvv.status if cvv else None,
        "previous_version_id": (
            str(binding.previous_version_id) if binding.previous_version_id else None
        ),
        "previous_version": prev.version if prev else None,
        "promoted_at": (
            binding.promoted_at.isoformat() if binding.promoted_at else None
        ),
    }
    return entry


@router.get(
    "/content-lifecycle/content-views/{cv_id}/bindings",
    dependencies=[Depends(JWTBearer()), clm_roles.VIEW],
)
def list_content_view_bindings(
    cv_id: str,
    shared_db: Session = Depends(get_shared_db),
    tenant_db: Session = Depends(get_tenant_db),
):
    """Per-environment view of which version a CV currently occupies -- one entry
    per environment along the ordered path (drives the promotion lane UI)."""
    _check_clm_module()
    cv = _get_cv_or_404(shared_db, cv_id)
    envs = (
        shared_db.query(models.SharedLifecycleEnvironment)
        .order_by(models.SharedLifecycleEnvironment.position)
        .all()
    )
    bindings = {
        str(b.environment_id): b
        for b in tenant_db.query(models.EnvironmentContentBinding)
        .filter(models.EnvironmentContentBinding.content_view_id == cv.id)
        .all()
    }
    versions = {str(v.id): v for v in cv.versions}
    return [
        _binding_lane_entry(env, bindings.get(str(env.id)), versions) for env in envs
    ]


@router.post(
    "/content-lifecycle/content-views/{cv_id}/promote",
    dependencies=[Depends(JWTBearer())],
)
def promote_content_view(
    cv_id: str,
    body: PromoteRequest,
    shared_db: Session = Depends(get_shared_db),
    tenant_db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
):
    """Promote the version currently in ``from_environment`` into
    ``to_environment`` (forward-only along the path). Pure binding rebind -- no
    bytes move -- plus an audit row."""
    # Releases content to every host bound to the target environment.
    _require_role(
        current_user,
        SecurityRoles.APPLY_SOFTWARE_UPDATE,
        _("Permission denied: APPLY_SOFTWARE_UPDATE role required"),
    )
    _check_clm_module()
    cv = _get_cv_or_404(shared_db, cv_id)
    from_env = _get_env_or_404(shared_db, body.from_environment_id)
    to_env = _get_env_or_404(shared_db, body.to_environment_id)
    if str(from_env.id) == str(to_env.id):
        raise HTTPException(
            status_code=400,
            detail=_("Source and target environments must differ"),
        )
    if to_env.position <= from_env.position:
        raise HTTPException(
            status_code=400,
            detail=_("Content can only be promoted forward along the lifecycle path"),
        )
    source = _binding_for(tenant_db, from_env.id, cv.id)
    if source is None:
        raise HTTPException(
            status_code=400,
            detail=_(
                "The source environment has no content for this content view to promote"
            ),
        )
    cvv = _published_cvv_or_400(shared_db, source.content_view_version_id)
    binding = _rebind_environment(tenant_db, to_env.id, cv.id, cvv.id, current_user.id)
    _write_promotion_audit(
        tenant_db,
        cv.id,
        from_env.id,
        to_env.id,
        cvv.id,
        PROMOTION_PROMOTE,
        current_user.id,
        body.note,
    )
    _hold_before_commit(cv, shared_db, tenant_db, to_env)
    tenant_db.commit()
    tenant_db.refresh(binding)
    _repoint_env_symlink(cv, shared_db, tenant_db, to_env.name, cvv.version)
    _announce_to_subscribed_sites(cv, to_env, cvv.version, shared_db, tenant_db)
    return binding.to_dict()


@router.post(
    "/content-lifecycle/content-views/{cv_id}/rollback",
    dependencies=[Depends(JWTBearer())],
)
def rollback_environment(
    cv_id: str,
    body: RollbackRequest,
    shared_db: Session = Depends(get_shared_db),
    tenant_db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
):
    """Roll an environment back to the version bound before its current one. The
    prior version's bytes are retained (pinned), so this is instant; the swap is
    reversible (the version rolled off becomes the new rollback target)."""
    # Releases content to every host bound to the environment, as promote.
    _require_role(
        current_user,
        SecurityRoles.APPLY_SOFTWARE_UPDATE,
        _("Permission denied: APPLY_SOFTWARE_UPDATE role required"),
    )
    _check_clm_module()
    cv = _get_cv_or_404(shared_db, cv_id)
    env = _get_env_or_404(shared_db, body.environment_id)
    binding = _binding_for(tenant_db, env.id, cv.id)
    if binding is None or binding.previous_version_id is None:
        raise HTTPException(
            status_code=400,
            detail=_("This environment has no previous version to roll back to"),
        )
    prev = (
        shared_db.query(models.SharedContentViewVersion)
        .filter(models.SharedContentViewVersion.id == binding.previous_version_id)
        .first()
    )
    if prev is None or prev.status == CVV_DEPRECATED or not prev.store_path:
        raise HTTPException(
            status_code=409,
            detail=_(
                "The previous version has been reclaimed and can no longer be restored"
            ),
        )
    binding.previous_version_id = binding.content_view_version_id
    binding.content_view_version_id = prev.id
    binding.promoted_by = current_user.id
    binding.promoted_at = _now_naive()
    _write_promotion_audit(
        tenant_db,
        cv.id,
        env.id,
        env.id,
        prev.id,
        PROMOTION_ROLLBACK,
        current_user.id,
        body.note,
    )
    _hold_before_commit(cv, shared_db, tenant_db)
    tenant_db.commit()
    tenant_db.refresh(binding)
    _repoint_env_symlink(cv, shared_db, tenant_db, env.name, prev.version)
    return binding.to_dict()


@router.get(
    "/content-lifecycle/content-views/{cv_id}/audit",
    dependencies=[Depends(JWTBearer()), clm_roles.VIEW],
)
def list_content_view_audit(
    cv_id: str,
    shared_db: Session = Depends(get_shared_db),
    tenant_db: Session = Depends(get_tenant_db),
):
    """The append-only publish/promote/rollback history for a content view."""
    _check_clm_module()
    cv = _get_cv_or_404(shared_db, cv_id)
    rows = (
        tenant_db.query(models.ContentPromotionAudit)
        .filter(models.ContentPromotionAudit.content_view_id == cv.id)
        .order_by(models.ContentPromotionAudit.at.desc())
        .limit(200)
        .all()
    )
    return [r.to_dict() for r in rows]


# =============================================================================
# Serving + client repoint (Phase 16, Slice 5)
# =============================================================================


class RepointRequest(BaseModel):
    environment_id: str
    host_id: str  # the CONSUMING host whose package manager to repoint


class RepointSnapsRequest(BaseModel):
    environment_id: str
    host_id: str  # the CONSUMING host to install the served snaps onto


class RepointImagesRequest(BaseModel):
    environment_id: str
    host_id: str  # the CONSUMING host to load the served images onto


# pm -> client-repoint builder (reuses repository_mirroring_engine, pointed at
# the content-view env URL instead of the raw mirror).  Each mirror carries its
# own suite/components/repoid/alias, falling back to the mirror name.
_REPOINT_BUILDERS = {
    "apt": lambda eng, m, url: eng.build_apt_apply_default_mirror_plan(
        url, m.suite or "", m.components or "main"
    ),
    "dnf": lambda eng, m, url: eng.build_dnf_apply_default_mirror_plan(
        m.repoid or m.name, url, m.gpgkey_url or ""
    ),
    "zypper": lambda eng, m, url: eng.build_zypper_apply_default_mirror_plan(
        m.repo_alias or m.name, url
    ),
    "pkg": lambda eng, m, url: eng.build_pkg_apply_default_mirror_plan(url),
}


def _dispatch_serving_plan(plan: dict, host_id, action: str, ref: str) -> str:
    """Enqueue a serving/repoint plan + register a (log-only) result correlation."""
    from backend.services.proplus_dispatch import (
        enqueue_apply_plan,
        register_content_lifecycle_correlation,
    )

    msg_id = enqueue_apply_plan(host_id=str(host_id), plan=plan, timeout=1800)
    register_content_lifecycle_correlation(msg_id, action, str(host_id), str(ref))
    return msg_id


def _build_repoint_plan(
    repo_engine, clm_engine, fqdn, cv_id, env_name, mirrors
) -> dict:
    """One combined plan that repoints a host's package manager(s) at a content
    view's per-environment URL -- ``{env_url}/{mirror_name}`` for each mirror."""
    env_url = clm_engine.resolve_content_view_url(fqdn, cv_id, env_name)
    files, commands = [], []
    for mirror in mirrors:
        builder = _REPOINT_BUILDERS.get((mirror.package_manager or "").lower())
        if builder is None:
            raise HTTPException(
                status_code=400,
                detail=_("Mirror '%s' has an unsupported package manager")
                % mirror.name,
            )
        mirror_url = f"{env_url}/{mirror.name}"
        try:
            sub = builder(repo_engine, mirror, mirror_url)
        except engine_errors(repo_engine, "MirrorConfigError") as exc:
            # Missing suite/repoid etc. -- the engine's own words, written for
            # the operator: surface which mirror, not a 500.
            raise HTTPException(
                status_code=400,
                detail=_("Cannot repoint mirror '%(name)s': %(err)s")
                % {"name": mirror.name, "err": exc},
            ) from exc
        except Exception as exc:  # pylint: disable=broad-exception-caught
            logger.exception("Cannot repoint mirror %s", mirror.name)
            raise HTTPException(
                status_code=500,
                detail=_("Cannot repoint mirror '%(name)s'") % {"name": mirror.name},
            ) from exc
        files.extend(sub.get("files", []))
        commands.extend(sub.get("commands", []))
    return {
        "engine": "content_lifecycle_engine",
        "action": "repoint",
        "cv_id": cv_id,
        "env_name": env_name,
        "env_url": env_url,
        "files": files,
        "commands": commands,
    }


@router.post(
    "/content-lifecycle/content-views/{cv_id}/serve",
    dependencies=[Depends(JWTBearer())],
)
def enable_content_serving(
    cv_id: str,
    shared_db: Session = Depends(get_shared_db),
    tenant_db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
):
    """Provision HTTP serving (nginx) on the mirror host backing this CV, so its
    content-view versions (``/content-views/``) and raw mirrors (``/mirror/``)
    are reachable over LAN HTTP -- the URLs clients repoint at."""
    # Installs and configures nginx on the mirror host.
    _require_role(
        current_user,
        SecurityRoles.ADD_PACKAGE,
        _add_package_denied(),
    )
    engine = _check_clm_module()
    cv = _get_cv_or_404(shared_db, cv_id)
    host_id, mirror_root, mirrors = _resolve_cv_serving_host(cv, shared_db, tenant_db)
    fqdn = _host_fqdn(tenant_db, host_id)
    plan = engine.build_serve_content_plan(
        mirror_root, mirrors[0].package_manager, fqdn
    )
    msg_id = _dispatch_serving_plan(plan, host_id, "serve_content", str(cv.id))
    return {
        "dispatched": True,
        "host_id": str(host_id),
        "server_name": fqdn,
        "message_id": msg_id,
    }


def _require_env_binding(tenant_db: Session, env, cv) -> None:
    """400 if the environment has no promoted content for this content view."""
    if _binding_for(tenant_db, env.id, cv.id) is None:
        raise HTTPException(
            status_code=400,
            detail=_("That environment has no content for this content view"),
        )


def _serving_fqdn_or_400(tenant_db: Session, host_id) -> str:
    """The serving host's FQDN, or 400 if it has no resolvable address."""
    fqdn = _host_fqdn(tenant_db, host_id)
    if not fqdn:
        raise HTTPException(
            status_code=400,
            detail=_("The serving host has no resolvable address"),
        )
    return fqdn


@router.post(
    "/content-lifecycle/content-views/{cv_id}/repoint",
    dependencies=[Depends(JWTBearer())],
)
def repoint_host_to_environment(
    cv_id: str,
    body: RepointRequest,
    shared_db: Session = Depends(get_shared_db),
    tenant_db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
):
    """Point a host's package manager at a content view's environment URL, so it
    installs the promoted, filtered content served at that env instead of the raw
    upstream.  Reuses the repository-mirroring apply-default-mirror builders."""
    # Rewrites the host's package sources.
    _require_role(
        current_user,
        SecurityRoles.ADD_THIRD_PARTY_REPOSITORY,
        _("Permission denied: ADD_THIRD_PARTY_REPOSITORY role required"),
    )
    clm_engine = _check_clm_module()
    cv = _get_cv_or_404(shared_db, cv_id)
    env = _get_env_or_404(shared_db, body.environment_id)
    _require_env_binding(tenant_db, env, cv)
    serving = _resolve_cv_serving_host(cv, shared_db, tenant_db)
    host_id, mirrors = serving[0], serving[2]
    fqdn = _serving_fqdn_or_400(tenant_db, host_id)
    repo_engine = module_loader.get_module("repository_mirroring_engine")
    if repo_engine is None:
        raise HTTPException(
            status_code=402,
            detail=_("Repository mirroring is required to repoint a host"),
        )
    plan = _build_repoint_plan(
        repo_engine, clm_engine, fqdn, str(cv.id), env.name, mirrors
    )
    msg_id = _dispatch_serving_plan(plan, body.host_id, "repoint", str(cv.id))
    return {"dispatched": True, "host_id": body.host_id, "message_id": msg_id}


@router.post(
    "/content-lifecycle/content-views/{cv_id}/repoint-snaps",
    dependencies=[Depends(JWTBearer())],
)
def repoint_host_snaps(
    cv_id: str,
    body: RepointSnapsRequest,
    shared_db: Session = Depends(get_shared_db),
    tenant_db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
):
    """Install a content view's served snaps on a consuming host (Phase 17.1):
    pull the environment's ``/snaps`` bundle, ``snap ack`` the assertions, and
    install offline.  No snap-store-proxy service required (the Slice-0 model)."""
    # Installs snaps on the host.
    _require_role(
        current_user,
        SecurityRoles.ADD_PACKAGE,
        _add_package_denied(),
    )
    clm_engine = _check_clm_module()
    snap_engine = module_loader.get_module("snap_proxy_engine")
    if snap_engine is None:
        raise HTTPException(
            status_code=402,
            detail=_("Snap store proxy is required to repoint a host's snaps"),
        )
    cv = _get_cv_or_404(shared_db, cv_id)
    env = _get_env_or_404(shared_db, body.environment_id)
    _require_env_binding(tenant_db, env, cv)
    serving = _resolve_cv_serving_host(cv, shared_db, tenant_db)
    host_id = serving[0]
    fqdn = _serving_fqdn_or_400(tenant_db, host_id)
    env_url = clm_engine.resolve_content_view_url(fqdn, str(cv.id), env.name)
    plan = snap_engine.build_snap_repoint_plan(f"{env_url}/snaps")
    msg_id = _dispatch_serving_plan(plan, body.host_id, "repoint_snaps", str(cv.id))
    return {"dispatched": True, "host_id": body.host_id, "message_id": msg_id}


def _cv_captured_images(cv, tenant_db: Session) -> list:
    """The CAPTURED container images across a CV's member mirrors, as
    ``[{registry, repository, tag}]`` (Phase 17.2)."""
    mirror_ids = [m.mirror_id for m in cv.repos if m.mirror_id]
    if not mirror_ids:
        return []
    rows = (
        tenant_db.query(models.MirrorImageContent)
        .filter(
            models.MirrorImageContent.repository_id.in_(mirror_ids),
            models.MirrorImageContent.capture_status == "CAPTURED",
        )
        .all()
    )
    return [
        {"registry": r.image_registry, "repository": r.repository, "tag": r.tag}
        for r in rows
    ]


@router.post(
    "/content-lifecycle/content-views/{cv_id}/repoint-images",
    dependencies=[Depends(JWTBearer())],
)
def repoint_host_images(
    cv_id: str,
    body: RepointImagesRequest,
    shared_db: Session = Depends(get_shared_db),
    tenant_db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
):
    """Load a content view's served container images onto a consuming host
    (Phase 17.2): pull the environment's ``/images`` OCI layouts and
    ``skopeo copy`` them into local container storage offline.  No live registry
    required (the Slice-0 model)."""
    # Loads container images onto the host.
    _require_role(
        current_user,
        SecurityRoles.ADD_PACKAGE,
        _add_package_denied(),
    )
    clm_engine = _check_clm_module()
    oci_engine = module_loader.get_module("oci_proxy_engine")
    if oci_engine is None:
        raise HTTPException(
            status_code=402,
            detail=_("Container image registry proxy is required to repoint images"),
        )
    cv = _get_cv_or_404(shared_db, cv_id)
    env = _get_env_or_404(shared_db, body.environment_id)
    _require_env_binding(tenant_db, env, cv)
    images = _cv_captured_images(cv, tenant_db)
    if not images:
        raise HTTPException(
            status_code=400, detail=_("This content view has no captured images")
        )
    serving = _resolve_cv_serving_host(cv, shared_db, tenant_db)
    host_id = serving[0]
    fqdn = _serving_fqdn_or_400(tenant_db, host_id)
    env_url = clm_engine.resolve_content_view_url(fqdn, str(cv.id), env.name)
    plan = oci_engine.build_image_repoint_plan(f"{env_url}/images", images)
    msg_id = _dispatch_serving_plan(plan, body.host_id, "repoint_images", str(cv.id))
    return {"dispatched": True, "host_id": body.host_id, "message_id": msg_id}
