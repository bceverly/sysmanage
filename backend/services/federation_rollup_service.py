# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Federation rollup ingestion service (Phase 12.1.D).

Coordinator-side helpers that accept upstream sync pushes from a
site server and write them into the rollup tables (hosts, compliance,
vulnerabilities, backup status) plus the host-directory tier.  The Pro+ ``federation_controller_engine``
exposes inbound REST endpoints that call these helpers; the OSS
layer owns the domain logic + validation + dedup-on-replay.

Architectural notes (see ROADMAP §12 "Data Architecture"):

  * ``federation_host_directory`` is the *hot* table -- one row per
    host fleet-wide.  ``upsert_host_directory_entry`` writes it via
    an explicit "SELECT existing, then INSERT or UPDATE" path that
    works on both PostgreSQL and SQLite without dialect-specific
    INSERT-ON-CONFLICT syntax.
  * Rollup snapshot tables (``federation_host_rollup``,
    ``federation_compliance_rollup``, ``federation_vulnerability_rollup``)
    are append-only.  A retention sweeper (Phase 12.1 followup)
    prunes old rows; reads on the Sites page always pick the latest
    per (site_id [, baseline]).
  * Dedup on replay is the site's responsibility (the site sends
    each delta with a ``dedup_key`` and the coordinator stores
    monotonic ``mtime`` on the directory row); the rollup service
    just trusts incoming payloads and writes them.  If the same
    delta is replayed, the upsert is idempotent at the host-directory
    level (mtime is updated to whatever the site sent), and rollup
    snapshots just get a duplicate row with the same data -- the
    "latest" query still returns one result.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID

from sqlalchemy import delete, desc, select
from sqlalchemy.orm import Session

from backend.persistence.models.federation import (
    FederationBackupRollup,
    FederationComplianceRollup,
    FederationHostDirectory,
    FederationHostRollup,
    FederationSite,
    FederationVulnerabilityRollup,
)
from backend.services.federation_site_service import record_sync

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------


class FederationRollupError(Exception):
    """Base class for rollup ingestion errors."""


class UnknownSiteError(FederationRollupError, LookupError):
    """Raised when a sync payload references a site_id that doesn't
    exist (or is in ``status='removed'``).  Distinct from
    :class:`SiteNotFoundError` only because we want to surface it
    differently in audit logs."""


class HostOwnedByOtherSiteError(FederationRollupError, ValueError):
    """Raised when a site reports a host that another site owns.

    Host ids are minted by the site that registered the host, so the same
    id under a second site is either a restored copy of a site database or
    a compromised site trying to take over (or deface) another site's
    directory rows.  Either way the coordinator keeps the owner it has
    (ROADMAP 28.4); the engine skips the row and the operator sees the log.
    """


# ---------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------


