# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The storage host's append-only audit on the server (24.1 / 24.5): stored
from configure replies and storage job results, summarized into the
target's warnings -- host-wide once, per repository with its hosts."""

# pylint: disable=redefined-outer-name,unused-import

import json

from backend.persistence import models
from backend.services import backup_jobs as jobs
from backend.services import backup_results as results
from backend.services import backup_storage_audit as audit
from backend.services import backup_views as views
from tests.services.test_backup_results import (  # noqa: F401  # fixture
    _host,
    _result,
    _setup,
    sent,
)

BAD = [
    {"code": "proxy_running", "level": "error", "params": {}},
    {"code": "proxy_grants", "level": "error", "params": {}},
    {
        "code": "append_only_layout",
        "level": "warning",
        "params": {"unprotected_files": 9},
    },
    {"code": "service_account", "level": "ok", "params": {}},
    {"code": 7, "level": "error"},  # junk: dropped
]
# What an agent from before 28.10 still reports: never shown.
NFS_FINDINGS = [
    {"code": "nfs_local_locks", "level": "error", "params": {}},
    {"code": "export_shared", "level": "error", "params": {"exports": ["/srv/b"]}},
]


def test_the_storage_configuration_names_the_account_and_no_export(session):
    s = _setup(session)
    s.host.ipv4 = "192.168.4.196"
    config = jobs.storage_configuration(s.policy, s.target, s.host)
    assert "client_address" not in config["target"]  # 28.10: no export
    assert config["target"]["service_account"] == "restate"
    s.target.service_account = "backup"
    assert (
        jobs.storage_configuration(s.policy, s.target, s.host)["target"][
            "service_account"
        ]
        == "backup"
    )


def test_a_storage_configure_reply_stores_the_audit(session, sent):
    s = _setup(session, storage_acked=0)
    run = jobs.queue_configure(session, s.policy, s.target, s.host, "storage")
    results.record_command_result(session, {
        "command_id": run.command_id, "success": True,
        "result": {"storage_fs": {}, "storage_audit": BAD},
    })  # fmt: skip
    stored = json.loads(s.policy.storage_audit)
    assert [f["code"] for f in stored] == [
        "proxy_running", "proxy_grants", "append_only_layout", "service_account"
    ]  # fmt: skip
    assert s.policy.storage_audit_at is not None


def test_a_storage_job_result_refreshes_the_audit_but_a_host_result_does_not(
    session, sent
):
    s = _setup(session)
    prune = jobs.queue_run(session, s.policy, s.nas.id, "prune")
    payload = _result(prune)
    payload["storage_audit"] = [
        {"code": "repository_made", "level": "ok", "params": {}}
    ]
    results.record_result(session, s.nas.id, payload)
    assert json.loads(s.policy.storage_audit)[0]["code"] == "repository_made"
    capture = jobs.queue_run(session, s.policy, s.host.id, "capture")
    payload = _result(capture, snapshot="a1")
    payload["storage_audit"] = BAD  # a backed-up host cannot speak for storage
    results.record_result(session, s.host.id, payload)
    assert json.loads(s.policy.storage_audit)[0]["code"] == "repository_made"


def test_the_target_summarizes_audits_worst_first(session):
    s = _setup(session)
    s.policy.storage_audit = json.dumps(BAD[:4] + NFS_FINDINGS)
    other = _host(session, fqdn="db.lab")
    session.add(models.BackupPolicy(
        id=__import__("uuid").uuid4(), host_id=other.id, target_id=s.target.id,
        enabled=True, interval_hours=24, keep_last=14, check_interval_days=7,
        quiesce=False, config_version=1, host_acked_version=1, storage_acked_version=1,
        created_at=s.policy.created_at, updated_at=s.policy.updated_at,
        storage_audit=json.dumps([
            {"code": "proxy_running", "level": "error", "params": {}},
            {"code": "append_only_layout", "level": "warning", "params": {}},
        ]),
    ))  # fmt: skip
    session.commit()
    summary = audit.summarize(session, s.target)
    assert summary["proxy_running"]["hosts"] == []  # host-wide: once
    assert sorted(summary["append_only_layout"]["hosts"]) == sorted(
        [str(s.host.id), str(other.id)]
    )
    assert "service_account" not in summary  # ok findings are not warnings
    # NFS findings from an older agent are dropped (28.10).
    assert "nfs_local_locks" not in summary and "export_shared" not in summary
    target = views.target_dict(s.target, session)
    tail = [w for w in target["warnings"] if w.startswith("audit_")]
    assert tail == ["audit_proxy_grants", "audit_proxy_running",
                    "audit_append_only_layout"]  # fmt: skip
    assert target["problem"] is True


