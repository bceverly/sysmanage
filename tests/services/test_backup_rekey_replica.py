# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""An off-site copy brought onto the post-quantum key after its source's
rekey (restate 6.0.0.10 copy_rewrap): the copy's grant takes the rekey only
where its proxy can, each snapshot is copied again, what was staged is put
in place on the off-site storage host, and a du and a check confirm it."""

# pylint: disable=redefined-outer-name,protected-access,unused-argument,unused-import
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from backend.api import backups_rekey as api
from backend.persistence import models
from backend.services import backup_jobs as jobs
from backend.services import backup_rekey as rekey
from backend.services import backup_rekey_replica as rewrap
from backend.services import backup_replicas as replicas
from tests.services.test_backup_pq_signing_rekey import (  # noqa: F401
    _ready,
    loaded,
)
from tests.services.test_backup_replicas import (  # noqa: F401
    TOKEN,
    _ack,
    _finish,
    _offsite,
    _runs,
    _snapshot,
)
from tests.services.test_backup_results import (  # noqa: F401
    _setup,
    sent,
)

OLD = ("20261120T010000Z", "20261121T010000Z")
ADMIN = SimpleNamespace(id=1, userid="admin@example.com", has_role=lambda _r: True)
VIEWER = SimpleNamespace(id=2, userid="v@example.com", has_role=lambda _r: False)


def _rekeyed_copy(session, s, holder=("keep_snapshot", rewrap.HOLDER_ABILITY),
                  source=(rewrap.SOURCE_ABILITY,)):  # fmt: skip
    """A rekeyed policy whose off-site copy holds two older snapshots."""
    _ready(session, s)
    s.policy.storage_abilities = json.dumps(
        ["sign", "replica_copy", rekey.STORAGE_ABILITY, *source]
    )
    s.policy.rekey_requested_at = jobs.now() - timedelta(hours=2)
    s.policy.rekey_checked_at = jobs.now() - timedelta(hours=1)
    session.commit()
    for name in OLD:
        _snapshot(session, s, name)
    jobs.queue_configure(session, s.policy, s.target, s.host, "storage")
    session.commit()
    row = replicas.rows(session, s.policy)[0]
    _ack(session, _runs(session, jobs.CONFIGURE)[-1],
         {"copy_tokens": {str(row.id): TOKEN}})  # fmt: skip
    replicas.configure_pending(session)
    session.commit()
    _ack(session, _runs(session, "off_configure")[-1], {"abilities": list(holder)})
    row.snapshots = json.dumps(list(OLD))  # the copy holds them already
    session.commit()
    _finish(session, _runs(session, "off_prepare")[-1])
    for copy in _runs(session, "copy"):  # nothing it lacks: none should run
        assert copy.status not in jobs.PENDING
    return row


def _grant(sent):
    return sent[-1][2]["target"]["proxy"]["grants"][0]


def test_the_copy_shows_as_still_on_the_old_keys_until_brought_across(
    session, sent, loaded
):
    s = _offsite(session, _setup(session))
    row = _rekeyed_copy(session, s)
    view = rekey.state(session, s.policy)["replicas"]
    assert [v["state"] for v in view] == [rewrap.OLD_KEYS]
    assert view[0]["total"] == 2 and view[0]["done"] == 0
    assert rewrap.grant(row, s.policy) == {}  # no rekey in the grant yet


def test_what_is_missing_says_what_to_upgrade(session, sent, loaded):
    s = _offsite(session, _setup(session))
    row = _rekeyed_copy(session, s, source=())
    assert rewrap.unavailable(session, s.policy, row) == "source_restate"
    s2 = _offsite(session, _setup(session))
    row2 = _rekeyed_copy(session, s2, holder=("keep_snapshot",))
    assert rewrap.unavailable(session, s2.policy, row2) == "replica_restate"
    assert rekey.state(session, s2.policy)["replicas"][0]["state"] == rewrap.UNAVAILABLE
    s2.policy.rekey_checked_at = None
    assert rewrap.unavailable(session, s2.policy, row2) == "not_rekeyed"
    with pytest.raises(rewrap.RewrapRefused) as refused:
        rewrap.request(session, s2.policy, row2, jobs.now())
    assert refused.value.code == "not_rekeyed"


def test_bringing_the_copy_across_end_to_end(session, sent, loaded):
    s = _offsite(session, _setup(session))
    row = _rekeyed_copy(session, s)
    rewrap.request(session, s.policy, row, jobs.now())
    session.commit()
    assert rewrap.phase(session, s.policy, row) == rewrap.WAITING
    # 1. The off-site grant takes the rekey to the policy's PQ key id.
    replicas.configure_pending(session)
    session.commit()
    assert _grant(sent)["operations"] == ["append", "rekey"]
    assert _grant(sent)["rekey_to"] == ["0011223344556677"]
    _ack(session, _runs(session, "off_configure")[-1],
         {"abilities": ["keep_snapshot", rewrap.HOLDER_ABILITY]})  # fmt: skip
    # 2. Each snapshot the copy holds is copied again, oldest first.
    replicas.tick(session, jobs.now())
    session.commit()
    copy = _runs(session, "copy")[-1]
    assert str(copy.host_id) == str(s.nas.id)
    assert json.loads(copy.parameters)["rewrap"] is True
    assert sent[-1][2]["snapshot"] == OLD[0]
    _finish(session, copy, copy={"snapshot": OLD[0], "rewrapped": 40, "staged": 3})
    copy = _runs(session, "copy")[-1]
    assert sent[-1][2]["snapshot"] == OLD[1]
    assert rewrap.phase(session, s.policy, row) == rewrap.COPYING
    _finish(session, copy, copy={"snapshot": OLD[1], "rewrapped": 2, "staged": 0})
    assert row.rewrap_staged == 3
    # 3. What the off-site proxy staged goes in place there, as root.
    apply = _runs(session, rewrap.APPLY)[-1]
    assert str(apply.host_id) == str(s.nas2.id)
    assert sent[-1][2] == {"run_id": str(apply.id), "policy_id": str(row.id),
                           "action": "rekey_apply",
                           "client": f"replica-{row.id}"}  # fmt: skip
    assert rewrap.phase(session, s.policy, row) == rewrap.APPLYING
    _finish(session, apply, files=3, failed=0)
    # 4. A du that finds every file post-quantum, then a keyless check.
    du = _runs(session, "off_du")[-1]
    _finish(session, du, du={"bytes": 9, "snapshots": [{"name": n} for n in OLD],
                             "wrapping": "post-quantum", "post_quantum_files": 90,
                             "openpgp_files": 0, "unreadable_files": 0})  # fmt: skip
    check = _runs(session, "off_check")[-1]
    assert rewrap.phase(session, s.policy, row) == rewrap.CONFIRMING
    _finish(session, check)
    assert row.rewrap_checked_at is not None
    assert rewrap.phase(session, s.policy, row) == rewrap.DONE
    view = rekey.state(session, s.policy)["replicas"][0]
    assert view["state"] == rewrap.DONE and view["done"] == 2
    assert view["wrapping"]["wrapping"] == "post-quantum"
    # The rekey leaves the copy's grant again.
    replicas.configure_pending(session)
    session.commit()
    assert _grant(sent)["operations"] == ["append"] and "rekey_to" not in _grant(sent)


def test_a_refused_file_stops_it_and_asking_again_goes_on(session, sent, loaded):
    s = _offsite(session, _setup(session))
    row = _rekeyed_copy(session, s)
    rewrap.request(session, s.policy, row, jobs.now())
    row.acked_version = row.config_version  # the grant is there
    session.commit()
    rewrap.advance(session, row)
    session.commit()
    _finish(session, _runs(session, "copy")[-1], copy={"snapshot": OLD[0]})
    copy = _runs(session, "copy")[-1]
    copy.message = "packs/ab.tar: there already, and not the same"
    _finish(session, copy, "failed")
    assert rewrap.phase(session, s.policy, row) == rewrap.COPY_FAILED
    view = rekey.state(session, s.policy)["replicas"][0]
    assert "not the same" in (view["message"] or "")
    assert len(_runs(session, "copy")) == 2  # no retry loop
    rewrap.request(session, s.policy, row, jobs.now() + timedelta(seconds=1))
    row.acked_version = row.config_version
    session.commit()
    rewrap.advance(session, row)
    session.commit()
    assert sent[-1][2]["snapshot"] == OLD[1]  # the first one is not copied again


def test_a_du_still_mixed_is_shown_not_called_done(session, sent, loaded):
    s = _offsite(session, _setup(session))
    row = _rekeyed_copy(session, s)
    row.snapshots = json.dumps([])  # nothing to copy again: straight to the du
    rewrap.request(session, s.policy, row, jobs.now())
    row.acked_version = row.config_version
    session.commit()
    rewrap.advance(session, row)
    session.commit()
    _finish(session, _runs(session, "off_du")[-1],
            du={"snapshots": [], "wrapping": "mixed", "openpgp_files": 4})  # fmt: skip
    assert rewrap.phase(session, s.policy, row) == rewrap.STILL_MIXED
    assert _runs(session, "off_check") == []
    assert row.rewrap_checked_at is None


def _to_the_du(session, s, staged=0):
    """Brought across with nothing left to copy; ``staged`` files to apply."""
    row = _rekeyed_copy(session, s)
    row.snapshots = json.dumps([])
    rewrap.request(session, s.policy, row, jobs.now())
    row.rewrap_staged = staged
    row.acked_version = row.config_version
    session.commit()
    rewrap.advance(session, row)
    session.commit()
    if staged:
        _finish(session, _runs(session, rewrap.APPLY)[-1], files=staged, failed=0)
    return row


@pytest.mark.parametrize("du", [
    {"wrapping": "post-quantum", "openpgp_files": 0},  # an older du: unproven
    {"wrapping": "post-quantum", "openpgp_files": 0, "unreadable_files": 2},
    {"wrapping": "none", "openpgp_files": 0, "unreadable_files": 0},  # encrypted
], ids=["no_unreadable_count", "unreadable", "none_but_encrypted"])  # fmt: skip
def test_only_a_du_with_every_file_post_quantum_and_readable_counts(
    session, sent, loaded, du
):
    s = _offsite(session, _setup(session))
    row = _to_the_du(session, s)
    _finish(session, _runs(session, "off_du")[-1], du={"snapshots": [], **du})
    assert rewrap.phase(session, s.policy, row) == rewrap.STILL_MIXED
    assert _runs(session, "off_check") == []
    assert row.rewrap_checked_at is None


def test_none_counts_only_for_an_unencrypted_repository(session, sent, loaded):
    s = _offsite(session, _setup(session))
    _ready(session, s)
    du = SimpleNamespace(status="ok", result=json.dumps(
        {"du": {"wrapping": "none", "unreadable_files": 0}}))  # fmt: skip
    assert rewrap._whole(s.policy, du) is False  # encrypted: passphrase-only
    s.policy.encrypt_public_key = None
    assert rewrap._whole(s.policy, du) is True
    assert rewrap._whole(None, du) is False


def test_mixed_after_an_apply_says_staged_and_asking_again_applies_again(
    session, sent, loaded
):
    s = _offsite(session, _setup(session))
    row = _to_the_du(session, s, staged=2)
    _finish(session, _runs(session, "off_du")[-1],
            du={"snapshots": [], "wrapping": "mixed", "openpgp_files": 2,
                "unreadable_files": 0})  # fmt: skip
    view = rekey.state(session, s.policy)["replicas"][0]
    assert view["state"] == rewrap.STILL_MIXED
    assert view["mixed"] == {"staged": 2, "extra_snapshots": []}
    applies = len(_runs(session, rewrap.APPLY))
    rewrap.request(session, s.policy, row, jobs.now())
    row.acked_version = row.config_version
    session.commit()
    rewrap.advance(session, row)
    session.commit()
    assert len(_runs(session, rewrap.APPLY)) == applies + 1  # the apply again
    _finish(session, _runs(session, rewrap.APPLY)[-1], files=2, failed=0)
    assert _runs(session, "off_du")[-1].status in jobs.PENDING  # then a du again


def test_mixed_names_the_snapshots_the_source_no_longer_has(session, sent, loaded):
    s = _offsite(session, _setup(session))
    _to_the_du(session, s)
    gone = "20261001T010000Z"
    _finish(session, _runs(session, "off_du")[-1],
            du={"snapshots": [{"name": gone}], "wrapping": "mixed",
                "openpgp_files": 5, "unreadable_files": 0})  # fmt: skip
    view = rekey.state(session, s.policy)["replicas"][0]
    assert view["state"] == rewrap.STILL_MIXED
    assert view["mixed"] == {"staged": 0, "extra_snapshots": [gone]}


def test_an_older_offsite_proxy_never_gets_the_rekey_grant_keys(session, sent, loaded):
    s = _offsite(session, _setup(session))
    row = _rekeyed_copy(session, s)
    rewrap.request(session, s.policy, row, jobs.now())
    row.abilities = json.dumps(["keep_snapshot"])  # its restate went older
    assert rewrap.grant(row, s.policy) == {}


COST_SEEN = api.FollowUpBody(confirm_cost=True)


def test_the_api_needs_manage_backups_and_audits(session, sent, loaded):
    s = _offsite(session, _setup(session))
    row = _rekeyed_copy(session, s)
    across = api.rekey_replica_across
    with pytest.raises(HTTPException) as hidden:
        across(str(s.host.id), str(row.id), COST_SEEN, session, VIEWER)
    assert hidden.value.status_code == 403
    with pytest.raises(HTTPException) as missing:
        across(str(s.host.id), "nope", COST_SEEN, session, ADMIN)
    assert missing.value.status_code == 404
    # The cost is stated first (28.5): nothing starts without its confirmation.
    with pytest.raises(HTTPException) as unconfirmed:
        across(str(s.host.id), str(row.id), None, session, ADMIN)
    assert unconfirmed.value.status_code == 409
    view = rewrap.view(session, s.policy)[0]
    assert (
        view["cost"]["early_deletion_usd"] == 0.0 and view["cost"]["across_files"] >= 1
    )
    assert view["fresh_reason"] == "across"  # it can be brought across
    state = across(str(s.host.id), str(row.id), COST_SEEN, session, ADMIN)
    assert state["replicas"][0]["state"] == rewrap.WAITING
    with pytest.raises(HTTPException) as busy:
        across(str(s.host.id), str(row.id), COST_SEEN, session, ADMIN)
    assert busy.value.status_code == 409


def test_a_copy_that_cannot_be_brought_across_starts_afresh(session, sent, loaded):
    s = _offsite(session, _setup(session))
    row = _rekeyed_copy(session, s, holder=("keep_snapshot",))  # older off-site restate
    old_dir = row.repo_dir
    assert rewrap.unavailable(session, s.policy, row) == "replica_restate"
    assert rewrap.fresh_unavailable(session, s.policy, row) is None
    body = api.FollowUpBody(confirm_cost=True, fresh=True)
    api.rekey_replica_across(str(s.host.id), str(row.id), body, session, ADMIN)
    assert row.repo_dir.startswith(old_dir + replicas.FRESH_MARK)
    assert row.prepared_at is None and replicas.names(row.snapshots) == []
    assert replicas.fresh_base(row.repo_dir) == old_dir
    assert replicas.repository_of(row, s.policy, s.host) == jobs.CURRENT
    assert replicas.fresh_base("hosts/web-pqsomething") == "hosts/web-pqsomething"


def test_every_rewrap_action_fits_the_run_column():
    assert len(rewrap.APPLY) <= 16