def _utcnow_naive() -> datetime:
    """Naive UTC timestamp -- matches every other federation column."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _coerce_uuid(value: Any) -> UUID:
    """UUID coercion that accepts ``UUID`` or its string form."""
    if isinstance(value, UUID):
        return value
    if isinstance(value, str):
        return UUID(value)
    raise ValueError(f"Expected UUID or str, got {type(value).__name__}")


def _require_site(session: Session, site_id: Any) -> FederationSite:
    """Look up an existing (non-removed) site, raise on miss."""
    uid = _coerce_uuid(site_id)
    site = session.get(FederationSite, uid)
    if site is None:
        raise UnknownSiteError(f"No federation site with id={uid}")
    if site.status == "removed":
        raise UnknownSiteError(
            f"Federation site {uid} is removed; rollups for it are not accepted."
        )
    return site


def _json_or_none(value: Any) -> Optional[str]:
    """Serialize ``value`` to JSON; pass ``None`` through unchanged.

    Used by columns ending in ``_json`` whose callers pass native
    Python dicts / lists.  Keeps the JSON-shape contract in one
    place -- every column that stores a JSON document goes through
    this helper.
    """
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


# ---------------------------------------------------------------------
# Host directory tier (upsert)
# ---------------------------------------------------------------------


# Columns the site's host-delta sync is allowed to overwrite on a
# directory row.  Anything else (``host_id``, ``site_id``, ``mtime``)
# is managed by the upsert logic itself.
_HOST_DIR_FIELDS = frozenset(
    {
        "fqdn",
        "ipv4",
        "ipv6",
        "public_ip",
        "os_family",
        "os_version",
        "platform",
        "status",
        "last_seen",
        "tags_json",
        "geo_country_code",
        "geo_subdivision_code",
        "geo_city",
        "geo_latitude",
        "geo_longitude",
    }
)


# Longest value each text column of a directory row takes (the column sizes);
# a longer one is refused rather than left for the database to reject the
# whole batch with.
_HOST_DIR_TEXT_LIMITS = {
    "fqdn": 255,
    "ipv4": 45,
    "ipv6": 45,
    "public_ip": 45,
    "os_family": 64,
    "os_version": 64,
    "platform": 64,
    "status": 32,
    "tags_json": 65536,
    "geo_country_code": 2,
    "geo_subdivision_code": 10,
    "geo_city": 200,
}
_HOST_DIR_COORDINATES = {"geo_latitude": 90.0, "geo_longitude": 180.0}


def _check_host_directory_value(key: str, value: Any) -> None:
    """Refuse one directory value that does not fit its column."""
    limit = _HOST_DIR_TEXT_LIMITS.get(key)
    if limit is not None and (not isinstance(value, str) or len(value) > limit):
        raise ValueError(f"{key} must be text of at most {limit} characters")
    bound = _HOST_DIR_COORDINATES.get(key)
    if bound is not None and (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not -bound <= value <= bound
    ):
        raise ValueError(f"{key} must be a number between -{bound} and {bound}")
    if key == "last_seen" and not isinstance(value, datetime):
        raise ValueError("last_seen must be a datetime")


def _check_host_directory_fields(fqdn: Any, fields: Dict[str, Any]) -> None:
    """Refuse a directory row whose values do not fit its columns."""
    if not isinstance(fqdn, str) or not fqdn.strip():
        raise ValueError("fqdn is required for a host directory entry")
    unknown = set(fields) - _HOST_DIR_FIELDS
    if unknown:
        raise ValueError(f"Unknown host-directory fields: {sorted(unknown)}")
    for key, value in {"fqdn": fqdn, **fields}.items():
        if value is not None:
            _check_host_directory_value(key, value)


def upsert_host_directory_entry(
    session: Session,
    *,
    site_id: Any,
    host_id: Any,
    fqdn: str,
    mtime: Optional[datetime] = None,
    **fields: Any,
) -> FederationHostDirectory:
    """Insert-or-update one row in ``federation_host_directory``.

    ``site_id`` and ``host_id`` together are the natural key; on an
    INSERT we set both, on UPDATE only the per-host columns change.
    The site may move a host between status / OS versions / IPs many
    times a day; the upsert pattern keeps the row count bounded at
    1-per-host instead of growing unbounded log style.

    ``mtime`` defaults to "now" but the site can pass an explicit
    timestamp -- useful when replaying buffered offline deltas so
    the coordinator's ``mtime`` reflects when the change actually
    happened at the site, not when the coordinator received it.

    Unknown kwargs raise ``ValueError`` (whitelist approach mirrors
    ``update_site``).
    """
    _check_host_directory_fields(fqdn, fields)
    site = _require_site(session, site_id)
    host_uid = _coerce_uuid(host_id)
    now = mtime or _utcnow_naive()

    entry = session.get(FederationHostDirectory, host_uid)
    if entry is None:
        entry = FederationHostDirectory(
            host_id=host_uid,
            site_id=site.id,
            fqdn=fqdn.strip(),
            mtime=now,
        )
        session.add(entry)
    else:
        # A site writes only its own rows (ROADMAP 28.4).  This used to
        # move the row to whichever site reported it last, so any site
        # could take over -- and rewrite -- every other site's hosts by
        # naming their ids.  A host that really moves re-registers at its
        # new site under a new id.
        if entry.site_id != site.id:
            logger.warning(
                "Federation host directory: site %s reported host %s, which "
                "belongs to site %s; refused",
                site.id,
                host_uid,
                entry.site_id,
            )
            raise HostOwnedByOtherSiteError(
                f"Host {host_uid} belongs to another federation site"
            )
        entry.fqdn = fqdn.strip()
        entry.mtime = now

    for key, value in fields.items():
        setattr(entry, key, value)
    return entry


def get_host_directory_entry(
    session: Session, host_id: Any
) -> Optional[FederationHostDirectory]:
    """Look up one directory row by host_id; ``None`` on miss."""
    return session.get(FederationHostDirectory, _coerce_uuid(host_id))


def delete_host_directory_entry(session: Session, host_id: Any) -> bool:
    """Remove a directory row when the agent deactivates / is removed
    at the originating site.  Returns True if a row was deleted."""
    entry = get_host_directory_entry(session, host_id)
    if entry is None:
        return False
    session.delete(entry)
    return True


# ---------------------------------------------------------------------
# Rollup snapshots (append-only)
# ---------------------------------------------------------------------


# What one rollup snapshot may carry: a site reports counts, not lists, so
# these are generous and exist only so one site cannot fill the coordinator.
MAX_BREAKDOWN_KEYS = 500
MAX_TOP_CVE_IDS = 100
_MAX_LABEL_LENGTH = 64


def _check_breakdown(label: str, value: Any) -> None:
    """A breakdown is at most ``MAX_BREAKDOWN_KEYS`` short labels -> counts."""
    if value is None:
        return
    if not isinstance(value, dict) or len(value) > MAX_BREAKDOWN_KEYS:
        raise ValueError(
            f"{label} must be a map of at most {MAX_BREAKDOWN_KEYS} entries"
        )
    for key, count in value.items():
        if not isinstance(key, str) or len(key) > _MAX_LABEL_LENGTH:
            raise ValueError(f"{label} keys must be short text")
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ValueError(f"{label} values must be non-negative whole numbers")


def _check_cve_ids(value: Any) -> None:
    """At most ``MAX_TOP_CVE_IDS`` short identifiers."""
    if value is None:
        return
    if not isinstance(value, list) or len(value) > MAX_TOP_CVE_IDS:
        raise ValueError(f"top_cve_ids must be a list of at most {MAX_TOP_CVE_IDS}")
    for item in value:
        if not isinstance(item, str) or len(item) > _MAX_LABEL_LENGTH:
            raise ValueError("top_cve_ids entries must be short text")


def record_host_rollup_snapshot(
    session: Session,
    *,
    site_id: Any,
    host_count: int,
    active_count: int,
    os_breakdown: Optional[Dict[str, int]] = None,
    status_breakdown: Optional[Dict[str, int]] = None,
    snapshot_at: Optional[datetime] = None,
    update_site_host_count: bool = True,
) -> FederationHostRollup:
    """Append one ``federation_host_rollup`` row from a site's sync.

    ``host_count`` is also cached onto the parent ``FederationSite``
    row by default -- the Sites page card needs it and avoiding the
    JOIN through the rollup table keeps the page fast.  Pass
    ``update_site_host_count=False`` for tests that exercise the
    rollup row independently.
    """
    if host_count < 0 or active_count < 0:
        raise ValueError("host_count and active_count must be non-negative")
    _check_breakdown("os_breakdown", os_breakdown)
    _check_breakdown("status_breakdown", status_breakdown)
    if active_count > host_count:
        raise ValueError(
            f"active_count ({active_count}) cannot exceed host_count ({host_count})"
        )
    site = _require_site(session, site_id)
    row = FederationHostRollup(
        site_id=site.id,
        snapshot_at=snapshot_at or _utcnow_naive(),
        host_count=host_count,
        active_count=active_count,
        os_breakdown_json=_json_or_none(os_breakdown),
        status_breakdown_json=_json_or_none(status_breakdown),
    )
    session.add(row)
    _prune_series(session, FederationHostRollup, site_id=site.id)
    if update_site_host_count:
        site.host_count = host_count
        # A successful rollup ingestion implies the site is talking
        # to us -- refresh ``last_sync_*`` so the Sites page traffic
        # light agrees with reality.
        record_sync(session, site.id, success=True, host_count=host_count)
    return row


def record_compliance_rollup_snapshot(
    session: Session,
    *,
    site_id: Any,
    baseline: str,
    score_percent: Optional[float],
    hosts_in_scope: int,
    hosts_compliant: int,
    hosts_noncompliant: int,
    snapshot_at: Optional[datetime] = None,
) -> FederationComplianceRollup:
    """Append one compliance-snapshot row for a (site, baseline) pair."""
    if not isinstance(baseline, str) or not baseline.strip():
        raise ValueError("baseline is required (e.g. 'cis', 'stig')")
    if len(baseline.strip()) > _MAX_LABEL_LENGTH:
        raise ValueError("baseline must be at most 64 characters")
    if hosts_in_scope < 0 or hosts_compliant < 0 or hosts_noncompliant < 0:
        raise ValueError("host counts must be non-negative")
    if hosts_compliant + hosts_noncompliant > hosts_in_scope:
        raise ValueError(
            "hosts_compliant + hosts_noncompliant cannot exceed hosts_in_scope"
        )
    if score_percent is not None and not 0.0 <= score_percent <= 100.0:
        raise ValueError(f"score_percent must be in [0, 100]; got {score_percent}")
    site = _require_site(session, site_id)
    row = FederationComplianceRollup(
        site_id=site.id,
        baseline=baseline.strip(),
        snapshot_at=snapshot_at or _utcnow_naive(),
        score_percent=score_percent,
        hosts_in_scope=hosts_in_scope,
        hosts_compliant=hosts_compliant,
        hosts_noncompliant=hosts_noncompliant,
    )
    session.add(row)
    _prune_series(
        session,
        FederationComplianceRollup,
        site_id=site.id,
        baseline=baseline.strip(),
    )
    return row


def record_vulnerability_rollup_snapshot(
    session: Session,
    *,
    site_id: Any,
    critical_count: int = 0,
    high_count: int = 0,
    medium_count: int = 0,
    low_count: int = 0,
    affected_host_count: int = 0,
    top_cve_ids: Optional[List[str]] = None,
    snapshot_at: Optional[datetime] = None,
) -> FederationVulnerabilityRollup:
    """Append one CVE-exposure snapshot row for a site."""
    for label, value in (
        ("critical_count", critical_count),
        ("high_count", high_count),
        ("medium_count", medium_count),
        ("low_count", low_count),
        ("affected_host_count", affected_host_count),
    ):
        if value < 0:
            raise ValueError(f"{label} must be non-negative; got {value}")
    _check_cve_ids(top_cve_ids)
    site = _require_site(session, site_id)
    row = FederationVulnerabilityRollup(
        site_id=site.id,
        snapshot_at=snapshot_at or _utcnow_naive(),
        critical_count=critical_count,
        high_count=high_count,
        medium_count=medium_count,
        low_count=low_count,
        affected_host_count=affected_host_count,
        top_cve_ids_json=_json_or_none(top_cve_ids),
    )
    session.add(row)
    _prune_series(session, FederationVulnerabilityRollup, site_id=site.id)
    return row


# A site names at most this many hosts needing attention.
MAX_BACKUP_ATTENTION_HOSTS = 10
# ... and reports at most this many of its backup targets (27.3).
MAX_BACKUP_TARGETS = 20


def _text_or_none(value: Any, limit: int = 255) -> Optional[str]:
    return str(value)[:limit] if value not in (None, "") else None


def _backup_targets(value: Any) -> Optional[List[Dict[str, Any]]]:
    """A site's targets as reported: names, use and health only.  None from
    a site too old to report them."""
    if value is None:
        return None
    if not isinstance(value, list):
        raise ValueError("targets must be a list")
    found = []
    for entry in value[:MAX_BACKUP_TARGETS]:
        if not isinstance(entry, dict):
            continue
        used = entry.get("used_percent")
        found.append(
            {
                "name": _text_or_none(entry.get("name")),
                "location": _text_or_none(entry.get("location")),
                "is_default": bool(entry.get("is_default")),
                "hosts": max(0, int(entry.get("hosts") or 0)),
                "problem": bool(entry.get("problem")),
                "used_percent": (
                    float(used) if isinstance(used, (int, float)) else None
                ),
            }
        )
    return found


def _when(value: Any) -> Optional[datetime]:
    """An ISO timestamp from a site (aware or naive) as naive UTC."""
    if value in (None, ""):
        return None
    when = datetime.fromisoformat(str(value))
    if when.tzinfo is not None:
        when = when.astimezone(timezone.utc).replace(tzinfo=None)
    return when


def record_backup_rollup_snapshot(
    session: Session,
    *,
    site_id: Any,
    body: Dict[str, Any],
    snapshot_at: Optional[datetime] = None,
) -> FederationBackupRollup:
    """Append one backup STATUS snapshot for a site (Phase 27.1).  ``body``
    is the site's ``backup_rollup`` payload; only counts, sizes, times and a
    short list of hosts needing attention are kept -- backup data never
    reaches the coordinator.  Raises ``ValueError`` on a malformed body."""
    counts = {}
    for label in (
        "hosts_with_policy",
        "attention_count",
        "never_backed_up",
        "repository_bytes",
    ):
        value = int(body.get(label) or 0)
        if value < 0:
            raise ValueError(f"{label} must be non-negative; got {value}")
        counts[label] = value
    hosts = body.get("attention_hosts") or []
    if not isinstance(hosts, list):
        raise ValueError("attention_hosts must be a list")
    attention = [
        {
            key: (str(entry.get(key)) if entry.get(key) is not None else None)
            for key in ("host_id", "fqdn", "status", "last_good_at")
        }
        for entry in hosts[:MAX_BACKUP_ATTENTION_HOSTS]
        if isinstance(entry, dict)
    ]
    site = _require_site(session, site_id)
    row = FederationBackupRollup(
        site_id=site.id,
        snapshot_at=snapshot_at or _utcnow_naive(),
        configured=bool(body.get("configured")),
        target_problem=bool(body.get("target_problem")),
        oldest_last_good_at=_when(body.get("oldest_last_good_at")),
        status_counts_json=_json_or_none(_int_map(body.get("status_counts"))),
        verification_counts_json=_json_or_none(
            _int_map(body.get("verification_counts"))
        ),
        attention_hosts_json=_json_or_none(attention),
        readiness_counts_json=_json_or_none(_int_map(body.get("readiness_counts"))),
        targets_json=_json_or_none(_backup_targets(body.get("targets"))),
        **counts,
    )
    session.add(row)
    _prune_series(session, FederationBackupRollup, site_id=site.id)
    return row


def _int_map(value: Any) -> Optional[Dict[str, int]]:
    """``{name: count}`` from a site, or ValueError."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("expected an object of counts")
    return {str(key): int(count) for key, count in value.items()}


