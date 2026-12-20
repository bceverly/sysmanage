# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A target on restate-proxy with no proxy address yet (2026-12-05).

A provider's storage pool on restate-proxy (27.4) gives the tenant's target
``transport='proxy'`` but no proxy host: the address is known only once the
tenant chooses the storage host.  Until then the target is shown as
restate-proxy, not set up yet -- never as NFS -- and its hosts are sent no
job files and no jobs.  Once the storage host is chosen it works like any
other proxy target.
"""

# pylint: disable=redefined-outer-name

import json

import pytest

from backend.api import backups as backups_api
from backend.api import backups_targets as targets_api
from backend.services import backup_jobs as jobs
from backend.services import backup_proxy as proxy
from backend.services import backup_reach as reach
from backend.services import backup_tick as tick
from backend.services import backup_views as views
from tests.services.test_backup_results import _setup
from tests.test_backups_api import (  # noqa: F401  # pylint: disable=unused-import
    MANAGER,
    _status,
    sent,
)

BACKUP_COMMANDS = ("backup_configure", "backup_run")


def _pending(session, storage=True):
    """A pool target on restate-proxy before the tenant has chosen its
    storage host, with job files due and a first capture due."""
    s = _setup(session)
    s.target.transport = proxy.PROXY
    s.target.proxy_host = None
    s.target.proxy_port = 8443
    s.nas.ipv4 = "192.0.2.10"  # an NFS address it must never be reached at
    if not storage:
        s.target.storage_host_id = None
    s.policy.config_version = 2  # newer job files than either side has
    s.policy.host_abilities = json.dumps(["list", proxy.REMOTE_ABILITY])
    session.commit()
    return s


def _backup_commands(sent):
    return [call for call in sent if call[1] in BACKUP_COMMANDS]


def test_it_is_pending_not_nfs_and_not_in_use(session):
    s = _pending(session)
    assert proxy.on_proxy(s.target) and proxy.proxy_pending(s.target)
    assert not proxy.uses_proxy(s.target)
    s.target.proxy_host = "nas.lab"
    assert not proxy.proxy_pending(s.target) and proxy.uses_proxy(s.target)


def test_the_backups_page_says_not_set_up_never_nfs(session):
    s = _pending(session)
    shown = views.target_dict(s.target, session)
    assert shown["transport"] == {
        "transport": "proxy", "pending": True, "proxy_port": 8443
    }  # fmt: skip
    assert shown["transport"]["transport"] != proxy.NFS
    # An attention item, not a failure of the storage side.
    assert shown["warnings"][0] == views.PROXY_NOT_SET_UP
    assert shown["problem"] is False


def test_the_tick_sends_nothing_for_it(session, sent):
    _pending(session)
    tick.reconcile(session)
    tick.configure_now(session)
    assert not _backup_commands(sent)


def test_a_requested_backup_waits_for_it(session, sent):
    s = _pending(session)
    s.policy.config_version = 1  # job files current: only the proxy holds it
    s.policy.capture_requested_at = jobs.now()
    session.commit()
    assert tick.start_requested(session) == 0
    assert not _backup_commands(sent)
    assert s.policy.capture_requested_at is not None  # still waiting


def test_no_job_is_ever_queued_for_it(session, sent):
    s = _pending(session)
    for role in ("host", "storage", jobs.SELF_ROLE):
        with pytest.raises(proxy.ProxyNotSetUp):
            jobs.queue_configure(session, s.policy, s.target, s.host, role)
    with pytest.raises(proxy.ProxyNotSetUp):
        jobs.queue_run(session, s.policy, s.host.id, "capture")
    assert not sent


@pytest.mark.asyncio
async def test_back_up_now_is_refused_with_why(session, sent):
    s = _pending(session)
    status = await _status(
        lambda: backups_api.backup_now(str(s.host.id), None, session, MANAGER)
    )
    assert status == 409
    assert not sent


def test_hosts_are_not_asked_to_reach_nfs_for_it(session):
    s = _pending(session)
    assert reach.storage_address(session, s.host) is None


def test_a_proxy_only_host_is_not_held_back_as_on_nfs(session):
    s = _pending(session)
    s.host.platform = "OpenBSD"
    session.commit()
    assert jobs.equipped(s.host) == (True, None)


def test_choosing_the_storage_host_sets_it_up(session, sent):
    s = _pending(session, storage=False)
    assert not _backup_commands(sent)
    body = targets_api.TargetBody(
        name="nas",
        host_mount_point="/mnt/backups",
        storage_host_id=str(s.nas.id),
        storage_path="/srv/backups/restate",
    )
    view = targets_api.update_target(str(s.target.id), body, session, MANAGER)
    assert s.target.proxy_host == "nas.lab"
    assert view["transport"]["url"] == "https://nas.lab:8443"
    assert "pending" not in view["transport"]
    assert views.PROXY_NOT_SET_UP not in view["warnings"]
    by_host = {call[0]: call[2] for call in sent if call[1] == "backup_configure"}
    host_target = by_host[str(s.host.id)]["target"]
    assert host_target["proxy"]["url"] == f"https://nas.lab:8443/v1/{s.host.id}"
    storage_proxy = by_host[str(s.nas.id)]["target"]["proxy"]
    assert storage_proxy["enabled"] is True
    assert storage_proxy["clients"] == [str(s.host.id)]


def test_a_storage_host_with_no_usable_name_leaves_it_pending(session):
    s = _pending(session)
    s.nas.fqdn = "not a host name"
    assert proxy.adopt_storage_host(s.target, s.nas) is False
    assert proxy.proxy_pending(s.target)
    # A target already set up keeps its own address.
    s.target.proxy_host = "proxy.example.lan"
    s.nas.fqdn = "nas.lab"
    assert proxy.adopt_storage_host(s.target, s.nas) is False
    assert s.target.proxy_host == "proxy.example.lan"


@pytest.fixture(autouse=True)
def no_offsite_coverage(monkeypatch):
    """A storage host with no cloud copy is a problem (2026-12-20); these
    tests count other problems, and the off-site coverage codes have their
    own tests (tests/services/test_backup_offsite_coverage.py)."""
    monkeypatch.setattr(
        "backend.services.backup_offsite_coverage.target_warnings", lambda *_a: []
    )
