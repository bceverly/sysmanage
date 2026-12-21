# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The server's OpenBAO token is least privilege by default (ROADMAP 28.5):
the init helper writes the app policy and token roles, issues a periodic
token holding only that policy, keeps it in the root-only key file and
reuses it, and hands the server the root token only when asked or when
OpenBAO refused."""

import argparse
import importlib.util
import json
import re
from pathlib import Path
from unittest.mock import patch

import pytest

from backend.services import vault_service

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "openbao_init_unseal.py"
ROOT = "root-token-xyz"
APP = "app-token-abc"


@pytest.fixture(scope="module")
def helper():
    spec = importlib.util.spec_from_file_location("openbao_init_unseal_lp", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _FakeBao:
    """Answers the calls ensure_app_token makes; records them."""

    def __init__(self, known_tokens=None, refuse=()):
        self.known = dict(known_tokens or {})
        self.refuse = set(refuse)
        self.calls = []
        self.created = []
        self.policies = ["default", "root", "sysmanage-app"]
        self.bodies = {}

    def __call__(self, addr, path, method="GET", payload=None, token=None, **_):
        self.calls.append((method, path, payload, token))
        for prefix in self.refuse:
            if path.startswith(prefix):
                return 403, {"errors": ["permission denied"]}
        if path == "/v1/sys/auth":
            return 200, {"data": {"token/": {"accessor": "auth_token_t1"}}}
        if path == "/v1/sys/policies/acl?list=true":
            return 200, {"data": {"keys": list(self.policies)}}
        if method == "GET" and path in self.bodies:
            return 200, {"data": {"policy": self.bodies[path]}}
        if path == "/v1/auth/token/lookup":
            policies = self.known.get(payload["token"])
            if policies is None:
                return 403, None
            return 200, {"data": {"policies": policies}}
        if path == "/v1/auth/token/create":
            self.created.append(payload)
            self.known[APP] = ["default"] + payload["policies"]
            return 200, {"auth": {"client_token": APP}}
        return 204, None


def _paths(bao, method=None):
    return [c[1] for c in bao.calls if method is None or c[0] == method]


def test_the_policy_names_no_root_power(helper):
    policy = helper.app_policy("secret", "database")
    # No wildcard over the whole API, no sys/ beyond the listed paths, no
    # sudo on token creation (that would let the token mint any policy).
    assert 'path "*"' not in policy
    assert 'path "auth/token/create" ' not in policy
    for line in policy.splitlines():
        if '"sudo"' in line:
            assert line.startswith('path "sys/leases/revoke-prefix/database/creds/*"')
    sys_paths = re.findall(r'path "(sys/[^"]+)"', policy)
    assert set(sys_paths) == {
        "sys/mounts/database",
        "sys/leases/renew",
        "sys/leases/revoke",
        "sys/leases/revoke-prefix/database/creds/*",
        "sys/mounts/sysmanage-backup-*",
        "sys/policies/acl/sysmanage-backup-*",
    }


def test_a_new_token_holds_only_the_app_policy(helper, tmp_path):
    keyfile = tmp_path / "init.json"
    keyfile.write_text(json.dumps({"root_token": ROOT, "unseal_keys": ["k"]}))
    bao = _FakeBao()
    with patch.object(helper, "_api", bao):
        token = helper.ensure_app_token("http://bao", ROOT, str(keyfile))
    assert token == APP
    assert len(bao.created) == 1
    created = bao.created[0]
    assert created["policies"] == [helper.APP_POLICY]
    assert created["period"] and created["renewable"] and created["no_parent"]
    assert "/v1/sys/policies/acl/sysmanage-app" in _paths(bao, "PUT")
    roles = [p for p in _paths(bao, "POST") if p.startswith("/v1/auth/token/roles/")]
    assert roles == [
        "/v1/auth/token/roles/sysmanage-tenant-backup",
        "/v1/auth/token/roles/sysmanage-support-lease",
    ]
    material = json.loads(keyfile.read_text())
    assert material["app_token"] == APP and material["root_token"] == ROOT
    assert material["unseal_keys"] == ["k"]


def test_the_stored_token_is_reused_and_renewed(helper, tmp_path):
    keyfile = tmp_path / "init.json"
    keyfile.write_text(json.dumps({"root_token": ROOT, "app_token": "kept"}))
    bao = _FakeBao({"kept": ["default", helper.APP_POLICY]})
    with patch.object(helper, "_api", bao):
        assert helper.ensure_app_token("http://bao", ROOT, str(keyfile)) == "kept"
    assert not bao.created
    assert "/v1/auth/token/renew" in _paths(bao, "POST")


def test_a_stored_token_with_more_power_is_replaced(helper, tmp_path):
    keyfile = tmp_path / "init.json"
    keyfile.write_text(json.dumps({"root_token": ROOT, "app_token": "wide"}))
    bao = _FakeBao({"wide": ["root"]})
    with patch.object(helper, "_api", bao):
        assert helper.ensure_app_token("http://bao", ROOT, str(keyfile)) == APP
    assert json.loads(keyfile.read_text())["app_token"] == APP


def test_a_refusal_returns_none(helper, tmp_path):
    bao = _FakeBao(refuse=("/v1/sys/policies",))
    with patch.object(helper, "_api", bao):
        assert helper.ensure_app_token("http://bao", ROOT, None) is None
    assert not bao.created


def _args(tmp_path, root_app_token=False):
    return argparse.Namespace(
        addr="http://bao",
        keyfile=str(tmp_path / "init.json"),
        kv_mount="secret",
        db_mount="database",
        app_token_file=str(tmp_path / "openbao-token"),
        app_token_owner=None,
        root_app_token=root_app_token,
    )


def test_the_server_gets_the_least_privilege_token(helper, tmp_path):
    (tmp_path / "init.json").write_text(json.dumps({"root_token": ROOT}))
    with patch.object(helper, "_api", _FakeBao()):
        helper._deliver_app_token(_args(tmp_path), ROOT)
    assert (tmp_path / "openbao-token").read_text() == APP


def test_root_only_when_asked_or_refused(helper, tmp_path, capsys):
    (tmp_path / "init.json").write_text(json.dumps({"root_token": ROOT}))
    bao = _FakeBao()
    with patch.object(helper, "_api", bao):
        helper._deliver_app_token(_args(tmp_path, root_app_token=True), ROOT)
    assert (tmp_path / "openbao-token").read_text() == ROOT
    # No app token is made; the fixed tenant policy and roles still are.
    assert not [c for c in bao.calls if c[1] == "/v1/auth/token/create"]
    assert not [c for c in bao.calls if c[1].endswith("/sysmanage-app")]
    with patch.object(helper, "_api", _FakeBao(refuse=("/v1/auth/token/create",))):
        helper._deliver_app_token(_args(tmp_path), ROOT)
    assert (tmp_path / "openbao-token").read_text() == ROOT
    err = capsys.readouterr().err
    assert "ROOT token" in err and ROOT not in err


class _FakeVault(vault_service.VaultService):
    def __init__(self, answers):
        with patch.object(
            vault_service.config,
            "get_vault_config",
            return_value={"enabled": True, "token": "t"},
        ):
            super().__init__()
        self.answers = answers
        self.calls = []

    def _make_request(self, method, path, data=None, vault_token=None):
        self.calls.append((method, path))
        answer = self.answers.get(path)
        if isinstance(answer, Exception):
            raise answer
        return answer


def test_support_leases_go_through_their_role():
    vault = _FakeVault(
        {"auth/token/create/sysmanage-support-lease": {"auth": {"accessor": "acc"}}}
    )
    assert vault.create_support_lease(ttl_seconds=60) == "acc"
    assert vault.calls == [("POST", "auth/token/create/sysmanage-support-lease")]


def test_support_lease_falls_back_without_the_role():
    vault = _FakeVault(
        {
            "auth/token/create/sysmanage-support-lease": vault_service.VaultError(
                "no role"
            ),
            "auth/token/create": {"auth": {"accessor": "acc2"}},
        }
    )
    assert vault.create_support_lease(ttl_seconds=60) == "acc2"


def test_the_server_renews_a_periodic_token_only():
    periodic = _FakeVault({"auth/token/lookup-self": {"data": {"ttl": 3600}}})
    assert periodic.renew_own_token() is True
    assert ("POST", "auth/token/renew-self") in periodic.calls
    forever = _FakeVault({"auth/token/lookup-self": {"data": {"ttl": 0}}})
    assert forever.renew_own_token() is True
    assert ("POST", "auth/token/renew-self") not in forever.calls


def test_a_root_token_is_reported_a_periodic_one_is_not(caplog):
    root = _FakeVault(
        {"auth/token/lookup-self": {"data": {"ttl": 0, "policies": ["root"]}}}
    )
    with caplog.at_level("WARNING", logger=vault_service.logger.name):
        assert root.renew_own_token() is True
    assert "ROOT token" in caplog.text
    caplog.clear()
    app = _FakeVault(
        {
            "auth/token/lookup-self": {
                "data": {"ttl": 3600, "policies": ["default", "sysmanage-app"]}
            }
        }
    )
    with caplog.at_level("WARNING", logger=vault_service.logger.name):
        assert app.renew_own_token() is True
    assert "ROOT token" not in caplog.text


# ---------------------------------------------------------------------------
# Tenant backup key tokens: one fixed policy, written as root (2026-12-20).
# With create/update on sys/policies/acl/sysmanage-backup-* and a role that
# minted any sysmanage-backup-* policy, the app token could write a policy
# granting everything and mint a token with it.
# ---------------------------------------------------------------------------

_PB = Path(__file__).resolve().parents[1] / "scripts" / "provision_bootstrap.py"


def test_the_app_token_may_not_write_a_policy(helper):
    policy = helper.app_policy("secret", "database")
    (line,) = [x for x in policy.splitlines() if "sys/policies" in x]
    assert line == (
        'path "sys/policies/acl/sysmanage-backup-*" { capabilities = ["delete"] }'
    )


def test_the_tenant_policy_reaches_only_the_aliased_mount(helper):
    policy = helper.tenant_backup_policy("auth_token_t1")
    mount = "sysmanage-backup-{{identity.entity.aliases.auth_token_t1.name}}"
    paths = re.findall(r'path "([^"]+)"', policy)
    assert paths == [
        f"{mount}/data/*",
        f"{mount}/metadata/*",
        "auth/token/renew-self",
        "auth/token/lookup-self",
    ]
    assert '"sudo"' not in policy


def test_the_bootstrap_writes_the_same_tenant_policy(helper):
    spec = importlib.util.spec_from_file_location("provision_bootstrap_lp", _PB)
    boot = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(boot)
    assert boot.tenant_vault_policy("auth_token_t1") == helper.tenant_backup_policy(
        "auth_token_t1"
    )
    assert boot.TENANT_VAULT_POLICY == helper.TENANT_BACKUP_POLICY
    assert boot.TENANT_VAULT_ROLE == helper.TENANT_BACKUP_ROLE


def test_the_tenant_role_mints_only_the_fixed_policy(helper, tmp_path):
    keyfile = tmp_path / "init.json"
    keyfile.write_text(json.dumps({"root_token": ROOT}))
    bao = _FakeBao()
    with patch.object(helper, "_api", bao):
        assert helper.ensure_app_token("http://bao", ROOT, str(keyfile)) == APP
    (role,) = [
        c[2]
        for c in bao.calls
        if c[1] == "/v1/auth/token/roles/sysmanage-tenant-backup"
    ]
    assert role["allowed_policies"] == ["sysmanage-tenant-backup"]
    assert role["allowed_policies_glob"] == []
    assert role["allowed_entity_aliases"] == ["*-*-*-*-*"]
    (fixed,) = [
        c[2]["policy"]
        for c in bao.calls
        if c[1] == "/v1/sys/policies/acl/sysmanage-tenant-backup"
    ]
    assert "aliases.auth_token_t1.name" in fixed


def test_old_tenant_policies_are_put_back_and_strangers_removed(helper, tmp_path):
    tenant = "0f3c2a1b-aaaa-bbbb-cccc-000000000001"
    keyfile = tmp_path / "init.json"
    keyfile.write_text(json.dumps({"root_token": ROOT}))
    bao = _FakeBao()
    bao.policies += [f"sysmanage-backup-{tenant}", "sysmanage-backup-evil"]
    with patch.object(helper, "_api", bao):
        helper.ensure_app_token("http://bao", ROOT, str(keyfile))
    rewritten = [
        c
        for c in bao.calls
        if c[1] == f"/v1/sys/policies/acl/sysmanage-backup-{tenant}"
    ]
    assert [c[0] for c in rewritten] == ["PUT"]
    assert rewritten[0][2]["policy"] == helper.legacy_tenant_policy(
        f"sysmanage-backup-{tenant}"
    )
    removed = [c for c in bao.calls if c[1].endswith("/sysmanage-backup-evil")]
    assert [c[0] for c in removed] == ["DELETE"]


_OLD_PROVISIONER = """path "sys/mounts/sysmanage-backup-*" { capabilities = ["create", "update", "read", "delete"] }
path "sys/policies/acl/sysmanage-backup-*" { capabilities = ["create", "update", "read", "delete"] }
path "auth/token/create/sysmanage-tenant-backup" { capabilities = ["create", "update"] }
"""


def test_an_upgraded_provisioner_policy_loses_its_policy_writes(helper, tmp_path):
    """The policy bootstrap wrote before 2026-12-20 stays until bootstrap runs
    again; each OpenBAO start takes the writes away (lab: 3.16.1.21)."""
    keyfile = tmp_path / "init.json"
    keyfile.write_text(json.dumps({"root_token": ROOT}))
    bao = _FakeBao()
    bao.bodies["/v1/sys/policies/acl/sysmanage-provisioner"] = _OLD_PROVISIONER
    with patch.object(helper, "_api", bao):
        helper.ensure_app_token("http://bao", ROOT, str(keyfile))
    (put,) = [
        c
        for c in bao.calls
        if c[0] == "PUT" and c[1] == "/v1/sys/policies/acl/sysmanage-provisioner"
    ]
    text = put[2]["policy"]
    assert (
        'path "sys/policies/acl/sysmanage-backup-*" { capabilities = ["delete"] }'
        in text
    )
    assert text.count("\n") == _OLD_PROVISIONER.count("\n")
    assert 'path "sys/mounts/sysmanage-backup-*" { capabilities = ["create"' in text


def test_a_tightened_or_missing_provisioner_policy_is_left_alone(helper, tmp_path):
    keyfile = tmp_path / "init.json"
    keyfile.write_text(json.dumps({"root_token": ROOT}))
    for bodies in ({}, {"/v1/sys/policies/acl/sysmanage-provisioner": "x"}):
        bao = _FakeBao()
        bao.bodies.update(bodies)
        with patch.object(helper, "_api", bao):
            helper.ensure_app_token("http://bao", ROOT, str(keyfile))
        assert not [
            c
            for c in bao.calls
            if c[0] == "PUT" and c[1].endswith("/sysmanage-provisioner")
        ]


def test_without_the_token_mount_nothing_is_half_written(helper, tmp_path):
    keyfile = tmp_path / "init.json"
    keyfile.write_text(json.dumps({"root_token": ROOT}))
    bao = _FakeBao(refuse=("/v1/sys/auth",))
    with patch.object(helper, "_api", bao):
        assert helper.ensure_app_token("http://bao", ROOT, str(keyfile)) is None
    assert not [c for c in bao.calls if c[1].startswith("/v1/auth/token/roles/")]


def test_the_root_escape_hatch_still_writes_the_roles(helper, tmp_path):
    keyfile = tmp_path / "init.json"
    keyfile.write_text(json.dumps({"root_token": ROOT}))
    bao = _FakeBao()
    args = argparse.Namespace(
        root_app_token=True,
        addr="http://bao",
        keyfile=str(keyfile),
        app_token_file=str(tmp_path / "tok"),
        app_token_owner=None,
        kv_mount="secret",
        db_mount="database",
    )
    with patch.object(helper, "_api", bao), patch.object(helper, "_write_app_token"):
        helper._deliver_app_token(args, ROOT)  # pylint: disable=protected-access
    assert "/v1/auth/token/roles/sysmanage-tenant-backup" in _paths(bao, "POST")