def backup_rollup_dict(row: Optional[FederationBackupRollup]) -> Optional[Dict]:
    """The latest backup snapshot as the Sites page shows it."""
    if row is None:
        return None
    return {
        "configured": row.configured,
        "target_problem": row.target_problem,
        "hosts_with_policy": row.hosts_with_policy,
        "attention_count": row.attention_count,
        "never_backed_up": row.never_backed_up,
        "repository_bytes": row.repository_bytes,
        "oldest_last_good_at": (
            row.oldest_last_good_at.isoformat() if row.oldest_last_good_at else None
        ),
        "status_counts": _loads(row.status_counts_json) or {},
        "verification_counts": _loads(row.verification_counts_json) or {},
        "attention_hosts": _loads(row.attention_hosts_json) or [],
        # None: the site has no restore readiness (no Enterprise engine).
        "readiness_counts": _loads(row.readiness_counts_json),
        # None: the site is too old to report its targets (27.3).
        "targets": _loads(row.targets_json),
        "snapshot_at": row.snapshot_at.isoformat() if row.snapshot_at else None,
    }


def _loads(value: Optional[str]) -> Any:
    return json.loads(value) if value else None


# ---------------------------------------------------------------------
# Retention sweeper (the append-only rollup tables would grow forever
# otherwise -- see the module docstring's "retention sweeper" note).
# ---------------------------------------------------------------------

