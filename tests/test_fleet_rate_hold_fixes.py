# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The routes that committed before they queued, fixed for Bryan's decision
24 (2026-12-18): a request the four-eyes rate hold stops has written nothing.

The walk in tests/test_fleet_rate_hold_routes.py proves it for every command
route its generated request reaches (package install and uninstall, a new
default repository, a host's clock resync among them).  These are the fixed
routes it cannot reach -- they need an object to act on, a capable host or a
licensed engine -- each held the way it would be, at its command, and each
failing on the code before the fix: there the request had committed first.
"""

# pylint: disable=redefined-outer-name,unused-argument,import-outside-toplevel

import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from backend.main import app
from backend.persistence import models
from backend.services import fleet_rate_hold
from tests.test_fleet_rate_hold_routes import (  # noqa: F401  pylint: disable=unused-import
    forced_hold,
    seed_host,
    session_on,
    signed_in,
)

UBUNTU = '{"distribution": "Ubuntu", "distribution_version": "24.04"}'


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _held_at_the_command(*_args, **_kwargs):
    """What the rate hold does at the enqueue of a command."""
    raise fleet_rate_hold.RateHeld(1)


def _count(engine, model) -> int:
    with session_on(engine) as session:
        return session.query(model).count()


def _client():
    return TestClient(app, raise_server_exceptions=False)


def _seed(engine, *rows):
    with sessionmaker(bind=engine, expire_on_commit=False)() as session:
        session.add_all(rows)
        session.commit()


@contextmanager
def forced_request():
    """A signed-in change request with four-eyes on and a threshold every
    command crosses, for routes called directly (no application)."""
    ctx = fleet_rate_hold.RequestContext(
        method="POST", path="/x", query="", body=b"{}", authorization="Bearer t"
    )
    token = fleet_rate_hold.bind(ctx)
    try:
        with patch.object(
            fleet_rate_hold, "_counting", lambda c: c is not None and not c.judged
        ), patch.object(
            fleet_rate_hold, "_principal", lambda c: "user:alice@example.com"
        ), patch.object(
            fleet_rate_hold,
            "_raise_past_threshold",
            lambda *_a: _held_at_the_command(),
        ):
            yield ctx
    finally:
        fleet_rate_hold.unbind(token)


# --- routes through the application -------------------------------------------


def _default_repo(os_name="Ubuntu"):
    return models.DefaultRepository(
        id=uuid.uuid4(),
        os_name=os_name,
        package_manager="APT",
        repository_url="ppa:example/tools",
        created_at=_now(),
    )


def test_a_held_default_repository_delete_keeps_the_repository(engine, forced_hold):
    headers = signed_in(engine)
    seed_host(engine)
    repo = _default_repo()
    _seed(engine, repo)
    answer = _client().delete(
        f"/api/v1/default-repositories/{repo.id}", headers=headers
    )
    assert answer.status_code == 202, answer.text
    assert _count(engine, models.DefaultRepository) == 1


def test_a_held_enabled_package_manager_is_not_saved(engine, forced_hold):
    headers = signed_in(engine)
    seed_host(engine, os_details=UBUNTU)
    answer = _client().post(
        "/api/v1/enabled-package-managers/",
        json={"os_name": "Ubuntu", "package_manager": "flatpak"},
        headers=headers,
    )
    assert answer.status_code == 202, answer.text
    assert _count(engine, models.EnabledPackageManager) == 0


def _firewall_role(engine):
    role = models.FirewallRole(id=uuid.uuid4(), name="web")
    _seed(engine, role)
    _seed(
        engine, models.FirewallRoleOpenPort(firewall_role_id=role.id, port_number=443)
    )
    return role


def test_a_held_firewall_role_assignment_is_not_saved(engine, forced_hold):
    headers = signed_in(engine)
    host = seed_host(engine)
    role = _firewall_role(engine)
    with patch(
        "backend.api.firewall_roles.queue_apply_firewall_roles",
        side_effect=_held_at_the_command,
    ):
        answer = _client().post(
            f"/api/v1/firewall-roles/host/{host}/roles",
            json={"firewall_role_id": str(role.id)},
            headers=headers,
        )
    assert answer.status_code == 202, answer.text
    assert _count(engine, models.HostFirewallRole) == 0


def test_a_held_firewall_role_removal_keeps_the_assignment(engine, forced_hold):
    headers = signed_in(engine)
    host = seed_host(engine)
    role = _firewall_role(engine)
    assignment = models.HostFirewallRole(
        id=uuid.uuid4(), host_id=uuid.UUID(host), firewall_role_id=role.id
    )
    _seed(engine, assignment)
    with patch(
        "backend.api.firewall_roles.queue_remove_firewall_ports",
        side_effect=_held_at_the_command,
    ):
        answer = _client().delete(
            f"/api/v1/firewall-roles/host/{host}/roles/{assignment.id}",
            headers=headers,
        )
    assert answer.status_code == 202, answer.text
    assert _count(engine, models.HostFirewallRole) == 1


def test_a_held_discovery_policy_is_not_saved(engine, forced_hold):
    headers = signed_in(engine)
    seed_host(engine)
    with patch(
        "backend.services.network_discovery_policy.host_supports", return_value=True
    ):
        answer = _client().put(
            "/api/v1/asset-discovery/policy", json={"enabled": True}, headers=headers
        )
    assert answer.status_code == 202, answer.text
    assert _count(engine, models.NetworkDiscoveryPolicy) == 0


def test_a_host_approval_is_never_held_or_counted(engine, forced_hold):
    """Approving a host sends it only what it is set up to get: the system's
    doing, never counted against the approver or held (Bryan, 2026-12-21;
    it was held from 2026-12-18 although it sends nothing four-eyes
    counts)."""
    headers = signed_in(engine)
    host = seed_host(engine, approval_status="pending")
    _seed(engine, _default_repo())  # approving sends it to the host
    answer = _client().put(f"/api/v1/host/{host}/approve", headers=headers)
    assert answer.status_code == 200, answer.text
    assert not forced_hold.paths
    with session_on(engine) as session:
        row = session.get(models.Host, uuid.UUID(host))
        assert row.approval_status == "approved"
        assert session.query(models.FleetCommandLedger).count() == 0


# --- routes called directly (licensed engines stood in) -----------------------


def _promotion_patches(mod, to_env):
    return [
        patch(f"{mod}._require_role"),
        patch(f"{mod}._check_clm_module"),
        patch(f"{mod}._get_cv_or_404", return_value=SimpleNamespace(id="cv")),
        patch(f"{mod}._get_env_or_404", side_effect=to_env),
        patch(f"{mod}._binding_for", return_value=MagicMock()),
        patch(f"{mod}._published_cvv_or_400", return_value=MagicMock(version=2)),
        patch(f"{mod}._rebind_environment", return_value=MagicMock()),
        patch(f"{mod}._write_promotion_audit"),
        patch(f"{mod}._resolve_cv_serving_host", return_value=("srv", "/m", [])),
        patch(f"{mod}._host_fqdn", return_value="srv.example.com"),
        patch(f"{mod}.dispatch_env_symlink", side_effect=_held_at_the_command),
    ]


@contextmanager
def _started(patches):
    for item in patches:
        item.start()
    try:
        yield
    finally:
        for item in reversed(patches):
            item.stop()


def _promote(tenant_db):
    from backend.api import content_lifecycle_promotion as promotion

    envs = iter(
        [SimpleNamespace(id="dev", position=1), SimpleNamespace(id="prod", position=2,
                                                               name="prod")]
    )  # fmt: skip
    body = promotion.PromoteRequest(from_environment_id="dev", to_environment_id="prod")
    with _started(_promotion_patches(promotion.__name__, lambda *_a: next(envs))):
        promotion.promote_content_view(
            "cv", body, shared_db=MagicMock(), tenant_db=tenant_db,
            current_user=SimpleNamespace(id="u"),
        )  # fmt: skip


def test_a_held_promotion_commits_nothing():
    tenant_db = MagicMock()
    with forced_request(), patch(
        "backend.api.content_lifecycle_promotion._announced_site_hosts",
        return_value=[],
    ), pytest.raises(fleet_rate_hold.RateHeld):
        _promote(tenant_db)
    tenant_db.commit.assert_not_called()


def test_a_promotion_announced_to_a_big_site_is_held_before_it_commits():
    tenant_db = MagicMock()
    whole = MagicMock(side_effect=_held_at_the_command)
    with patch.object(fleet_rate_hold, "hold_before_commit"), patch.object(
        fleet_rate_hold, "hold_whole_request", whole
    ), patch(
        "backend.api.content_lifecycle_promotion._announced_site_hosts",
        return_value=[40],
    ), pytest.raises(
        fleet_rate_hold.RateHeld
    ):
        _promote(tenant_db)
    tenant_db.commit.assert_not_called()
    assert whole.call_args.args == (40,) and whole.call_args.kwargs == {"judge": False}


def test_a_held_rollback_commits_nothing():
    from backend.api import content_lifecycle_promotion as promotion

    tenant_db = MagicMock()
    prev = MagicMock(status="published", store_path="/s", version=1)
    tenant_db.query.return_value.filter.return_value.first.return_value = None
    shared_db = MagicMock()
    shared_db.query.return_value.filter.return_value.first.return_value = prev
    env = SimpleNamespace(id="prod", name="prod")
    body = promotion.RollbackRequest(environment_id="prod")
    patches = _promotion_patches(promotion.__name__, lambda *_a: env)
    with forced_request(), _started(patches), pytest.raises(fleet_rate_hold.RateHeld):
        promotion.rollback_environment(
            "cv", body, shared_db=shared_db, tenant_db=tenant_db,
            current_user=SimpleNamespace(id="u"),
        )  # fmt: skip
    tenant_db.commit.assert_not_called()


def test_a_held_windows_child_host_stores_no_key_in_openbao():
    from tests.test_child_host_virtualization_route import (
        MOD,
        _create,
        _request,
        _session_with,
    )

    session, ref = _session_with()
    request = _request(
        distribution="windows-server-2022", windows_product_key="AAAAA-BBBBB"
    )
    with forced_request(), patch(f"{MOD}._store_windows_product_key") as store:
        with pytest.raises(fleet_rate_hold.RateHeld):
            import asyncio

            asyncio.run(_create(session, ref, request))
    store.assert_not_called()
    assert session.commits == 0


def test_a_held_default_mirror_assignment_is_not_saved(engine):
    from backend.api import repository_mirroring as mirroring

    host = seed_host(engine)
    kv = SimpleNamespace(platform="apt", version_key="noble", os_family="ubuntu")
    shared_db = MagicMock()
    shared_db.query.return_value.filter.return_value.first.return_value = kv
    db = session_on(engine)
    mod = mirroring.__name__
    patches = [
        patch(f"{mod}._check_mirror_module", return_value=MagicMock()),
        patch(f"{mod}._resolve_assignment_mirror", return_value=None),
        patch(f"{mod}._default_mirror_plan_for", return_value={"steps": []}),
        patch(f"{mod}._hosts_matching_version",
              return_value=[SimpleNamespace(id=uuid.UUID(host))]),
        patch(f"{mod}._dispatch_plan", side_effect=_held_at_the_command),
    ]  # fmt: skip
    try:
        with forced_request(), _started(patches):
            with pytest.raises(fleet_rate_hold.RateHeld):
                mirroring.set_default_mirror_assignment(
                    "apt", "noble", "ubuntu", request=MagicMock(mirror_id=None),
                    db=db, shared_db=shared_db, current_user="alice",
                )  # fmt: skip
    finally:
        db.rollback()
        db.close()
    assert _count(engine, models.HostDefaultMirror) == 0


def _mirror(host_id, name):
    return models.MirrorRepository(
        id=uuid.uuid4(), name=name, package_manager="apt",
        upstream_url="http://archive.example.com/ubuntu", host_id=uuid.UUID(host_id),
        enabled=True, next_sync_at=None,
    )  # fmt: skip


def test_a_mirror_tick_is_the_systems_never_counted_or_held(engine):
    """The syncs a tick sends are due anyway: they go out as the system's,
    whoever set the tick off (Bryan, 2026-12-21; they were counted against
    the caller from 2026-12-18)."""
    from backend.api import repository_mirroring as mirroring

    first, second = seed_host(engine, "m1.example.com"), seed_host(
        engine, "m2.example.com"
    )
    _seed(engine, _mirror(first, "one"), _mirror(second, "two"))
    sent, seen = [], []

    def dispatch(_plan, host_id, **_kwargs):
        # What the enqueue would see: no request to count against.
        seen.append(fleet_rate_hold.current())
        fleet_rate_hold.on_command(None, host_id, "command", {})
        sent.append(str(host_id))
        return str(uuid.uuid4())

    automation = MagicMock()
    automation.next_run_from_cron.return_value = _now()
    patches = [
        patch(f"{mirroring.__name__}._check_mirror_module", return_value=MagicMock()),
        patch(f"{mirroring.__name__}.module_loader.get_module", return_value=automation),
        patch(f"{mirroring.__name__}.iter_host_databases",
              side_effect=lambda: iter([("bootstrap", None, session_on(engine))])),
        patch("backend.api.repository_mirroring_helpers._dispatch_plan", dispatch),
        patch("backend.api.repository_mirroring_helpers._config_from_row"),
    ]  # fmt: skip
    with forced_request() as ctx, _started(patches):
        mirroring.tick_mirrors()
        assert fleet_rate_hold.current() is ctx  # the request's own, after
    assert sorted(sent) == sorted([first, second])
    assert seen == [None, None]
    assert not ctx.hosts


def test_a_held_airgap_run_dispatches_no_snapshot():
    from backend.api import airgap_collector_runs as runs

    mirrors = [SimpleNamespace(host_id="h1"), SimpleNamespace(host_id="h2")]
    snapshot = MagicMock(side_effect=_held_at_the_command)
    mod = runs.__name__
    patches = [
        patch(f"{mod}._check_collector_module"),
        patch(f"{mod}._get_user", return_value=SimpleNamespace(id="u")),
        patch(f"{mod}._resolve_target_mirrors", return_value=mirrors),
        patch(f"{mod}._derive_target_meta", return_value=("ubuntu", "24.04")),
        patch(f"{mod}._snapshot_mirrors_for_run", snapshot),
    ]
    request = SimpleNamespace(targets=[object(), object()])
    with forced_request(), _started(patches), pytest.raises(fleet_rate_hold.RateHeld):
        runs.create_run(request, db=MagicMock(), current_user="alice")
    snapshot.assert_not_called()
