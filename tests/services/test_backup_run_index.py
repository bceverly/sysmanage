# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The run index answers latest_run exactly as the per-call query does, from
one query (the backups summary asked ~165 times for 15 hosts on prod,
2026-12-21)."""

import itertools
import json
import uuid
from datetime import datetime, timedelta

from sqlalchemy import event

from backend.persistence import models
from backend.services import backup_jobs as jobs
from backend.services import backup_run_index
from tests.services.test_backup_results import _setup

T0 = datetime(2026, 12, 1, 3, 0)
ACTIONS = ("capture", "snapshots", "estimate", "verify")
STATUSES = ("ok", "failed", "running", "queued", "incomplete")
ASKED = (None, ("ok",), ("ok", "incomplete"), ("running", "queued"), ("failed",))


def _run(session, policy, host_id, action, status, at):
    session.add(
        models.BackupRun(
            id=uuid.uuid4(), policy_id=policy.id, host_id=host_id, action=action,
            status=status, queued_at=at, finished_at=at, result=json.dumps({}),
        )  # fmt: skip
    )


def _seed(session):
    setup = _setup(session)
    host, policy = setup.host, setup.policy
    for i, (action, status) in enumerate(itertools.product(ACTIONS[:3], STATUSES)):
        for k in range(3):
            _run(
                session,
                policy,
                host.id,
                action,
                status,
                T0 + timedelta(hours=i, minutes=7 * k),
            )
    session.flush()
    return policy


def test_the_index_gives_the_same_answers_as_the_query(session):
    policy = _seed(session)
    plain = {
        (a, s): jobs.latest_run(session, policy.id, a, statuses=s)
        for a in ACTIONS
        for s in ASKED
    }
    with backup_run_index.run_index(session):
        indexed = {
            (a, s): jobs.latest_run(session, policy.id, a, statuses=s)
            for a in ACTIONS
            for s in ASKED
        }
        # another policy and an action with no runs: nothing
        assert jobs.latest_run(session, uuid.uuid4(), "capture") is None
    assert indexed == plain
    assert plain[("verify", None)] is None and plain[("capture", None)] is not None


def test_inside_the_index_latest_run_makes_no_queries(session):
    policy = _seed(session)
    queries = []
    engine = session.get_bind()

    def seen(*_args):
        queries.append(1)

    with backup_run_index.run_index(session):
        event.listen(engine, "before_cursor_execute", seen)
        try:
            for a, s in itertools.product(ACTIONS, ASKED):
                jobs.latest_run(session, policy.id, a, statuses=s)
        finally:
            event.remove(engine, "before_cursor_execute", seen)
    assert not queries


def test_the_index_is_only_for_its_own_block(session):
    policy = _seed(session)
    with backup_run_index.run_index(session):
        pass
    queries = []
    engine = session.get_bind()

    def seen(*_args):
        queries.append(1)

    event.listen(engine, "before_cursor_execute", seen)
    try:
        jobs.latest_run(session, policy.id, "capture")
    finally:
        event.remove(engine, "before_cursor_execute", seen)
    assert queries  # after the block, latest_run queries again