# How many snapshots to keep per series (per site, or per (site, baseline)
# for compliance).  Generous enough to preserve trend history; bounded so
# a long-running coordinator's rollup tables can't grow without limit.
DEFAULT_ROLLUP_RETENTION = 90


def _prune_series(
    session: Session,
    model: Any,
    *,
    site_id: Any,
    baseline: Optional[str] = None,
    keep: int = DEFAULT_ROLLUP_RETENTION,
) -> int:
    """Delete all but the newest ``keep`` snapshots for one series.

    Called opportunistically after each ingest so growth stays bounded
    without a separate background tick.  Idempotent: re-running once the
    series is already at/under ``keep`` deletes nothing.  Returns the
    number of rows pruned.  A query here autoflushes the just-added row,
    so it is counted among the kept newest.
    """
    if keep <= 0:
        return 0
    stmt = select(model.id).where(model.site_id == site_id)
    if baseline is not None:
        stmt = stmt.where(model.baseline == baseline)
    stmt = stmt.order_by(desc(model.snapshot_at), desc(model.id))
    ids = list(session.execute(stmt).scalars().all())
    stale = ids[keep:]
    if not stale:
        return 0
    session.execute(delete(model).where(model.id.in_(stale)))
    return len(stale)


def prune_rollups(
    session: Session,
    *,
    keep_per_series: int = DEFAULT_ROLLUP_RETENTION,
    older_than_days: Optional[int] = None,
) -> Dict[str, int]:
    """Explicit retention sweep across ALL sites and all four rollup
    series.  ``keep_per_series`` bounds each series by count; when
    ``older_than_days`` is also given, snapshots older than that cutoff
    are removed too (count-keep applied first so a slow-syncing site
    still retains its latest snapshot regardless of age).

    Idempotent and dialect-neutral (plain ORM ``delete``/``select``;
    no SQLite/PostgreSQL-specific SQL).  Returns per-table prune counts.
    Caller commits.
    """
    counts = {"host": 0, "compliance": 0, "vulnerability": 0, "backup": 0}

    # Count-bounded prune, per series.  Compliance is per (site, baseline).
    for site_id in session.execute(select(FederationSite.id)).scalars().all():
        counts["host"] += _prune_series(
            session, FederationHostRollup, site_id=site_id, keep=keep_per_series
        )
        counts["vulnerability"] += _prune_series(
            session,
            FederationVulnerabilityRollup,
            site_id=site_id,
            keep=keep_per_series,
        )
        counts["backup"] += _prune_series(
            session, FederationBackupRollup, site_id=site_id, keep=keep_per_series
        )
        baselines = (
            session.execute(
                select(FederationComplianceRollup.baseline)
                .where(FederationComplianceRollup.site_id == site_id)
                .distinct()
            )
            .scalars()
            .all()
        )
        for baseline in baselines:
            counts["compliance"] += _prune_series(
                session,
                FederationComplianceRollup,
                site_id=site_id,
                baseline=baseline,
                keep=keep_per_series,
            )

    if older_than_days is not None and older_than_days > 0:
        cutoff = _utcnow_naive() - timedelta(days=older_than_days)
        for key, model in (
            ("host", FederationHostRollup),
            ("compliance", FederationComplianceRollup),
            ("vulnerability", FederationVulnerabilityRollup),
            ("backup", FederationBackupRollup),
        ):
            result = session.execute(delete(model).where(model.snapshot_at < cutoff))
            counts[key] += result.rowcount or 0

    return counts


