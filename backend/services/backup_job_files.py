# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Which job files a backup job runs with (ROADMAP 27.4 lab, 2026-12-04).

A host runs a capture with the job files it last ACCEPTED, not with the
policy as the server has it now.  Two lab findings came from taking "it has
accepted some job files" for "it has these":

* the first capture after a pool host's key was made started before the
  encrypted repository's job files reached the host and before the storage
  host had prepared that repository: it failed (404, a critical alert), and
  over NFS the same race could write the first backup in the clear;
* "Back up now" right after encryption was turned on ran the OLD job files:
  138 MB unencrypted into the old repository, which the catalog recorded as
  the new, encrypted one.

So a capture is dispatched only once the host has acknowledged the policy's
CURRENT ``config_version`` -- the version its job files carry, encryption
included -- the storage host has too wherever it can be told, and no prepare
of a new repository is owed (``capture_hold``); until then "Back up now"
waits as a request.  Each capture's run records the repository and the
encryption it was dispatched for, the agent reports the ones its job file
had when it started, and the catalog records that: a snapshot is in the
encrypted repository only when it was written there.

A prune records the keep rules it ran with, so new keep rules (or a released
legal hold) prune on their own, without waiting for a capture -- one a
tenant over its quota cannot take (``retention_changed``).
"""

import json
import logging
import re
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from backend.persistence import models
from backend.services import backup_jobs as jobs

logger = logging.getLogger(__name__)

# Why a capture waits (the "Back up now" reply's ``reason``).
JOB_FILES = "job_files"
STORAGE_JOB_FILES = "storage_job_files"
REPOSITORY = "repository"
CAPTURE, PRUNE = "capture", "prune"
# A prune queued before the storage host had the current job files: what it
# ran with is not known, so the next pass prunes again once it has them.
STALE = "stale"
_REPO_DIR = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,254}$")


def _storage_can_be_told(storage: Optional[models.Host]) -> bool:
    return (
        storage is not None
        and storage.approval_status == "approved"
        and bool(storage.active)
        and jobs.equipped(storage)[0]
    )


def _storage_behind(db: Session, policy, target) -> bool:
    """The storage host, which can be told, has not accepted the current job
    files: its grants and export for the repository are in them.  One that
    cannot be told now (offline) holds nothing back, as before."""
    if target is None or jobs.is_self(policy, target):
        return False
    if (policy.storage_acked_version or 0) >= (policy.config_version or 0):
        return False
    return _storage_can_be_told(jobs.storage_host(db, target))


def capture_hold(db: Session, policy, target=None) -> Optional[str]:
    """Why a capture must not start yet, or None when it may."""
    if (policy.host_acked_version or 0) < (policy.config_version or 0):
        return JOB_FILES
    if _storage_behind(db, policy, target or jobs.target_of(db, policy)):
        return STORAGE_JOB_FILES
    if jobs.awaiting_prepare(db, policy):
        return REPOSITORY
    return None


def run_record(policy, action: str, record: Optional[Dict[str, Any]]):
    """What a run keeps (never sent) about the job files it was queued
    under: a prepare's address, a capture's repository and encryption, a
    prune's keep rules."""
    if action == jobs.PREPARE:
        return dict(record or {}, client_address=policy.storage_client_address)
    if action == CAPTURE:
        return dict(
            record or {},
            job_files={
                "version": policy.host_acked_version,
                "repository_dir": policy.repository_dir,
                "encrypted": jobs.encrypted(policy),
            },
        )
    if action == PRUNE:
        current = (policy.storage_acked_version or 0) >= (policy.config_version or 0)
        return dict(record or {}, keep=jobs.prune_keep(policy) if current else STALE)
    return record


def _parameters(run: Optional[models.BackupRun]) -> Dict[str, Any]:
    try:
        value = json.loads(run.parameters) if run and run.parameters else {}
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def retention_changed(db: Session, policy) -> bool:
    """The storage host has the current job files, and the last good prune
    ran with other keep rules: prune now, capture or not.  A prune from
    before runs recorded their rules is taken as current."""
    if (policy.storage_acked_version or 0) < (policy.config_version or 0):
        return False  # the new rules have not reached it yet
    last = jobs.latest_run(db, policy.id, PRUNE, statuses=("ok",))
    params = _parameters(last)
    if "keep" not in params:
        return False
    return params["keep"] != jobs.prune_keep(policy)


def _reported(result: Dict[str, Any]) -> Optional[str]:
    """The repository the agent's job file named when the capture started."""
    job = result.get("job") if isinstance(result, dict) else None
    where = job.get("repo_dir") if isinstance(job, dict) else None
    return where if isinstance(where, str) and _REPO_DIR.match(where) else None


def captured_repository(
    db: Session, policy, run: models.BackupRun, result: Dict[str, Any]
) -> Optional[str]:
    """Where a capture wrote its snapshot, as a snapshot row names it (None =
    the host's default directory): what the agent reported, else what the
    run was dispatched for, else the policy's current repository."""
    host = db.get(models.Host, policy.host_id)
    where = _reported(result)
    if where is None:
        dispatched = _parameters(run).get("job_files")
        if not isinstance(dispatched, dict):
            return policy.repository_dir
        where = dispatched.get("repository_dir")
    if host is not None and where == jobs.repo_dir(host):
        where = None
    if where != policy.repository_dir:
        logger.error(
            "Backup capture %s for policy %s wrote snapshot %s into repository "
            "%s, not the current %s (older job files)%s; recorded where it is",
            run.id, policy.id, run.snapshot, where or "(default)",
            policy.repository_dir or "(default)",
            ": it is NOT encrypted" if jobs.encrypted(policy) else "",
        )  # fmt: skip
    return where
