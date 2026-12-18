# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""What one federation site may write at its coordinator (ROADMAP 28.4).

The coordinator's ingest routes (Pro+ ``federation_controller_engine``)
authenticate a site by its own sync bearer and its pinned signing
certificate, and refuse a bearer that names another site in the URL.
These helpers are the other half: everything a batch writes is scoped to
that authenticated site, and every batch is bounded, so a compromised site
can neither touch another site's rows nor fill the coordinator.

  * :func:`ingest_host_directory_batch` -- at most
    ``MAX_HOST_DIRECTORY_ENTRIES`` rows; a row naming a host another site
    owns is skipped (``upsert_host_directory_entry`` refuses it).
  * :func:`apply_site_command_results` -- at most
    ``MAX_COMMAND_RESULTS`` results; a result for a command dispatched to a
    different site is reported exactly like an unknown command id, so a site
    learns nothing about other sites' commands and cannot complete, fail or
    annotate them.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Tuple
from uuid import UUID

from sqlalchemy.orm import Session

from backend.persistence.models.federation import FederationDispatchedCommand
from backend.services import federation_dispatch_service as dispatch_svc
from backend.services import federation_rollup_service as rollup_svc

logger = logging.getLogger(__name__)

# A site ships its whole directory once a day (and deltas in between); the
# largest sites in the design are tens of thousands of hosts.  nginx caps a
# request at 32 MB, which is about this many rows.
MAX_HOST_DIRECTORY_ENTRIES = 100_000
# One drain batch is at most 100 queue entries; each carries its results.
MAX_COMMAND_RESULTS = 10_000
# A command's result summary as stored at the coordinator.
MAX_RESULT_SUMMARY_LENGTH = 65_536


class BatchTooLargeError(ValueError):
    """A site sent more rows in one request than the coordinator accepts."""


def _check_batch(rows: Any, limit: int, label: str) -> List[Any]:
    """``rows`` as a list, refusing a non-list or one over ``limit``."""
    if not isinstance(rows, list):
        raise ValueError(f"{label} must be a list")
    if len(rows) > limit:
        raise BatchTooLargeError(
            f"{label} holds {len(rows)} rows; at most {limit} are accepted"
        )
    return rows


def _directory_row(session: Session, site_id: Any, raw: Any) -> bool:
    """Upsert one directory row for ``site_id``; False when it is skipped."""
    if not isinstance(raw, dict):
        return False
    host_id = raw.get("host_id")
    fqdn = raw.get("fqdn")
    if not host_id or not fqdn:
        return False
    fields = {
        key: raw.get(key)
        for key in (
            "ipv4",
            "ipv6",
            "public_ip",
            "os_family",
            "os_version",
            "platform",
            "status",
            "tags_json",
            "geo_country_code",
            "geo_subdivision_code",
            "geo_city",
            "geo_latitude",
            "geo_longitude",
        )
    }
    try:
        # The upsert validates and checks ownership before it changes
        # anything, so a refused row leaves the session untouched.
        rollup_svc.upsert_host_directory_entry(
            session, site_id=site_id, host_id=host_id, fqdn=fqdn, **fields
        )
    except (ValueError, TypeError):
        # One bad row never sinks the batch; ownership refusals are logged
        # by the upsert itself.
        return False
    return True


def ingest_host_directory_batch(session: Session, site_id: Any, entries: Any) -> int:
    """Upsert a site's host-directory rows; returns how many were written.

    Raises ``ValueError`` (``BatchTooLargeError``) for a batch that is not a
    list or is over ``MAX_HOST_DIRECTORY_ENTRIES``.  Caller commits.
    """
    rows = _check_batch(entries or [], MAX_HOST_DIRECTORY_ENTRIES, "entries")
    return sum(1 for raw in rows if _directory_row(session, site_id, raw))


def _summary_text(value: Any) -> Any:
    """A result summary as bounded text (``None`` passes through)."""
    if value is None:
        return None
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    return text[:MAX_RESULT_SUMMARY_LENGTH]


def _command_of_site(session: Session, site_id: Any, command_id: Any):
    """The dispatched command if it targets ``site_id``, else ``None``."""
    try:
        cid = command_id if isinstance(command_id, UUID) else UUID(str(command_id))
        sid = site_id if isinstance(site_id, UUID) else UUID(str(site_id))
    except (ValueError, TypeError, AttributeError):
        return None
    cmd = session.get(FederationDispatchedCommand, cid)
    if cmd is None or cmd.target_site_id != sid:
        if cmd is not None:
            logger.warning(
                "Federation command result: site %s reported command %s, which "
                "was dispatched to site %s; refused",
                sid,
                cid,
                cmd.target_site_id,
            )
        return None
    return cmd


def _apply_one(session: Session, site_id: Any, raw: Any, skipped: List[Dict]) -> bool:
    """Advance one command from a site's result row; False when skipped."""
    if not isinstance(raw, dict):
        return False
    command_id = raw.get("command_id")
    new_status = raw.get("status")
    if not command_id or not isinstance(new_status, str) or not new_status:
        return False
    cmd = _command_of_site(session, site_id, command_id)
    if cmd is None:
        skipped.append({"command_id": str(command_id)[:64], "reason": "not_found"})
        return False
    try:
        dispatch_svc.update_command_status(
            session,
            cmd.id,
            new_status=new_status,
            result_summary=_summary_text(raw.get("result_summary")),
        )
    except dispatch_svc.InvalidDispatchStateError as exc:
        logger.warning("Federation command %s result skipped: %s", cmd.id, exc)
        skipped.append({"command_id": str(cmd.id), "reason": "invalid_state"})
        return False
    return True


def apply_site_command_results(
    session: Session, site_id: Any, results: Any
) -> Tuple[int, List[Dict[str, Any]]]:
    """Apply a site's command results to the commands dispatched TO it.

    Returns ``(updated, skipped)``; ``skipped`` holds ``{command_id,
    reason}`` per refused row (``not_found`` covers another site's command
    too).  Raises ``ValueError`` for a batch that is not a list or is over
    ``MAX_COMMAND_RESULTS``.  Caller commits.
    """
    rows = _check_batch(results or [], MAX_COMMAND_RESULTS, "results")
    skipped: List[Dict[str, Any]] = []
    updated = sum(1 for raw in rows if _apply_one(session, site_id, raw, skipped))
    return updated, skipped