# ---------------------------------------------------------------------
# Latest-snapshot lookups (drive the Sites page card + dashboards)
# ---------------------------------------------------------------------


def get_latest_host_rollup(
    session: Session, site_id: Any
) -> Optional[FederationHostRollup]:
    """Return the most recent host rollup for ``site_id``, or ``None``."""
    uid = _coerce_uuid(site_id)
    return (
        session.execute(
            select(FederationHostRollup)
            .where(FederationHostRollup.site_id == uid)
            .order_by(desc(FederationHostRollup.snapshot_at))
            .limit(1)
        )
        .scalars()
        .first()
    )


def get_latest_compliance_rollup(
    session: Session, site_id: Any, *, baseline: str
) -> Optional[FederationComplianceRollup]:
    """Return the most recent compliance row for ``(site_id, baseline)``."""
    uid = _coerce_uuid(site_id)
    return (
        session.execute(
            select(FederationComplianceRollup)
            .where(
                FederationComplianceRollup.site_id == uid,
                FederationComplianceRollup.baseline == baseline,
            )
            .order_by(desc(FederationComplianceRollup.snapshot_at))
            .limit(1)
        )
        .scalars()
        .first()
    )


def get_latest_vulnerability_rollup(
    session: Session, site_id: Any
) -> Optional[FederationVulnerabilityRollup]:
    """Return the most recent vulnerability rollup row for a site."""
    uid = _coerce_uuid(site_id)
    return (
        session.execute(
            select(FederationVulnerabilityRollup)
            .where(FederationVulnerabilityRollup.site_id == uid)
            .order_by(desc(FederationVulnerabilityRollup.snapshot_at))
            .limit(1)
        )
        .scalars()
        .first()
    )


