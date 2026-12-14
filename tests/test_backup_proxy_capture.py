# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Backing up through restate-proxy (ROADMAP 25.5, 28.10).

restate-proxy is the only transport: every host captures through it with no
mount, and its storage host makes no export (its prepare makes the
repository).  What a host must reach is the proxy: its port and a
certificate the host trusts.
"""

# pylint: disable=redefined-outer-name

import json
from datetime import timedelta

from backend.services import backup_jobs as jobs
from backend.services import backup_proxy as proxy
from backend.services import backup_reach as reach
from tests.services.test_backup_results import (  # noqa: F401  # pylint: disable=unused-import
    _setup,
    sent,
)

HASH = "a" * 64
CAN_CHECK = json.dumps({"capabilities": ["backup", "backup_reach"], "commands": []})
CAPTURES = ("list", proxy.REMOTE_ABILITY, proxy.REMOTE_CAPTURE)


def _on_proxy(session, abilities=CAPTURES):
    s = _setup(session)
    s.target.transport = proxy.PROXY
    s.target.proxy_host = "nas.example.lan"
    s.target.proxy_port = 8443
    s.policy.host_abilities = json.dumps(list(abilities))
    s.policy.proxy_token_sha256 = HASH
    s.host.agent_capabilities = CAN_CHECK
    session.commit()
    return s


def test_a_host_whose_restate_captures_through_a_proxy_is_told_to(session):
    s = _on_proxy(session)
    got = jobs.host_configuration(s.policy, s.target, s.host)["target"]["proxy"]
    assert got["capture"] is True


def test_every_host_captures_through_the_proxy_whatever_it_reported(session):
    # 28.10: there is no NFS to fall back to, so no ability gates it.
    for abilities in (["list", proxy.REMOTE_ABILITY], ()):
        s = _on_proxy(session, abilities=abilities)
        target = jobs.host_configuration(s.policy, s.target, s.host)["target"]
        assert target["proxy"]["capture"] is True
        assert "nfs" not in target


def test_its_storage_host_is_told_it_needs_no_export(session, sent):
    s = _on_proxy(session)
    jobs.queue_configure(session, s.policy, s.target, s.host, "storage")
    assert sent[-1][2]["target"]["proxy"]["export"] is False


def test_the_storage_host_never_makes_an_export_whatever_the_host_reported(
    session, sent
):
    s = _on_proxy(session, abilities=["list", proxy.REMOTE_ABILITY])
    jobs.queue_configure(session, s.policy, s.target, s.host, "storage")
    assert sent[-1][2]["target"]["proxy"]["export"] is False
    assert "client_address" not in sent[-1][2]["target"]


def test_openbsd_and_netbsd_are_equipped_like_any_other_host(session):
    s = _on_proxy(session, abilities=())
    for platform in ("OpenBSD", "NetBSD", "Windows", "Linux"):
        s.host.platform = platform
        session.commit()
        assert jobs.equipped(s.host) == (True, None)


def test_an_agent_that_still_wants_an_nfs_client_is_outdated(session):
    """An agent from before 28.10 refuses backups for want of an NFS client;
    a newer one backs up through restate-proxy and needs none."""
    s = _on_proxy(session, abilities=())
    for reason in ("missing_nfs_client", "no_nfsv4_client"):
        s.host.agent_capabilities = json.dumps(
            {"capabilities": [], "unavailable": {"backup": reason}}
        )
        session.commit()
        assert jobs.equipped(s.host) == (False, "agent_outdated")


def test_the_reach_check_asks_for_the_proxy_and_never_holds(session, sent):
    s = _on_proxy(session)
    s.target.proxy_pin_sha256 = HASH
    session.commit()
    reach.start(session, s.host, force=True)
    assert sent[-1][1:] == ("check_backup_storage", {
        "address": "nas.example.lan",
        "proxy": {"port": 8443, "pin_sha256": HASH},
    })  # fmt: skip


def _answer(session, s, sent, **result):
    command_id = reach.start(session, s.host, force=True)
    answer = {"success": True, "reachable": True, "address": "nas.example.lan",
              "port": 8443, "error": None}  # fmt: skip
    answer.update(result)
    kept = reach.record_result(session, s.host.id, {
        "command_id": command_id, "success": True, "result": answer})  # fmt: skip
    session.flush()
    return kept


def test_a_proxy_with_a_good_certificate_is_reached(session, sent):
    s = _on_proxy(session)
    assert _answer(session, s, sent, tls={"ok": True, "error": None,
                                          "spki_sha256": HASH})  # fmt: skip
    assert not reach.blocked(session, s.host)
    assert reach.state(session, s.host)["reachable"] is True


def test_a_certificate_the_host_would_refuse_blocks_it_and_says_why(session, sent):
    s = _on_proxy(session)
    assert _answer(session, s, sent, tls={"ok": False, "error": "pin_mismatch",
                                          "spki_sha256": "b" * 64})  # fmt: skip
    assert reach.blocked(session, s.host)
    text = reach.message(session, s.host)
    assert "restate-proxy" in text and "nas.example.lan" in text and "8443" in text
    assert "pin_mismatch" in text


def test_an_older_agent_answering_for_another_port_is_not_kept(session, sent):
    s = _on_proxy(session)
    assert not _answer(session, s, sent, port=2049)
    assert reach.state(session, s.host) is None  # unknown, and unknown never blocks
    assert not reach.blocked(session, s.host)


def test_moving_the_proxy_to_another_port_makes_the_last_answer_unknown(session, sent):
    s = _on_proxy(session)
    _answer(session, s, sent, reachable=False, error="timeout")
    assert reach.blocked(session, s.host)
    s.target.proxy_port = 9443  # the same address, another port
    session.commit()
    assert reach.state(session, s.host) is None
    assert reach.due(session, s.host)


def test_a_target_still_on_nfs_has_nothing_to_check(session, sent):
    s = _on_proxy(session)
    s.target.transport = proxy.NFS
    session.commit()
    assert reach.storage_address(session, s.host) is None
    assert reach.start(session, s.host, force=True) is None
    assert not sent


def test_an_encrypted_proxy_host_s_storage_side_gets_its_public_key(session, sent):
    # Its prepare makes the repository encrypted to it (restate init
    # --encrypt-to); a plain repository's storage side never gets one.
    s = _on_proxy(session)
    s.policy.encrypt_public_key = "-----BEGIN PGP PUBLIC KEY BLOCK-----\nx\n"
    session.commit()
    jobs.queue_configure(session, s.policy, s.target, s.host, "storage")
    assert sent[-1][2]["encrypt_key"].startswith("-----BEGIN PGP PUBLIC KEY BLOCK")
    s.policy.encrypt_public_key = None
    session.commit()
    jobs.queue_configure(session, s.policy, s.target, s.host, "storage")
    assert "encrypt_key" not in sent[-1][2]


def test_a_new_proxy_target_does_not_block_its_first_host(session, sent):
    """Isolated-network lab, 2026-11-23: a new proxy target's first host was
    checked before any Prepare had started the proxy, failed, and that
    failure refused its first policy -- the one whose Prepare would start
    the proxy."""
    s = _on_proxy(session)
    s.policy.storage_acked_version = 0
    session.commit()
    assert _answer(session, s, sent, reachable=False, error="connection refused")
    assert reach.state(session, s.host) is None and not reach.blocked(session, s.host)
    s.policy.storage_acked_version = 1  # the storage host took its configure
    session.commit()
    assert reach.blocked(session, s.host)


def test_a_failed_proxy_check_is_asked_again_after_a_quarter_hour(session, sent):
    s = _on_proxy(session)
    _answer(session, s, sent, reachable=False, error="connection refused")
    row = session.query(reach.models.BackupReach).filter_by(host_id=s.host.id).one()
    assert not reach.due(session, s.host, now=row.checked_at + timedelta(minutes=14))
    assert reach.due(session, s.host, now=row.checked_at + reach.PROXY_RECHECK_FAILED)
