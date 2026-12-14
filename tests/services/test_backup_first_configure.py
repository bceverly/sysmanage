# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A new host's first configure (production milsurpmonitor, 2026-10-31).

A host may refuse its first job files (its repository not made yet); once a
newer version is accepted, the refusal of the old one is history rather than
a failed job, and Prepare -- which runs on the storage host -- must not wait
for the host at all."""

# pylint: disable=redefined-outer-name,unused-argument

import json

import pytest
from fastapi import HTTPException

from backend.api import backups as api
from backend.persistence import models
from backend.services import backup_jobs as jobs
from backend.services import backup_results as results
from backend.services import backup_views as views
from tests.services.test_backup_results import (  # noqa: F401  # pylint: disable=unused-import
    _setup,
    sent,
)
from tests.test_backups_api import MANAGER

REFUSAL = "the repository is not made yet"


def _new_host(session):
    s = _setup(session, storage_acked=0)
    s.policy.host_acked_version = 0
    session.commit()
    return s


def _configure_runs(session, s, host_id):
    return (
        session.query(models.BackupRun)
        .filter(
            models.BackupRun.policy_id == s.policy.id,
            models.BackupRun.host_id == host_id,
            models.BackupRun.action == jobs.CONFIGURE,
        )
        .order_by(models.BackupRun.queued_at)
        .all()
    )


def _version(run):
    return json.loads(run.parameters).get("config_version")


def test_a_refusal_of_an_already_superseded_version_is_hidden_and_resent(session, sent):
    s = _new_host(session)
    old = jobs.queue_configure(session, s.policy, s.target, s.host, "host")
    s.policy.config_version = 2  # the policy changed meanwhile
    session.flush()
    results.record_command_result(
        session, {"command_id": old.command_id, "success": False, "error": REFUSAL}
    )
    assert old.dismissed_at is not None
    assert [_version(r) for r in _configure_runs(session, s, s.host.id)] == [1, 2]


def test_a_current_refusal_stays_visible(session, sent):
    s = _new_host(session)
    run = jobs.queue_configure(session, s.policy, s.target, s.host, "host")
    results.record_command_result(
        session, {"command_id": run.command_id, "success": False, "error": REFUSAL}
    )
    assert run.status == "failed" and run.dismissed_at is None


@pytest.mark.asyncio
async def test_prepare_needs_only_the_storage_side(session, sent):
    s = _new_host(session)
    s.policy.storage_acked_version = 1
    session.commit()
    out = api.backup_now(
        str(s.host.id), api.RunBody(action="prepare"), session, MANAGER
    )
    assert out["action"] == "prepare"
    assert sent[-1][0] == str(s.nas.id)
    with pytest.raises(HTTPException) as caught:
        api.backup_now(str(s.host.id), api.RunBody(action="capture"), session, MANAGER)
    assert caught.value.status_code == 409


@pytest.mark.asyncio
async def test_prepare_still_waits_for_the_storage_side(session, sent):
    s = _new_host(session)
    with pytest.raises(HTTPException) as caught:
        api.backup_now(str(s.host.id), api.RunBody(action="prepare"), session, MANAGER)
    assert caught.value.status_code == 409


def test_the_policy_view_says_when_storage_needs_preparing(session, sent):
    s = _new_host(session)
    assert views.policy_dict(s.policy)["needs_prepare"] is False  # nothing reported
    s.policy.storage_audit = json.dumps(
        [{"code": "repository_made", "level": "error", "params": {}}]
    )
    assert views.policy_dict(s.policy)["needs_prepare"] is True
    s.policy.storage_audit = json.dumps(
        [{"code": "repository_made", "level": "ok", "params": {}}]
    )
    assert views.policy_dict(s.policy)["needs_prepare"] is False


@pytest.mark.asyncio
async def test_a_prepare_names_its_repository_and_account(session, sent):
    """The agent's root helper refuses a signed prepare whose repository or
    account differs from its request; the server must name both, built the
    way the agent builds them (storage path + repository dir)."""
    import posixpath  # pylint: disable=import-outside-toplevel

    s = _new_host(session)
    s.policy.storage_acked_version = 1
    session.commit()
    api.backup_now(str(s.host.id), api.RunBody(action="prepare"), session, MANAGER)
    params = sent[-1][2]
    assert params["action"] == "prepare"
    target = jobs.target_of(session, s.policy)
    assert params["repository"] == posixpath.normpath(
        posixpath.join(target.storage_path, jobs.policy_repo_dir(s.policy, s.host))
    )
    assert params["service_account"] == (
        target.service_account or jobs.DEFAULT_SERVICE_ACCOUNT
    )