def get_latest_backup_rollup(
    session: Session, site_id: Any
) -> Optional[FederationBackupRollup]:
    """Return the most recent backup status snapshot for a site (27.1)."""
    uid = _coerce_uuid(site_id)
    return (
        session.execute(
            select(FederationBackupRollup)
            .where(FederationBackupRollup.site_id == uid)
            .order_by(desc(FederationBackupRollup.snapshot_at))
            .limit(1)
        )
        .scalars()
        .first()
    )


def get_dashboard_rollup(session: Session, site_id: Any) -> Tuple[
    Optional[FederationHostRollup],
    List[FederationComplianceRollup],
    Optional[FederationVulnerabilityRollup],
]:
    """One-shot read for the Sites-page card: latest host + every
    latest-per-baseline compliance + latest vulnerability rollup.

    Returns a tuple so the engine's router can pack it into one
    JSON envelope without three round-trips.  The compliance list
    is intentionally unbounded (one row per baseline) -- sites
    typically evaluate against 1-3 baselines so unbounded is fine.
    """
    uid = _coerce_uuid(site_id)
    latest_host = get_latest_host_rollup(session, uid)
    # Per-baseline latest: one row per distinct baseline, picking
    # the highest ``snapshot_at`` for each.  Done as a Python-side
    # group rather than a window function so SQLite (no ROW_NUMBER
    # in older versions) keeps working.
    all_rows = (
        session.execute(
            select(FederationComplianceRollup)
            .where(FederationComplianceRollup.site_id == uid)
            .order_by(
                FederationComplianceRollup.baseline,
                desc(FederationComplianceRollup.snapshot_at),
            )
        )
        .scalars()
        .all()
    )
    latest_per_baseline: Dict[str, FederationComplianceRollup] = {}
    for row in all_rows:
        if row.baseline not in latest_per_baseline:
            latest_per_baseline[row.baseline] = row
    latest_vuln = get_latest_vulnerability_rollup(session, uid)
    return latest_host, list(latest_per_baseline.values()), latest_vuln


