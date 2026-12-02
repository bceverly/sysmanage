# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Recovery at scale against the REAL Enterprise ``backup_ops_engine``
(ROADMAP 27.2): the facts the server gathers mean what the engine says."""

# pylint: disable=redefined-outer-name,unused-argument

from datetime import timedelta

import pytest

from backend.persistence import models
from backend.services import backup_jobs as jobs
from backend.services import backup_pxe as pxe
from backend.services import backup_readiness as readiness
from backend.services import backup_recovery as recovery
from tests.services.test_backup_clone import _lab
from tests.services.test_backup_recovery_pxe import MAC, _nic, _source


@pytest.fixture
def ops_engine():
    from tests._engine_loader import (  # pylint: disable=import-outside-toplevel
        require_engine,
    )

    eng = require_engine("backup_ops_engine")
    if not hasattr(eng, "rebuild_refusal"):
        pytest.skip("backup_ops_engine predates recovery at scale")
    return eng


def test_a_drill_is_never_held_and_a_rebuild_always_is(ops_engine):
    assert ops_engine.needs_approval(recovery.DRILL, True, {}) is False
    for kind in (recovery.REBUILD, recovery.RESTORE_TO, recovery.MIGRATE):
        assert ops_engine.needs_approval(kind, True, {}) is True
        assert ops_engine.needs_approval(kind, False, {}) is False


def test_the_servers_rebuild_facts_refuse_a_live_host_on_another_machine(
    session, ops_engine
):
    s = _lab(session)
    source = _source(session)
    body = {"snapshot": s.snapshot, "install_source_id": str(source.id), "mac": MAC}
    s.host.last_access = jobs.now()
    session.commit()
    facts = pxe.rebuild_facts(session, s.host, s.policy, s.target, body)
    assert ops_engine.rebuild_refusal(facts) == "source_alive"
    _nic(session, s.host, MAC)  # its own machine: a reinstall, allowed
    facts = pxe.rebuild_facts(session, s.host, s.policy, s.target, body)
    assert ops_engine.rebuild_refusal(facts) is None


def test_a_passing_drill_proves_the_host_ready(session, ops_engine):
    s = _lab(session)
    good = jobs.now() - timedelta(hours=1)
    session.add(models.BackupRun(
        policy_id=s.policy.id, host_id=s.host.id, action="capture", status="ok",
        queued_at=good, finished_at=good, requested_by="x",
    ))  # fmt: skip
    rec = recovery.create(session, recovery.DRILL, s.host, state="probing",
                          requested_by="x")  # fmt: skip
    recovery.move(rec, recovery.DONE)
    session.commit()
    verdict = ops_engine.assess_readiness(
        readiness.facts(session, s.policy), jobs.now()
    )
    assert verdict["state"] == "ready" and verdict["proof"]["kind"] == "drill"