def test_prepare_storage_leads_until_what_it_makes_is_there(session):
    """The repository itself, which restate-proxy answers 404 no-repository
    without.  An older agent's missing export no longer counts (28.10)."""
    s = _setup(session)
    assert audit.needs_prepare(s.policy) is False  # nothing reported yet
    s.policy.storage_audit = json.dumps([{"code": "repository_made", "level": "error"}])
    assert audit.needs_prepare(s.policy) is True
    s.policy.storage_audit = json.dumps([{"code": "repository_made", "level": "ok"}])
    assert audit.needs_prepare(s.policy) is False
    s.policy.storage_audit = json.dumps([{"code": "export_own", "level": "error"}])
    assert audit.needs_prepare(s.policy) is False
    s.policy.storage_audit = json.dumps([{"code": "repository_made", "level": "error"}])
    session.commit()
    summary = audit.summarize(session, s.target)
    assert summary["repository_made"]["hosts"] == [str(s.host.id)]  # per host


def test_a_storage_hosts_audit_outside_any_job_is_stored(session, sent):
    # The agent's storage_reaudit: at start, daily, Request Host Data
    # (production 2026-10-27: an NFSv4 finding two days stale).
    s = _setup(session)
    fresh = [{"code": "nfs_v4", "level": "ok", "params": {}}]
    stored = results.record_storage_audit(
        session, s.nas.id, {"policy_id": str(s.policy.id), "storage_audit": fresh}
    )
    assert stored is True
    assert json.loads(s.policy.storage_audit) == fresh
    assert s.policy.storage_audit_at is not None


def test_an_audit_from_any_other_host_or_policy_is_ignored(session, sent):
    s = _setup(session)
    s.policy.storage_audit = json.dumps(
        [{"code": "nfs_v4", "level": "error", "params": {}}]
    )
    ok = [{"code": "nfs_v4", "level": "ok", "params": {}}]
    # the backed-up host cannot speak for its storage
    assert not results.record_storage_audit(
        session, s.host.id, {"policy_id": str(s.policy.id), "storage_audit": ok}
    )
    # nor can anyone name a policy that does not exist, or no policy at all
    assert not results.record_storage_audit(
        session, s.nas.id, {"policy_id": "00000000-0000-4000-8000-000000000000",
                            "storage_audit": ok}
    )  # fmt: skip
    assert not results.record_storage_audit(session, s.nas.id, {"storage_audit": ok})
    assert json.loads(s.policy.storage_audit)[0]["level"] == "error"  # unchanged


# --- the restate version travels with the daily re-audit (2026-10-28) -------


def test_a_changed_restate_from_the_daily_message_re_sends_the_job_files(session, sent):
    """A host whose runs never reached restate (refused before it started)
    kept its old version on the page and its old job files; the daily
    message now carries the version from the host and the storage host."""
    s = _setup(session)
    s.policy.restate_version, s.policy.storage_restate_version = "2.2.0.2", "2.2.0.2"
    before = s.policy.config_version
    assert results.record_storage_audit(
        session,
        s.host.id,
        {"policy_id": str(s.policy.id), "restate_version": "2.2.0.11"},
    )
    assert s.policy.restate_version == "2.2.0.11"
    assert s.policy.config_version == before + 1
    assert results.record_storage_audit(
        session,
        s.nas.id,
        {"policy_id": str(s.policy.id), "restate_version": "2.2.0.11"},
    )
    assert s.policy.storage_restate_version == "2.2.0.11"
    assert s.policy.config_version == before + 2
    # the same version again changes nothing
    results.record_storage_audit(
        session,
        s.nas.id,
        {"policy_id": str(s.policy.id), "restate_version": "2.2.0.11"},
    )
    assert s.policy.config_version == before + 2


def test_a_backed_up_host_can_report_its_version_but_never_an_audit(session, sent):
    s = _setup(session)
    s.policy.storage_audit = json.dumps(
        [{"code": "nfs_v4", "level": "error", "params": {}}]
    )
    ok = [{"code": "nfs_v4", "level": "ok", "params": {}}]
    assert results.record_storage_audit(session, s.host.id, {
        "policy_id": str(s.policy.id), "restate_version": "2.2.0.12", "storage_audit": ok,
    })  # fmt: skip
    assert json.loads(s.policy.storage_audit)[0]["level"] == "error"  # unchanged
    assert s.policy.restate_version == "2.2.0.12"


def test_a_configure_reply_records_its_version_without_re_sending(session, sent):
    s = _setup(session)
    s.policy.storage_restate_version = "2.2.0.2"
    before = s.policy.config_version
    run = jobs.queue_configure(session, s.policy, s.target, s.host, "storage")
    results.record_command_result(session, {
        "command_id": run.command_id, "success": True,
        "result": {"restate_version": "2.2.0.12"},
    })  # fmt: skip
    assert s.policy.storage_restate_version == "2.2.0.12"
    assert s.policy.config_version == before