# Numeric per-site columns summed into the enterprise-wide totals.
_CROSS_SITE_TOTAL_KEYS = (
    "host_count",
    "active_count",
    "critical_count",
    "high_count",
    "medium_count",
    "low_count",
)


def _resolve_report_sites(
    session: Session, site_ids: Optional[List[Any]]
) -> List[FederationSite]:
    """The sites a cross-site report covers: the requested ids (existing
    only), or every enrolled site when none are given."""
    if site_ids:
        uids = [_coerce_uuid(s) for s in site_ids]
        return [
            site
            for site in (session.get(FederationSite, u) for u in uids)
            if site is not None
        ]
    return list(
        session.execute(
            select(FederationSite).where(FederationSite.status == "enrolled")
        )
        .scalars()
        .all()
    )


def _worst_compliance(compliance) -> Optional[Dict[str, Any]]:
    """The lowest-scoring baseline (ignoring null scores), or None."""
    scored = [c for c in compliance if c.score_percent is not None]
    if not scored:
        return None
    worst = min(scored, key=lambda c: c.score_percent)
    return {"baseline": worst.baseline, "score_percent": worst.score_percent}


def _cross_site_report_row(session: Session, site: FederationSite) -> Dict[str, Any]:
    """One per-site row for the federated report (latest rollups)."""
    host, compliance, vuln = get_dashboard_rollup(session, site.id)
    return {
        "site_id": str(site.id),
        "site_name": site.name,
        "host_count": host.host_count if host else site.host_count,
        "active_count": host.active_count if host else 0,
        "worst_compliance": _worst_compliance(compliance),
        "critical_count": vuln.critical_count if vuln else 0,
        "high_count": vuln.high_count if vuln else 0,
        "medium_count": vuln.medium_count if vuln else 0,
        "low_count": vuln.low_count if vuln else 0,
        "last_sync_at": site.last_sync_at,
    }


def get_cross_site_report(
    session: Session,
    site_ids: Optional[List[Any]] = None,
) -> Dict[str, Any]:
    """Aggregate the latest rollups across sites for the federated Reports
    facet (Phase 12.3).

    ``site_ids`` restricts the report to those sites; ``None`` (or an empty
    list) reports on every *enrolled* site.  Returns one row per site (host
    counts, worst compliance baseline, CVE-severity counts) plus
    enterprise-wide totals so the UI can render a cross-site table without
    N round-trips.  Read-only -- safe from any report context.
    """
    rows = [
        _cross_site_report_row(session, site)
        for site in _resolve_report_sites(session, site_ids)
    ]
    totals: Dict[str, int] = {"site_count": len(rows)}
    for key in _CROSS_SITE_TOTAL_KEYS:
        totals[key] = sum(row.get(key) or 0 for row in rows)
    return {"sites": rows, "totals": totals}
