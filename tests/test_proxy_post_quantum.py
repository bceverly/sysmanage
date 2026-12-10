# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""restate-proxy follows "Refuse classical connections" (restate 5.3.0.0,
backend/services/proxy_post_quantum.py)."""

# pylint: disable=redefined-outer-name

import json

import pytest

from backend.services import backup_jobs as jobs
from backend.services import backup_proxy as proxy
from backend.services import post_quantum
from backend.services import proxy_post_quantum as ppq
from tests.services.test_backup_results import _setup


def _on_proxy(session, abilities=(ppq.ABILITY,), restate="5.3.0.3"):
    """A host backing up through a proxy whose storage host reported
    ``abilities``, with restate ``restate`` on the backed-up host."""
    s = _setup(session)
    s.target.transport = proxy.PROXY
    s.target.proxy_host = "nas.lab"
    s.target.proxy_port = 8443
    s.policy.host_abilities = json.dumps(["list", proxy.REMOTE_ABILITY])
    s.policy.storage_abilities = json.dumps(list(abilities))
    s.host.restate_version = restate
    session.commit()
    return s


@pytest.fixture
def required(monkeypatch):
    state = {"on": False}
    monkeypatch.setattr(post_quantum, "required", lambda: state["on"])
    return state


@pytest.mark.parametrize(
    "version, ready",
    [
        ("5.3.0.3", True),
        ("5.3.0.2", False),
        ("5.3.1.2", True),
        ("6.0", True),
        ("5.2.0.9", False),
        ("4.0.0.8", False),
        (None, False),
        ("", False),
        ("garbage", False),
    ],
)
def test_client_ready(version, ready):
    assert ppq.client_ready(version) is ready


def test_the_ability_is_kept_when_reported():
    """One missing from STORAGE_ABILITIES is dropped silently."""
    assert ppq.ABILITY in jobs.STORAGE_ABILITIES


def test_a_capable_storage_host_follows_the_setting(session, required):
    s = _on_proxy(session)
    block = proxy.storage_proxy(session, s.policy, s.target, s.host)["proxy"]
    assert block["post_quantum_tls"] == "prefer"
    required["on"] = True
    block = proxy.storage_proxy(session, s.policy, s.target, s.host)["proxy"]
    assert block["post_quantum_tls"] == "require"


def test_an_older_storage_host_is_never_sent_the_key(session, required):
    """Its configure refuses keys it does not know."""
    required["on"] = True
    s = _on_proxy(session, abilities=("proxy_bandwidth",))
    block = proxy.storage_proxy(session, s.policy, s.target, s.host)["proxy"]
    assert "post_quantum_tls" not in block


def test_old_restate_clients_are_listed(session):
    s = _on_proxy(session, restate="5.2.0.3")
    rows = ppq.classical_clients(session, "tenant-1")
    assert rows == [
        {
            "id": str(s.host.id),
            "fqdn": s.host.fqdn,
            "restate_version": "5.2.0.3",
            "tenant_id": "tenant-1",
        }
    ]
    s.host.restate_version = "5.3.0.3"
    session.commit()
    assert not ppq.classical_clients(session)


def test_a_client_on_nfs_is_not_listed(session):
    s = _on_proxy(session, restate="4.0.0.0")
    s.target.transport = proxy.NFS
    session.commit()
    assert not ppq.classical_clients(session)


def test_a_change_re_sends_capable_storage_hosts(session):
    s = _on_proxy(session)
    before = s.policy.config_version
    assert ppq.resend(session) == 1
    assert s.policy.config_version == before + 1
    s.policy.storage_abilities = json.dumps(["proxy_bandwidth"])
    session.commit()
    assert ppq.resend(session) == 0


def test_set_required_re_sends(monkeypatch, tmp_path):
    called = []
    monkeypatch.setattr(post_quantum, "write_flag", lambda on: None)
    monkeypatch.setattr(post_quantum.settings_service, "set_setting", lambda *a: None)
    monkeypatch.setattr(ppq, "resend_everywhere", lambda: called.append(1) or 1)
    post_quantum.set_required(True)
    post_quantum.set_required(False)
    assert called == [1, 1]


def test_a_newly_capable_proxy_is_configured_at_once(session):
    """A storage host whose restate-proxy is upgraded to 5.3 gets the setting
    on the next tick, not at some unrelated later change."""
    s = _on_proxy(session, abilities=("proxy_bandwidth",))
    before = s.policy.config_version
    jobs.store_storage_abilities(s.policy, ["proxy_bandwidth"])
    assert s.policy.config_version == before
    jobs.store_storage_abilities(s.policy, ["proxy_bandwidth", ppq.ABILITY])
    assert s.policy.config_version == before + 1
