# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Content Lifecycle Management API (Phase 16, Enterprise).

Satellite-style content views + lifecycle environments + gated promotion.  Like
repository mirroring, the OSS layer owns the API and the content lives on the
mirror-hosting agents; the Enterprise ``content_lifecycle_engine`` supplies the
plan-builders (materialize / serve / repoint).  When that engine isn't loaded
EVERY endpoint returns a clean HTTP 402 (never a 500) so the frontend can render
a license-upgrade prompt.
"""

import logging
import os
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.api import content_lifecycle_roles as clm_roles
from backend.api.content_lifecycle_images import append_image_materialize
from backend.api.content_lifecycle_snaps import append_snap_materialize
from backend.auth.auth_bearer import JWTBearer, require_authenticated_user
from backend.i18n import _
from backend.licensing.module_loader import module_loader
from backend.persistence import models
from backend.persistence.models.advisory import ADVISORY_TYPE_SECURITY
from backend.persistence.models.content_lifecycle import (
    CVV_PUBLISHED,
    CVV_PUBLISHING,
    DEFAULT_KEEP_VERSIONS,
    FILTER_ADVISORY_CUTOFF,
    FILTER_ALLOW,
    FILTER_BY_DATE,
    FILTER_DENY,
    FILTER_SECURITY_ONLY,
    FILTER_TYPES,
    MAX_KEEP_VERSIONS,
)
from backend.persistence.partitions import get_shared_db, get_tenant_db
from backend.services.content_lifecycle_federation_sync import append_content_manifest
from backend.security.roles import SecurityRoles

# Filter types whose resolution needs the advisory catalog (advisory_engine).
_ADVISORY_FILTER_TYPES = (FILTER_ADVISORY_CUTOFF, FILTER_SECURITY_ONLY)

logger = logging.getLogger(__name__)
router = APIRouter()


def _require_role(current_user, role: SecurityRoles, denied: str) -> None:
    """403 unless ``current_user`` holds ``role``: the routes that run a plan
    on a host checked no role (ROADMAP 28.1)."""
    if not current_user.has_role(role):
        raise HTTPException(status_code=403, detail=denied)


def _check_clm_module():
    """402 unless the Enterprise ``content_lifecycle_engine`` is loaded."""
    engine = module_loader.get_module("content_lifecycle_engine")
    if engine is None:
        raise HTTPException(
            status_code=402,
            detail=_(
                "Content lifecycle management requires a SysManage Professional+ "
                "(Enterprise) license. Please upgrade to access this feature."
            ),
        )
    return engine


@router.get(
    "/content-lifecycle/environments",
    dependencies=[Depends(JWTBearer()), clm_roles.VIEW],
)
def list_environments(db: Session = Depends(get_shared_db)):
    """List the lifecycle environments along the ordered path."""
    _check_clm_module()
    rows = (
        db.query(models.SharedLifecycleEnvironment)
        .order_by(models.SharedLifecycleEnvironment.position)
        .all()
    )
    return [r.to_dict() for r in rows]


@router.get(
    "/content-lifecycle/content-views",
    dependencies=[Depends(JWTBearer()), clm_roles.VIEW],
)
def list_content_views(db: Session = Depends(get_shared_db)):
    """List the content views (with a lightweight version summary each)."""
    _check_clm_module()
    rows = (
        db.query(models.SharedContentView).order_by(models.SharedContentView.name).all()
    )
    return [_cv_summary_dict(cv) for cv in rows]


# =============================================================================
# Lifecycle Environments -- CRUD (Phase 16, Slice 1)
#
# Environments are the ordered promotion path (Library -> Dev -> Test -> Prod).
# They are platform truth (SHARED partition).  The Library is the path root /
# publish target: the very first environment created becomes the Library, it is
# always position 0, and it cannot be deleted.  Content bindings don't exist yet
# (promotion is Slice 4), so delete/reorder only guard the Library invariant.
# =============================================================================


class EnvironmentCreate(BaseModel):
    name: str
    description: Optional[str] = None


class EnvironmentUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None


class EnvironmentReorder(BaseModel):
    ordered_ids: List[str]


def _norm_name(name: Optional[str]) -> str:
    normalized = (name or "").strip()
    if not normalized:
        raise HTTPException(status_code=400, detail=_("Environment name is required"))
    if len(normalized) > 120:
        raise HTTPException(status_code=400, detail=_("Environment name is too long"))
    return normalized


def _get_env_or_404(db: Session, env_id: str):
    env = (
        db.query(models.SharedLifecycleEnvironment)
        .filter(models.SharedLifecycleEnvironment.id == env_id)
        .first()
    )
    if env is None:
        raise HTTPException(status_code=404, detail=_("Environment not found"))
    return env


@router.post(
    "/content-lifecycle/environments",
    dependencies=[Depends(JWTBearer()), clm_roles.MANAGE],
)
def create_environment(body: EnvironmentCreate, db: Session = Depends(get_shared_db)):
    """Create an environment (appended to the path; the very first one becomes
    the Library -- the publish target / path root)."""
    _check_clm_module()
    name = _norm_name(body.name)
    existing = db.query(models.SharedLifecycleEnvironment).all()
    if any(e.name == name for e in existing):
        raise HTTPException(
            status_code=409, detail=_("An environment with that name already exists")
        )
    is_first = len(existing) == 0
    env = models.SharedLifecycleEnvironment(
        name=name,
        description=body.description,
        is_library=is_first,
        position=0 if is_first else (max(e.position for e in existing) + 1),
    )
    db.add(env)
    db.commit()
    db.refresh(env)
    return env.to_dict()


@router.put(
    "/content-lifecycle/environments/{env_id}",
    dependencies=[Depends(JWTBearer()), clm_roles.MANAGE],
)
def update_environment(
    env_id: str, body: EnvironmentUpdate, db: Session = Depends(get_shared_db)
):
    """Rename / re-describe an environment (position changes via reorder)."""
    _check_clm_module()
    env = _get_env_or_404(db, env_id)
    if body.name is not None:
        name = _norm_name(body.name)
        clash = (
            db.query(models.SharedLifecycleEnvironment)
            .filter(models.SharedLifecycleEnvironment.name == name)
            .filter(models.SharedLifecycleEnvironment.id != env.id)
            .first()
        )
        if clash is not None:
            raise HTTPException(
                status_code=409,
                detail=_("An environment with that name already exists"),
            )
        env.name = name
    if body.description is not None:
        env.description = body.description
    db.commit()
    db.refresh(env)
    return env.to_dict()


@router.delete(
    "/content-lifecycle/environments/{env_id}",
    dependencies=[Depends(JWTBearer()), clm_roles.MANAGE],
)
def delete_environment(env_id: str, db: Session = Depends(get_shared_db)):
    """Delete an environment. The Library (path root) cannot be deleted."""
    _check_clm_module()
    env = _get_env_or_404(db, env_id)
    if env.is_library:
        raise HTTPException(
            status_code=400, detail=_("The Library environment cannot be deleted")
        )
    deleted_id = str(env.id)
    db.delete(env)
    db.commit()
    return {"deleted": True, "id": deleted_id}


@router.post(
    "/content-lifecycle/environments/reorder",
    dependencies=[Depends(JWTBearer()), clm_roles.MANAGE],
)
def reorder_environments(
    body: EnvironmentReorder, db: Session = Depends(get_shared_db)
):
    """Reassign the ordered path. ``ordered_ids`` must list every environment
    exactly once, and the Library must remain first (it is the path root)."""
    _check_clm_module()
    envs = db.query(models.SharedLifecycleEnvironment).all()
    by_id = {str(e.id): e for e in envs}
    if not envs or set(body.ordered_ids) != set(by_id.keys()):
        raise HTTPException(
            status_code=400,
            detail=_("ordered_ids must list every environment exactly once"),
        )
    if not by_id[body.ordered_ids[0]].is_library:
        raise HTTPException(
            status_code=400, detail=_("The Library environment must remain first")
        )
    # Two-phase so we never transiently collide on the UNIQUE(position) index:
    # park everything at high offsets, flush, then assign the final 0..n-1.
    for offset, eid in enumerate(body.ordered_ids):
        by_id[eid].position = 1000 + offset
    db.flush()
    for idx, eid in enumerate(body.ordered_ids):
        by_id[eid].position = idx
    db.commit()
    rows = (
        db.query(models.SharedLifecycleEnvironment)
        .order_by(models.SharedLifecycleEnvironment.position)
        .all()
    )
    return [r.to_dict() for r in rows]


# =============================================================================
# Content Views -- CRUD (Phase 16, Slice 2)
#
# A content view is a named selection of repository mirrors (SHARED partition).
# ``repos`` are soft refs to tenant ``mirror_repository`` rows (mirror_id) or,
# for a composite CV, intra-shared refs to component CVs. Membership is replaced
# wholesale on update. Publishing a CV (materialize -> immutable version) is
# handled in the publish section below.
# =============================================================================


class ContentViewRepoIn(BaseModel):
    mirror_id: Optional[str] = None
    component_content_view_id: Optional[str] = None
    position: int = 0


class ContentViewFilterIn(BaseModel):
    filter_type: str  # one of FILTER_TYPES
    rule_json: Optional[dict] = None  # {"packages": [...]} / {"date": "..."} / {}


class ContentViewCreate(BaseModel):
    name: str
    description: Optional[str] = None
    composite: bool = False
    keep_versions: int = DEFAULT_KEEP_VERSIONS
    repos: List[ContentViewRepoIn] = []
    filters: List[ContentViewFilterIn] = []


class ContentViewUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    keep_versions: Optional[int] = None
    repos: Optional[List[ContentViewRepoIn]] = None
    filters: Optional[List[ContentViewFilterIn]] = None


def _norm_cv_name(name: Optional[str]) -> str:
    normalized = (name or "").strip()
    if not normalized:
        raise HTTPException(status_code=400, detail=_("Content view name is required"))
    if len(normalized) > 120:
        raise HTTPException(status_code=400, detail=_("Content view name is too long"))
    return normalized


def _clamp_keep_versions(value: Optional[int]) -> int:
    """Retention override, clamped to [1, MAX_KEEP_VERSIONS] (design doc §8)."""
    if value is None:
        return DEFAULT_KEEP_VERSIONS
    return max(1, min(int(value), MAX_KEEP_VERSIONS))


def _get_cv_or_404(db: Session, cv_id: str):
    cv = (
        db.query(models.SharedContentView)
        .filter(models.SharedContentView.id == cv_id)
        .first()
    )
    if cv is None:
        raise HTTPException(status_code=404, detail=_("Content view not found"))
    return cv


def _cv_repo_rows(cv, body_repos: List[ContentViewRepoIn]):
    """Build SharedContentViewRepo rows from the request; reject empty members."""
    rows = []
    for idx, member in enumerate(body_repos):
        if not member.mirror_id and not member.component_content_view_id:
            raise HTTPException(
                status_code=400,
                detail=_("Each content-view member needs a mirror or component CV"),
            )
        rows.append(
            models.SharedContentViewRepo(
                content_view_id=cv.id,
                mirror_id=member.mirror_id,
                component_content_view_id=member.component_content_view_id,
                position=member.position if member.position else idx,
            )
        )
    return rows


def _cv_repos_list(cv) -> list:
    return [
        {
            "id": str(m.id),
            "mirror_id": str(m.mirror_id) if m.mirror_id else None,
            "component_content_view_id": (
                str(m.component_content_view_id)
                if m.component_content_view_id
                else None
            ),
            "position": m.position,
        }
        for m in sorted(cv.repos, key=lambda m: m.position)
    ]


# --- Filters (Slice 3) -------------------------------------------------------
# A CV filter (SharedContentViewFilter) narrows the published content. allow/deny
# carry {"packages": [...]}; advisory_cutoff/by_date carry {"date": "YYYY-MM-DD"};
# security_only carries no rule. advisory_cutoff/security_only need the advisory
# catalog, so creating them requires advisory_engine loaded (design doc §7 #3).


def _advisory_engine_loaded() -> bool:
    return module_loader.get_module("advisory_engine") is not None


def _validated_filter(f: ContentViewFilterIn) -> tuple:
    """Validate one filter; return (filter_type, rule_json) or raise 400."""
    ftype = (f.filter_type or "").strip()
    if ftype not in FILTER_TYPES:
        raise HTTPException(
            status_code=400, detail=_("Unknown filter type: %s") % ftype
        )
    if ftype in _ADVISORY_FILTER_TYPES and not _advisory_engine_loaded():
        raise HTTPException(
            status_code=400,
            detail=_(
                "The '%s' filter requires the Advisory engine, which is not loaded"
            )
            % ftype,
        )
    rule = f.rule_json or {}
    if ftype in (FILTER_ALLOW, FILTER_DENY):
        pkgs = rule.get("packages")
        if not isinstance(pkgs, list) or not pkgs:
            raise HTTPException(
                status_code=400,
                detail=_("The '%s' filter needs a non-empty 'packages' list") % ftype,
            )
        rule = {"packages": [str(p).strip() for p in pkgs if str(p).strip()]}
    elif ftype in (FILTER_ADVISORY_CUTOFF, FILTER_BY_DATE):
        date = str(rule.get("date") or "").strip()
        try:
            datetime.strptime(date, "%Y-%m-%d")
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail=_("The '%s' filter needs a 'date' (YYYY-MM-DD)") % ftype,
            ) from exc
        rule = {"date": date}
    else:  # security_only -- no rule payload
        rule = {}
    return ftype, rule


def _cv_filter_rows(cv, body_filters: List[ContentViewFilterIn]):
    """Validate + build SharedContentViewFilter rows (replaced wholesale)."""
    return [
        models.SharedContentViewFilter(
            content_view_id=cv.id, filter_type=ftype, rule_json=rule
        )
        for ftype, rule in (_validated_filter(f) for f in body_filters)
    ]


def _cv_filters_list(cv) -> list:
    return [
        {"id": str(f.id), "filter_type": f.filter_type, "rule_json": f.rule_json or {}}
        for f in cv.filters
    ]


def _cv_summary_dict(cv) -> dict:
    """List-view shape: base fields + counts + latest published version."""
    published = [v for v in cv.versions if v.status == CVV_PUBLISHED]
    latest = max((v.version for v in published), default=None)
    data = cv.to_dict()
    data["repo_count"] = len(cv.repos)
    data["filter_count"] = len(cv.filters)
    data["version_count"] = len(cv.versions)
    data["latest_published_version"] = latest
    return data


def _cv_detail_dict(cv) -> dict:
    """Detail-view shape: base + membership + filters + full version history."""
    data = cv.to_dict()
    data["repos"] = _cv_repos_list(cv)
    data["filters"] = _cv_filters_list(cv)
    data["versions"] = [
        v.to_dict() for v in sorted(cv.versions, key=lambda v: v.version, reverse=True)
    ]
    return data


@router.post(
    "/content-lifecycle/content-views",
    dependencies=[Depends(JWTBearer()), clm_roles.MANAGE],
)
def create_content_view(body: ContentViewCreate, db: Session = Depends(get_shared_db)):
    """Create a content view (a named selection of repository mirrors)."""
    _check_clm_module()
    name = _norm_cv_name(body.name)
    if (
        db.query(models.SharedContentView)
        .filter(models.SharedContentView.name == name)
        .first()
        is not None
    ):
        raise HTTPException(
            status_code=409, detail=_("A content view with that name already exists")
        )
    cv = models.SharedContentView(
        name=name,
        description=body.description,
        composite=bool(body.composite),
        keep_versions=_clamp_keep_versions(body.keep_versions),
    )
    db.add(cv)
    db.flush()  # assign cv.id before building the membership/filter rows
    for row in _cv_repo_rows(cv, body.repos):
        db.add(row)
    for row in _cv_filter_rows(cv, body.filters):
        db.add(row)
    db.commit()
    db.refresh(cv)
    return _cv_detail_dict(cv)


@router.get(
    "/content-lifecycle/content-views/{cv_id}",
    dependencies=[Depends(JWTBearer()), clm_roles.VIEW],
)
def get_content_view(cv_id: str, db: Session = Depends(get_shared_db)):
    """Content-view detail: membership + published-version history."""
    _check_clm_module()
    return _cv_detail_dict(_get_cv_or_404(db, cv_id))


@router.put(
    "/content-lifecycle/content-views/{cv_id}",
    dependencies=[Depends(JWTBearer()), clm_roles.MANAGE],
)
def update_content_view(
    cv_id: str, body: ContentViewUpdate, db: Session = Depends(get_shared_db)
):
    """Update a content view. ``repos``, when provided, replaces membership."""
    _check_clm_module()
    cv = _get_cv_or_404(db, cv_id)
    if body.name is not None:
        name = _norm_cv_name(body.name)
        clash = (
            db.query(models.SharedContentView)
            .filter(models.SharedContentView.name == name)
            .filter(models.SharedContentView.id != cv.id)
            .first()
        )
        if clash is not None:
            raise HTTPException(
                status_code=409,
                detail=_("A content view with that name already exists"),
            )
        cv.name = name
    if body.description is not None:
        cv.description = body.description
    if body.keep_versions is not None:
        cv.keep_versions = _clamp_keep_versions(body.keep_versions)
    if body.repos is not None:
        for existing in cv.repos:
            db.delete(existing)
        db.flush()
        for row in _cv_repo_rows(cv, body.repos):
            db.add(row)
    if body.filters is not None:
        for existing in cv.filters:
            db.delete(existing)
        db.flush()
        for row in _cv_filter_rows(cv, body.filters):
            db.add(row)
    db.commit()
    db.refresh(cv)
    return _cv_detail_dict(cv)


@router.delete(
    "/content-lifecycle/content-views/{cv_id}",
    dependencies=[Depends(JWTBearer()), clm_roles.MANAGE],
)
def delete_content_view(cv_id: str, db: Session = Depends(get_shared_db)):
    """Delete a content view (cascades to its members, filters, and versions)."""
    _check_clm_module()
    cv = _get_cv_or_404(db, cv_id)
    deleted_id = str(cv.id)
    db.delete(cv)
    db.commit()
    return {"deleted": True, "id": deleted_id}


# =============================================================================
# Publish (Phase 16, Slice 2) -- the immutability core.
#
# Publishing snapshots the CV's mirrors into an immutable, physically-
# materialized version on the mirror host, via an async agent plan (the engine
# supplies the plan-builder; the agent runs it; a result handler stamps the
# version published/failed).  The CV's filters (Slice 3) are resolved to engine
# primitives here and applied during the materialize job.
#
# Release constraint (single-mirror-host, per the design doc): every mirror in a
# content view must live on the same host; we merge each mirror's materialize
# commands into ONE plan dispatched to that host, tracked by one version row.
# =============================================================================


def _advisory_security_pkgs(shared_db: Session, package_managers) -> list:
    """Distinct package names fixed by SECURITY advisories, scoped to the CV's
    package managers (drives the security_only allow-list)."""
    query = (
        shared_db.query(models.SharedAdvisoryPackage.package_name)
        .join(
            models.SharedAdvisory,
            models.SharedAdvisoryPackage.advisory_row_id == models.SharedAdvisory.id,
        )
        .filter(models.SharedAdvisory.advisory_type == ADVISORY_TYPE_SECURITY)
    )
    if package_managers:
        query = query.filter(
            models.SharedAdvisoryPackage.package_manager.in_(list(package_managers))
        )
    return sorted({row[0] for row in query.distinct().all()})


def _advisory_after_cutoff_pkgs(
    shared_db: Session, package_managers, cutoff: str
) -> list:
    """Distinct package names fixed by advisories PUBLISHED AFTER ``cutoff``
    (drives the advisory_cutoff deny-list -- freeze content at the date)."""
    cutoff_dt = datetime.strptime(cutoff, "%Y-%m-%d")
    query = (
        shared_db.query(models.SharedAdvisoryPackage.package_name)
        .join(
            models.SharedAdvisory,
            models.SharedAdvisoryPackage.advisory_row_id == models.SharedAdvisory.id,
        )
        .filter(models.SharedAdvisory.published_date > cutoff_dt)
    )
    if package_managers:
        query = query.filter(
            models.SharedAdvisoryPackage.package_manager.in_(list(package_managers))
        )
    return sorted({row[0] for row in query.distinct().all()})


def _resolve_cv_filters(shared_db: Session, cv, package_managers) -> List[dict]:
    """Reduce the CV's stored filters to engine primitives (allow/deny/by_date),
    resolving the advisory-coupled ones against ``shared_advisory``.  A
    security_only that resolves to zero packages is SKIPPED with a loud log --
    never emit an empty allow-list, which the engine would read as 'keep nothing'
    and wipe the repo."""
    primitives: List[dict] = []
    for flt in cv.filters:
        ftype = flt.filter_type
        rule = flt.rule_json or {}
        if ftype == FILTER_ALLOW:
            primitives.append({"type": "allow", "packages": rule.get("packages", [])})
        elif ftype == FILTER_DENY:
            primitives.append({"type": "deny", "packages": rule.get("packages", [])})
        elif ftype == FILTER_BY_DATE:
            primitives.append({"type": "by_date", "date": rule.get("date")})
        elif ftype == FILTER_SECURITY_ONLY:
            names = _advisory_security_pkgs(shared_db, package_managers)
            if names:
                primitives.append({"type": "allow", "packages": names})
            else:
                logger.warning(
                    "content view %s: security_only resolved to 0 packages for %s "
                    "(no security advisories ingested?); skipping to avoid wiping "
                    "the published content",
                    cv.id,
                    sorted(package_managers),
                )
        elif ftype == FILTER_ADVISORY_CUTOFF:
            names = _advisory_after_cutoff_pkgs(
                shared_db, package_managers, rule.get("date")
            )
            if names:
                primitives.append({"type": "deny", "packages": names})
    return primitives


def _mirror_settings_or_400(tenant_db: Session):
    """Return the singleton MirrorSettings row, or raise HTTP 400 if unset.

    Keeps the gettext msgid in one place (evaluated at call time, so the active
    request locale still applies) while removing the duplicated query/None-check.
    """
    settings = tenant_db.query(models.MirrorSettings).first()
    if settings is None:
        raise HTTPException(
            status_code=400, detail=_("Mirror settings are not configured")
        )
    return settings


def _resolve_cv_publish_targets(cv, tenant_db: Session):
    """Resolve a CV's members to (host_id, mirror_root, [(mirror_config, snap)]).

    Enforces the S2 constraints loudly (never a silent skip): not composite,
    has publishable mirrors, all on one host, each with an existing snapshot.
    """
    if cv.composite:
        raise HTTPException(
            status_code=400,
            detail=_("Composite content views cannot be published yet"),
        )
    members = [m for m in cv.repos if m.mirror_id]
    if not members:
        raise HTTPException(
            status_code=400, detail=_("Content view has no repositories to publish")
        )
    settings = _mirror_settings_or_400(tenant_db)

    host_id = None
    targets = []
    for member in sorted(members, key=lambda m: m.position):
        mirror = (
            tenant_db.query(models.MirrorRepository)
            .filter(models.MirrorRepository.id == member.mirror_id)
            .first()
        )
        if mirror is None:
            raise HTTPException(
                status_code=400, detail=_("A referenced mirror no longer exists")
            )
        if mirror.host_id is None:
            raise HTTPException(
                status_code=400,
                detail=_("Mirror '%s' has no host assigned") % mirror.name,
            )
        if host_id is None:
            host_id = mirror.host_id
        elif str(mirror.host_id) != str(host_id):
            raise HTTPException(
                status_code=400,
                detail=_(
                    "All mirrors in a content view must share one host in this release"
                ),
            )
        snapshot = (
            tenant_db.query(models.MirrorSnapshot)
            .filter(models.MirrorSnapshot.repository_id == mirror.id)
            .order_by(models.MirrorSnapshot.taken_at.desc())
            .first()
        )
        if snapshot is None:
            raise HTTPException(
                status_code=400,
                detail=_(
                    "Mirror '%s' has no snapshot yet; snapshot it before publishing"
                )
                % mirror.name,
            )
        targets.append(
            (
                {"name": mirror.name, "package_manager": mirror.package_manager},
                snapshot.snapshot_id,
            )
        )
    return host_id, settings.mirror_root_path, targets


def _mirror_host(current_host, mirror):
    """Validate a mirror exists, has a host, and shares that host with the CV's
    other mirrors (design decision #1: one serving host per CV)."""
    if mirror is None:
        raise HTTPException(
            status_code=400, detail=_("A referenced mirror no longer exists")
        )
    if mirror.host_id is None:
        raise HTTPException(
            status_code=400,
            detail=_("Mirror '%s' has no host assigned") % mirror.name,
        )
    if current_host is not None and str(mirror.host_id) != str(current_host):
        raise HTTPException(
            status_code=400,
            detail=_(
                "All mirrors in a content view must share one host in this release"
            ),
        )
    return mirror.host_id


def _component_cvs(cv, shared_db: Session):
    """The component content views of a composite CV (via component refs)."""
    ids = [m.component_content_view_id for m in cv.repos if m.component_content_view_id]
    if not ids:
        return []
    return (
        shared_db.query(models.SharedContentView)
        .filter(models.SharedContentView.id.in_(ids))
        .all()
    )


def _effective_mirror_members(cv, shared_db: Session):
    """The mirror members a CV serves: its own for a regular CV, or -- for a
    composite -- its components' mirrors (deduped by id, order-preserving)."""
    if not cv.composite:
        return sorted([m for m in cv.repos if m.mirror_id], key=lambda m: m.position)
    seen, members = set(), []
    for comp in _component_cvs(cv, shared_db):
        for member in sorted(
            [r for r in comp.repos if r.mirror_id], key=lambda r: r.position
        ):
            key = str(member.mirror_id)
            if key not in seen:
                seen.add(key)
                members.append(member)
    return members


def _resolve_cv_serving_host(cv, shared_db: Session, tenant_db: Session):
    """(host_id, mirror_root, [MirrorRepository]) for a CV's single serving host.

    Lighter than ``_resolve_cv_publish_targets`` (Slice 5): promote/rollback/
    serve/repoint act on already-published content, so this does NOT require a
    snapshot -- it only resolves the host + mirror rows (which carry the
    suite/components/repoid the client-repoint plans reuse) and enforces the
    single-host invariant.  Composite CVs (Slice 6) resolve through their
    components' mirrors, so serve/repoint work uniformly."""
    members = _effective_mirror_members(cv, shared_db)
    if not members:
        raise HTTPException(
            status_code=400, detail=_("Content view has no repositories")
        )
    settings = _mirror_settings_or_400(tenant_db)
    host_id = None
    mirrors = []
    for member in members:
        mirror = (
            tenant_db.query(models.MirrorRepository)
            .filter(models.MirrorRepository.id == member.mirror_id)
            .first()
        )
        host_id = _mirror_host(host_id, mirror)
        mirrors.append(mirror)
    return host_id, settings.mirror_root_path, mirrors


def _resolve_composite_publish(cv, shared_db: Session, tenant_db: Session):
    """(host_id, mirror_root, [component]) for publishing a COMPOSITE CV (Slice 6).

    Each ``component`` is ``{"cv_id", "version", "mirrors": [{"name",
    "package_manager"}]}`` -- the newest PUBLISHED version of each component CV
    and the mirrors it carries.  All components (and the composite) must share one
    serving host."""
    settings = _mirror_settings_or_400(tenant_db)
    comps = _component_cvs(cv, shared_db)
    if not comps:
        raise HTTPException(
            status_code=400,
            detail=_("Composite content view has no component content views"),
        )
    host_id = None
    components = []
    for comp in comps:
        published = [v for v in comp.versions if v.status == CVV_PUBLISHED]
        if not published:
            raise HTTPException(
                status_code=400,
                detail=_("Component '%s' has no published version yet") % comp.name,
            )
        latest = max(published, key=lambda v: v.version)
        mirrors = []
        for member in sorted(
            [r for r in comp.repos if r.mirror_id], key=lambda r: r.position
        ):
            mirror = (
                tenant_db.query(models.MirrorRepository)
                .filter(models.MirrorRepository.id == member.mirror_id)
                .first()
            )
            host_id = _mirror_host(host_id, mirror)
            mirrors.append(
                {"name": mirror.name, "package_manager": mirror.package_manager}
            )
        if not mirrors:
            raise HTTPException(
                status_code=400,
                detail=_("Component '%s' has no repositories") % comp.name,
            )
        components.append(
            {"cv_id": str(comp.id), "version": latest.version, "mirrors": mirrors}
        )
    return host_id, settings.mirror_root_path, components


def _host_fqdn(tenant_db: Session, host_id) -> Optional[str]:
    """The serving host's FQDN (for building the content-view URL clients hit).

    Hosts live in the tenant partition; a repointed client reaches the mirror
    host by this name over plain LAN HTTP."""
    host = (
        tenant_db.query(models.Host).filter(models.Host.id == host_id).first()
        if host_id is not None
        else None
    )
    return host.fqdn if host is not None else None


def _dispatch_publish_plan(plan: dict, host_id, cv_version_id: str) -> str:
    """Enqueue the combined materialize plan and register the result correlation
    so the agent's command_result lands back on this version row."""
    from backend.services.proplus_dispatch import (
        enqueue_apply_plan,
        register_content_lifecycle_correlation,
    )

    # Large mirror trees take a while to rsync + regen metadata; give it room.
    msg_id = enqueue_apply_plan(host_id=str(host_id), plan=plan, timeout=7200)
    register_content_lifecycle_correlation(
        msg_id, "publish_materialize", str(host_id), str(cv_version_id)
    )
    return msg_id


def _build_regular_publish(engine, cv, shared_db, tenant_db, next_version):
    """Build (host_id, store_path, commands, manifest) for a non-composite CV:
    materialize each mirror snapshot, merged into one host plan."""
    host_id, mirror_root, targets = _resolve_cv_publish_targets(cv, tenant_db)
    # Advisory-coupled filters resolve against shared_advisory, scoped to PMs.
    package_managers = {mc["package_manager"] for mc, _ in targets}
    filter_primitives = _resolve_cv_filters(shared_db, cv, package_managers)
    commands: List[dict] = []
    store_parent = None
    for mirror_config, snapshot_id in targets:
        plan = engine.build_publish_materialize_plan(
            mirror_config,
            mirror_root,
            snapshot_id,
            str(cv.id),
            next_version,
            filter_primitives,
        )
        commands.extend(plan.get("commands", []))
        if store_parent is None:
            store_parent = os.path.dirname(plan.get("store_path", "")) or None

    # Phase 17.1/17.2: materialize any CAPTURED snaps + container images into the
    # same version store so they ride the air-gap ISO unchanged (each a no-op
    # unless its Pro+ engine is licensed and that content was captured).
    append_snap_materialize(commands, cv, tenant_db, mirror_root, store_parent)
    append_image_materialize(commands, cv, tenant_db, mirror_root, store_parent)
    return host_id, store_parent, commands, None


def _build_composite_publish(engine, cv, shared_db, tenant_db, next_version):
    """Build (host_id, store_path, commands, manifest) for a COMPOSITE CV (Slice
    6): compose each component's newest published version into one store, and
    record the resolved component versions in the manifest."""
    host_id, mirror_root, components = _resolve_composite_publish(
        cv, shared_db, tenant_db
    )
    package_managers = {m["package_manager"] for c in components for m in c["mirrors"]}
    filter_primitives = _resolve_cv_filters(shared_db, cv, package_managers)
    plan = engine.build_compose_materialize_plan(
        mirror_root, str(cv.id), next_version, components, filter_primitives
    )
    manifest = {
        "components": [
            {"content_view_id": c["cv_id"], "version": c["version"]} for c in components
        ]
    }
    return host_id, plan.get("store_path"), plan.get("commands", []), manifest


@router.post(
    "/content-lifecycle/content-views/{cv_id}/publish",
    dependencies=[Depends(JWTBearer())],
)
def publish_content_view(
    cv_id: str,
    shared_db: Session = Depends(get_shared_db),
    tenant_db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
):
    """Publish an immutable version of a content view (async materialize job).

    Returns the new version at status ``publishing``; the result handler flips
    it to ``published`` / ``failed`` when the mirror host finishes the plan.
    Composite CVs compose their components' newest published versions (Slice 6).
    """
    _require_role(
        current_user,
        SecurityRoles.APPLY_SOFTWARE_UPDATE,
        _("Permission denied: APPLY_SOFTWARE_UPDATE role required"),
    )
    engine = _check_clm_module()
    cv = _get_cv_or_404(shared_db, cv_id)
    next_version = 1 + max((v.version for v in cv.versions), default=0)
    builder = _build_composite_publish if cv.composite else _build_regular_publish
    host_id, store_path, commands, manifest = builder(
        engine, cv, shared_db, tenant_db, next_version
    )

    cvv = models.SharedContentViewVersion(
        content_view_id=cv.id,
        version=next_version,
        status=CVV_PUBLISHING,
        manifest=manifest,
    )
    shared_db.add(cvv)
    shared_db.flush()  # assign cvv.id before dispatch/correlation

    combined_plan = {
        "engine": "content_lifecycle_engine",
        "action": "publish_materialize",
        "cv_id": str(cv.id),
        "version": next_version,
        "commands": commands,
    }
    append_content_manifest(engine, commands, store_path)  # 28.4
    cvv.store_path = store_path
    _dispatch_publish_plan(combined_plan, host_id, str(cvv.id))
    shared_db.commit()
    shared_db.refresh(cvv)
    return cvv.to_dict()


@router.get(
    "/content-lifecycle/content-views/{cv_id}/versions",
    dependencies=[Depends(JWTBearer()), clm_roles.VIEW],
)
def list_content_view_versions(cv_id: str, db: Session = Depends(get_shared_db)):
    """List a content view's versions, newest first (drives the version history
    + the in-flight publish spinner)."""
    _check_clm_module()
    cv = _get_cv_or_404(db, cv_id)
    return [
        v.to_dict() for v in sorted(cv.versions, key=lambda v: v.version, reverse=True)
    ]
