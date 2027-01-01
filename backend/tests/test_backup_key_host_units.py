# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Reading tenant-keyed backups through the tenant's key host (ROADMAP
28.5): the pure rules.  Only the current repository of a policy sealed to
the tenant's own key routes to the key host; every refusal says how to get
back by hand; a fresh off-site copy after a rekey stays the copy of its
policy's repository; and the cost of each way out is stated up front."""

import re
from types import SimpleNamespace

import pytest

from backend.services import backup_jobs as jobs
from backend.services import backup_key_host as key_host
from backend.services import backup_key_host_runs as kh_runs
from backend.services import backup_rekey_replica as rekey_replica
from backend.services import backup_replicas as replicas


def _policy(**over):
    fields = {"encrypt_public_key": "pub", "encrypt_key_ref": None,
              "server_preset": False, "tenant_keyed": True}  # fmt: skip
    fields.update(over)
    return SimpleNamespace(**fields)


def test_only_the_current_repository_of_a_tenant_keyed_policy_routes():
    assert key_host.routes(_policy(), jobs.CURRENT)
    assert not key_host.routes(_policy(), jobs.PREVIOUS)  # an older repository
    assert not key_host.routes(_policy(tenant_keyed=False), jobs.CURRENT)
    assert not key_host.routes(_policy(encrypt_key_ref="ref"), jobs.CURRENT)
    assert not key_host.routes(None, jobs.CURRENT)


@pytest.mark.parametrize(
    "code",
    ["no_key_host", "offline", "not_checked", key_host.MISSING, key_host.UNSAFE,
     "mismatch", "restate", "storage_restate", "anything else"],
)  # fmt: skip
def test_every_refusal_is_a_sentence_with_the_host_filled_in(code):
    text = key_host.refusal_text(code, "kh.example.com")
    assert text and "%(" not in text
    named = ("offline", "not_checked", key_host.MISSING, key_host.UNSAFE, "mismatch",
             "restate")  # fmt: skip
    # The host names in the sentence (dotted words), compared whole: the
    # named refusals name exactly this host, the others name none.
    hosts = set(re.findall(r"[\w-]+(?:\.[\w-]+)+", text))
    assert hosts == ({"kh.example.com"} if code in named else set())


def test_the_unknown_code_falls_back_to_the_hand_restore_text():
    assert key_host.refusal_text("nope") == key_host.refusal_text("no_key_host")
    assert "restate" in key_host.refusal_text("nope")


def test_abilities_tolerate_bad_rows():
    assert not key_host.abilities(None)
    assert not key_host.abilities(SimpleNamespace(abilities="not json"))
    assert not key_host.abilities(SimpleNamespace(abilities='{"a": 1}'))
    assert key_host.abilities(SimpleNamespace(abilities='["list", 2]')) == ["list", "2"]


def test_the_proxy_client_names_the_grant_run():
    assert kh_runs.client("abc") == "kh-abc"


def test_old_keys_are_needed_only_until_the_switch_undo_is_dropped():
    switched = _policy(tenant_switch_at="then", rekey_undo_dropped_at=None)
    assert kh_runs.needs_old_keys(switched)
    switched.rekey_undo_dropped_at = "later"
    assert not kh_runs.needs_old_keys(switched)
    assert not kh_runs.needs_old_keys(_policy(tenant_switch_at=None))


@pytest.mark.parametrize(
    "repo_dir, base",
    [("/srv/backup/web-pq20261227", "/srv/backup/web"),
     ("/srv/backup/web", "/srv/backup/web"),
     ("/srv/backup/web-pq2026", "/srv/backup/web-pq2026"),  # not a date
     ("/srv/backup/web-pqabcdefgh", "/srv/backup/web-pqabcdefgh"),
     ("", "")],
)  # fmt: skip
def test_a_fresh_copy_is_still_the_copy_of_its_policy_repository(repo_dir, base):
    assert replicas.fresh_base(repo_dir) == base


def test_the_cost_of_each_way_out_is_stated():
    policy = SimpleNamespace(repository_bytes=40 << 20)
    cost = rekey_replica.cost(policy, SimpleNamespace(repository_bytes=None))
    assert cost["across_files"] == 10
    assert cost["across_bytes"] == 10 * rekey_replica.HEADER_BYTES
    assert cost["fresh_bytes"] == 40 << 20
    assert cost["early_deletion_usd"] == 0 and cost["retrieval_usd"] == 0
    tiny = rekey_replica.cost(SimpleNamespace(repository_bytes=0),
                              SimpleNamespace(repository_bytes=0))  # fmt: skip
    assert tiny["across_files"] == 1  # never a zero estimate
