# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Fleet cleanup policies (ROADMAP 27.8 S5), end to end on the real compiled
automation engine and a real database: plans first, the policy's choice of
what goes, the apply held for the canary until it has proven itself, a broken
boot path halting the rollout, report-only removing nothing, and the fleet
report of reclaimable space."""

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from backend.api import package_cleanup_policies as api
from backend.persistence import models
from backend.services import kernel_boots, package_cleanup
from backend.services import package_cleanup_policy as policies
from backend.services.maintenance_command_classes import is_window_gated

NOW = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
KERNELS = ["6.8.0-151-generic", "6.8.0-150-generic", "6.8.0-149-generic",
           "6.8.0-139-generic"]  # fmt: skip


@pytest.fixture(name="automation")
def _automation(monkeypatch):
    from tests._engine_loader import (  # pylint: disable=import-outside-toplevel
        require_engine,
    )

    eng = require_engine("automation_engine")
    if not hasattr(eng, "cleanup_gate"):
        pytest.fail(
            "automation_engine is older than 27.8 S5: rebuild it (make build-modules)"
        )
    monkeypatch.setattr(api, "_check_automation_module", lambda: eng)
    return eng


def _tag(session, name):
    tag = models.Tag(name=name, created_at=NOW, updated_at=NOW)
    session.add(tag)
    session.flush()
    return tag


def _host(session, fqdn, *tags):
    host = models.Host(fqdn=fqdn, ipv4="10.0.0.1", active=True, status="up",
                       approval_status="approved", last_access=NOW)  # fmt: skip
    host.os_details = json.dumps({"installed_kernels": KERNELS})
    session.add(host)
    session.flush()
    for tag in tags:
        session.add(models.HostTag(host_id=host.id, tag_id=tag.id, created_at=NOW))
    # Booted 6.8.0-151 an hour ago and proven; 6.8.0-139 proven before that.
    host.boot_time = NOW - timedelta(days=3)
    kernel_boots.note(session, host, "6.8.0-139-generic", now=NOW - timedelta(days=2))
    host.boot_time = NOW - timedelta(hours=1)
    kernel_boots.note(
        session, host, "6.8.0-151-generic", now=NOW - timedelta(minutes=30)
    )
    session.commit()
    return host


def _policy(session, eng, stages=(), **kw):
    settings = {"name": "Old kernels", "cron": "0 3 * * 0", "mode": "apply",
                "keep_kernels": 2, "stages": [{"name": n, "tag_id": str(t.id),
                                               "soak_minutes": s} for n, t, s in stages]}  # fmt: skip
    settings.update(kw)
    valid = eng.cleanup_policy_validate(settings)
    row = models.PackageCleanupPolicy(
        name=valid["name"], enabled=True, cron=valid["cron"], mode=valid["mode"],
        keep_kernels=valid["keep_kernels"], remove_orphans=valid["remove_orphans"],
        clean_caches=valid["clean_caches"], never_remove=valid["never_remove"],
        stages=valid["stages"], max_failure_pct=valid["max_failure_pct"],
        next_run=NOW - timedelta(minutes=1), created_at=NOW,
    )  # fmt: skip
    session.add(row)
    session.commit()
    return row


def _commands(session, host):
    rows = session.query(models.MessageQueue).filter(
        models.MessageQueue.host_id == host.id
    )
    found = ((json.loads(row.message_data).get("data", {}), row.message_data)
             for row in rows)  # fmt: skip
    return [
        (data["parameters"], raw)
        for data, raw in found
        if data.get("command_type") == "package_cleanup"
    ]


def _queued(session, host, mode):
    runs = models.PackageCleanupRun
    return (
        session.query(runs)
        .filter(runs.host_id == host.id, runs.mode == mode, runs.status == "queued")
        .one()
    )


PLAN = {"status": "planned", "reclaimable_bytes": 3000, "cache_bytes": 500,
        "cache_status": "not_requested",
        "packages": [{"name": "linux-image-6.8.0-149-generic", "kernel": "6.8.0-149",
                      "reason": "old_kernel", "bytes": 1000},
                     {"name": "linux-modules-6.8.0-149-generic", "kernel": "6.8.0-149",
                      "reason": "old_kernel", "bytes": 1500},
                     {"name": "libfoo1", "kernel": None, "reason": "unneeded",
                      "bytes": 500}]}  # fmt: skip


def _answer(session, host, mode, **over):
    run = _queued(session, host, mode)
    data = dict(PLAN if mode == "plan" else {"status": "done"}, run_id=str(run.id))
    if mode == "apply":
        data["packages"] = [{"name": n, "kernel": None, "reason": "old_kernel"}
                            for n in run.approved]  # fmt: skip
    data.update(over)
    package_cleanup.record_result(session, host.id, data)
    session.commit()
    return run


def _tick(session, eng, now):
    out = policies.tick(session, eng, now)
    session.commit()
    return out


def _rollout(session):
    return session.query(models.PackageCleanupRollout).one()


def _fleets(session):
    tags = SimpleNamespace(canary=_tag(session, "canary"), web=_tag(session, "web"))
    hosts = SimpleNamespace(a=_host(session, "a", tags.canary),
                            b=_host(session, "b", tags.web))  # fmt: skip
    return tags, hosts


def test_the_canary_plans_applies_and_proves_itself_before_the_next_fleet(
    session, automation
):
    tags, hosts = _fleets(session)
    _policy(session, automation, [("Canary", tags.canary, 60)],
            keep_kernels=3, never_remove=["linux-modules-*"])  # fmt: skip
    _tick(session, automation, NOW)
    rollout = _rollout(session)
    assert [s["name"] for s in rollout.stages] == ["Canary", "remaining"]
    ((params, raw),) = _commands(session, hosts.a)
    assert params["mode"] == "plan" and not _commands(session, hosts.b)
    assert params["never_remove"] == ["linux-modules-*"] and params["orphans"] is True
    # keep-N 3 adds the newest installed kernel not already protected
    assert "6.8.0-150-generic" in params["protected_releases"]
    assert not is_window_gated("command", raw)  # a plan removes nothing
    _answer(session, hosts.a, "plan")
    _tick(session, automation, NOW)
    apply_run = _queued(session, hosts.a, "apply")
    # the never-remove list holds back the modules; the rest is approved
    assert apply_run.approved == ["linux-image-6.8.0-149-generic", "libfoo1"]
    assert apply_run.trigger == "policy" and apply_run.rollout_id == rollout.id
    apply_raw = _commands(session, hosts.a)[-1][1]
    assert is_window_gated("command", apply_raw)  # the window holds the change
    _answer(session, hosts.a, "apply")
    gate_time = NOW + timedelta(minutes=1)
    _tick(session, automation, gate_time)
    assert _rollout(session).stage_index == 0  # not proven: no check-in since
    hosts.a.last_access = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(
        minutes=1
    )
    session.commit()
    _tick(session, automation, gate_time)
    stage = _rollout(session).stages[0]
    assert stage["counts"]["cleaned"] == 1 and stage.get("soak_until")
    assert not _commands(session, hosts.b)  # soaking: the next fleet waits
    _tick(session, automation, gate_time + timedelta(hours=2))
    assert _rollout(session).stage_index == 1
    assert _commands(session, hosts.b)[0][0]["mode"] == "plan"


def test_a_broken_boot_path_halts_and_a_person_resumes(session, automation):
    tags, hosts = _fleets(session)
    _policy(session, automation, [("Canary", tags.canary, 0)])
    _tick(session, automation, NOW)
    _answer(session, hosts.a, "plan")
    _tick(session, automation, NOW)
    _answer(session, hosts.a, "apply", status="boot_path_broken",
            error="vmlinuz-6.8.0-151-generic")  # fmt: skip
    _tick(session, automation, NOW)
    rollout = _rollout(session)
    assert rollout.status == "halted" and rollout.halt_reason == "boot_path_broken"
    assert rollout.halt_detail["culprits"] == [str(hosts.a.id)]
    assert not _commands(session, hosts.b)
    policies.resume(session, rollout, "admin", "checked by hand", NOW)
    session.commit()
    _tick(session, automation, NOW)
    assert _rollout(session).stage_index == 1 and _commands(session, hosts.b)


def test_report_only_plans_every_fleet_and_removes_nothing(session, automation):
    tags, hosts = _fleets(session)
    row = _policy(session, automation, [("Canary", tags.canary, 600)], mode="report")
    _tick(session, automation, NOW)
    _answer(session, hosts.a, "plan")
    _tick(session, automation, NOW)
    _answer(session, hosts.b, "plan", reclaimable_bytes=None, cache_bytes=None)
    _tick(session, automation, NOW)
    assert _rollout(session).status == "completed"
    assert session.query(models.PackageCleanupRun).filter_by(mode="apply").count() == 0
    report = automation.cleanup_fleet_report(policies.report_rows(session, None))
    assert report["total_bytes"] == 3500 + 3000 and report["hosts_measured"] == 2
    assert report["old_kernels"] == 2
    scoped = api.fleet_report(policy_id=str(row.id), db=session, current_user=None)
    assert len(scoped["hosts"]) == 2


def test_orphans_off_and_unsupported_hosts(session, automation):
    _tags, hosts = _fleets(session)
    _policy(session, automation, [], remove_orphans=False)
    _tick(session, automation, NOW)
    _answer(session, hosts.a, "plan")
    _answer(session, hosts.b, "plan", status="unsupported", packages=[])
    _tick(session, automation, NOW)
    assert _queued(session, hosts.a, "apply").approved == [
        "linux-image-6.8.0-149-generic",
        "linux-modules-6.8.0-149-generic",
    ]
    held = _rollout(session).stages[0]["decided"][str(hosts.a.id)]["held"]
    assert [h["reason"] for h in held] == ["orphans_off"]
    view = policies.view(session, _rollout(session))
    by_host = {h["hostname"]: h for h in view["stages"][0]["hosts"]}
    assert (
        by_host["b"]["plan_status"] == "unsupported" and by_host["a"]["approved"] == 2
    )


def test_a_host_whose_kernel_is_not_proven_is_refused_and_counted_aside(
    session, automation
):
    tags, hosts = _fleets(session)
    hosts.a.boot_time = NOW - timedelta(minutes=2)
    kernel_boots.note(session, hosts.a, "6.8.0-151-generic", now=NOW)
    session.commit()
    _policy(session, automation, [("Canary", tags.canary, 0)])
    _tick(session, automation, NOW)
    run = session.query(models.PackageCleanupRun).filter_by(host_id=hosts.a.id).one()
    assert run.status == "refused" and run.error == "running_kernel_not_proven"
    # The canary cleaned nothing, so it proved nothing: the next fleet waits
    # for the operator (lab 2026-12-03, automation_engine's nothing_cleaned).
    rollout = _rollout(session)
    assert rollout.status == "halted" and rollout.halt_reason == "nothing_cleaned"
    assert rollout.stage_index == 0 and rollout.halt_detail["culprits"] == [
        str(hosts.a.id)
    ]
    assert not _commands(session, hosts.b)
    policies.resume(session, rollout, "admin", "rebooted on purpose", NOW)
    session.commit()
    _tick(session, automation, NOW)
    assert _rollout(session).stage_index == 1 and _commands(session, hosts.b)


def test_one_open_rollout_per_policy_and_deleting_the_policy_ends_it(
    session, automation
):
    _tags, _hosts = _fleets(session)
    row = _policy(session, automation)
    assert policies.start(session, automation, row, NOW) is not None
    assert policies.start(session, automation, row, NOW) is None
    session.delete(row)
    session.commit()
    _tick(session, automation, NOW)
    assert _rollout(session).status == "canceled"


def _user(roles=True):
    return SimpleNamespace(id=None, userid="admin@example.com",
                           has_role=lambda _role: roles)  # fmt: skip


def _body(**kw):
    base = {"name": "Weekly", "cron": "0 3 * * 0"}
    base.update(kw)
    return api.PolicyRequest(**base)


def test_api_validates_saves_and_guards(session, automation):
    tag = _tag(session, "web")
    _host(session, "w", tag)  # a host, so the run below stays open
    saved = api.create_policy(
        _body(tag_id=str(tag.id), never_remove=["zfs*"], rollout_enabled=True,
              rollout_stages=[{"name": "Canary", "tag_id": str(tag.id), "soak_hours": 1.5}]),
        db=session, current_user=_user(),
    )  # fmt: skip
    assert saved["next_run"] and saved["rollout_stages"][0]["soak_hours"] == 1.5
    assert saved["mode"] == "apply" and saved["keep_kernels"] == 2
    with pytest.raises(HTTPException) as err:
        api.create_policy(_body(never_remove=["-rf"]), db=session, current_user=_user())
    assert (
        err.value.status_code == 422
        and err.value.detail["code"] == "invalid_never_remove"
    )
    with pytest.raises(HTTPException) as err:
        api.create_policy(_body(keep_kernels=1), db=session, current_user=_user())
    assert err.value.detail["code"] == "invalid_keep_kernels"
    with pytest.raises(HTTPException) as err:
        api.create_policy(_body(), db=session, current_user=_user(roles=False))
    assert err.value.status_code == 403
    api.run_policy(saved["id"], db=session, current_user=_user())
    with pytest.raises(HTTPException) as err:
        api.run_policy(saved["id"], db=session, current_user=_user())
    assert err.value.status_code == 409


def test_api_answers_402_without_a_cleanup_aware_engine(session, monkeypatch):
    monkeypatch.setattr(api, "_check_automation_module", SimpleNamespace)
    with pytest.raises(HTTPException) as err:
        api.list_policies(db=session, current_user=_user())
    assert err.value.status_code == 402


def test_a_policy_can_only_add_options_and_kernels(session):
    """A policy's options never replace the run id, mode or protections, and
    its keep callable can only add kernels."""
    host = _host(session, "h")
    run = package_cleanup.request(
        session, host, "plan", None, trigger="policy",
        policy={"keep": lambda keep, _installed: [{"release": "6.8.0-150-generic",
                                                    "reason": "policy_keep"}],
                "options": {"run_id": "x", "mode": "apply", "protected_releases": [],
                            "never_remove": ["zfs*"], "clean_caches": True}},
    )  # fmt: skip
    session.commit()
    ((params, _raw),) = _commands(session, host)
    assert params["run_id"] == str(run.id) and params["mode"] == "plan"
    assert params["never_remove"] == ["zfs*"] and params["clean_caches"] is True
    assert set(params["protected_releases"]) == {
        "6.8.0-151-generic",
        "6.8.0-139-generic",
        "6.8.0-150-generic",
    }
    package_cleanup.record_result(
        session,
        host.id,
        dict(
            PLAN,
            run_id=str(run.id),
            cache_bytes=True,
            packages=[{"name": "a", "bytes": 7}, {"name": "b", "bytes": "lots"}],
        ),
    )
    assert run.reclaimable_bytes == 3000 and run.cache_bytes is None
    assert run.packages[0]["bytes"] == 7 and "bytes" not in run.packages[1]
