# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Each tenant's backup keys in its own OpenBAO mount (ROADMAP 27.4, Bryan
2026-12-02): written there with the tenant's own token, read only with it,
the server's token unable to read them, one tenant's token unable to read
another's, and existing keys moved over -- copied, checked, re-pointed,
committed, and only then deleted -- with the old path read until the move
has finished.

OpenBAO is a small fake here that enforces each token's policy paths, so the
policy text the engine writes is what is tested.  The engine half (making
the mount, policy and token) runs against a scratch build of
``multitenancy_engine`` (``SYSMANAGE_MT_ENGINE_SO``) and skips without one."""

# pylint: disable=redefined-outer-name,protected-access,unused-argument
# pylint: disable=attribute-defined-outside-init

import importlib.util
import re
import uuid
from pathlib import Path
from datetime import datetime
from unittest.mock import patch

import pytest

from backend.persistence import models
from backend.persistence.tenant_context import tenant_scope
from backend.services import backup_keys_read
from backend.services import tenant_key_vault as tkv
from backend.services import tenant_secret_scope as scope
from tests.services.test_backup_results import _setup

ACME, GLOBEX = str(uuid.uuid4()), str(uuid.uuid4())
# nosemgrep: detected-pgp-private-key-block -- a truncated armor header as test input, no key material
ARMORED = "-----BEGIN PGP PRIVATE KEY BLOCK-----\nsecret\n"
SERVER = "server-token"
_SPEC = importlib.util.spec_from_file_location(
    "provision_bootstrap_for_tkv",
    Path(__file__).resolve().parents[1] / "scripts" / "provision_bootstrap.py",
)
boot = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(boot)


class Denied(Exception):
    """OpenBAO's 403."""


class FakeBao:
    """Mounts, policies and tokens; every path checked against the token's
    policies (``path "<prefix>*"`` rules)."""

    def __init__(self):
        self.data, self.mounts, self.policies = {}, {"secret"}, {}
        self.tokens = {SERVER: ["server"]}
        self.policies["server"] = ['path "secret/data/*" {}', 'path "sys/*" {}',
                                   'path "auth/token/create/*" {}',
                                   'path "auth/token/revoke-accessor" {}']  # fmt: skip

    def allowed(self, token, path):
        for name in self.tokens.get(token, []):
            for rule in self.policies.get(name, []):
                found = re.match(r'path "([^"]+)"', rule)
                if found and (path == found.group(1)
                              or path.startswith(found.group(1).rstrip("*"))):  # fmt: skip
                    return True
        return False


class FakeClient:
    """VaultService's surface, acting with ``token`` against FakeBao."""

    def __init__(self, bao):
        self.bao, self.token, self.mount_path = bao, SERVER, "secret"
        self.session = type("S", (), {"headers": {}})()

    def _check(self, path):
        if not self.bao.allowed(self.token, path):
            raise Denied(path)

    def store_secret(self, secret_name, secret_data, secret_type, secret_subtype=None):
        path = f"{self.mount_path}/data/secrets/{secret_type}/{secret_subtype}/{uuid.uuid4()}"
        self._check(path)
        assert path.split("/")[0] in self.bao.mounts, "no such mount"
        self.bao.data[path] = {"name": secret_name, "content": secret_data,
                               "secret_type": secret_type, "secret_subtype": secret_subtype}  # fmt: skip
        return {"vault_path": path}

    def retrieve_secret(self, path, vault_token=None):
        self._check(path)
        return dict(self.bao.data[path])

    def delete_secret(self, path, vault_token=None):
        self._check(path)
        self.bao.data.pop(path, None)
        return True

    def make_raw_request(self, method, path, data=None):
        self._check(path)
        if path.startswith("sys/mounts/"):
            name = path[len("sys/mounts/") :]
            if method == "GET":
                return {"type": "kv"} if name in self.bao.mounts else {}
            if method == "POST":
                self.bao.mounts.add(name)
            if method == "DELETE":
                self.bao.mounts.discard(name)
            return {}
        if path.startswith("sys/policies/acl/"):
            name = path[len("sys/policies/acl/") :]
            if method == "DELETE":
                self.bao.policies.pop(name, None)
            else:
                self.bao.policies[name] = data["policy"].splitlines()
            return {}
        if path.startswith("auth/token/create/"):
            token = f"tok-{uuid.uuid4()}"
            self.bao.tokens[token] = list(data["policies"])
            alias = data.get("entity_alias")
            if alias and data["policies"] == [boot.TENANT_VAULT_POLICY]:
                # The fixed templated policy, as OpenBAO resolves it for a
                # token tied to this entity alias.
                mount = f"{tkv.MOUNT_PREFIX}{alias}"
                self.bao.policies[f"alias:{alias}"] = [
                    f'path "{mount}/data/*" {{}}',
                    f'path "{mount}/metadata/*" {{}}',
                    'path "auth/token/renew-self" {}',
                    'path "auth/token/lookup-self" {}',
                ]
                self.bao.tokens[token] = [f"alias:{alias}"]
            return {"auth": {"client_token": token, "accessor": f"acc-{token}"}}
        if path == "auth/token/lookup-self":
            return {"data": {"ttl": 3000000}} if self.token in self.bao.tokens else {}
        if path == "auth/token/revoke-accessor":
            self.bao.tokens.pop(data["accessor"][4:], None)
        return {}


class FakeSecrets:
    def __init__(self):
        self.bags = {}

    def get_tenant_secret(self, tenant_id, name, default=None):
        return self.bags.get(str(tenant_id), {}).get(name, default)

    def store_tenant_secrets(self, tenant_id, values):
        self.bags.setdefault(str(tenant_id), {}).update(values)
        return True


@pytest.fixture
def bao(monkeypatch):
    fake, secrets, settings = FakeBao(), FakeSecrets(), {}
    monkeypatch.setattr(tkv, "_vault_service", lambda: FakeClient(fake))
    monkeypatch.setattr(
        tkv, "_token", lambda t: secrets.get_tenant_secret(t, tkv.TOKEN_SECRET)
    )
    monkeypatch.setattr(tkv, "migrated", lambda t: settings.get(str(t), False))
    monkeypatch.setattr(
        tkv, "_mark_migrated", lambda t, done: settings.__setitem__(str(t), done)
    )
    fake.secrets, fake.settings = secrets, settings
    return fake


def _tenant_vault(bao, tenant):
    """The mount, policy and token the engine makes (written as it writes it)."""
    mount = tkv.mount_name(tenant)
    bao.mounts.add(mount)
    bao.policies[mount] = [
        f'path "{mount}/data/*" {{}}',
        f'path "{mount}/metadata/*" {{}}',
    ]
    token = f"tok-{tenant}"
    bao.tokens[token] = [mount]
    bao.secrets.store_tenant_secrets(tenant, {tkv.TOKEN_SECRET: token})
    return token


def test_keys_are_written_to_and_read_from_the_tenants_own_mount(bao):
    _tenant_vault(bao, ACME)
    with tenant_scope(ACME):
        ref = tkv.vault_for_writes().store_secret("k", ARMORED, "backup_key", ACME)[
            "vault_path"
        ]
        assert ref.startswith(
            f"sysmanage-backup-{ACME}/data/secrets/backup_key/{ACME}/"
        )
        assert tkv.vault_for_reference(ref).retrieve_secret(ref)["content"] == ARMORED
    with pytest.raises(Denied):  # the server's own token cannot read it
        FakeClient(bao).retrieve_secret(ref)


def test_one_tenants_token_never_opens_the_others_mount(bao):
    _tenant_vault(bao, ACME)
    _tenant_vault(bao, GLOBEX)
    with tenant_scope(GLOBEX):
        ref = tkv.vault_for_writes().store_secret("k", ARMORED, "backup_key", GLOBEX)[
            "vault_path"
        ]
    with tenant_scope(ACME), pytest.raises(scope.ForeignSecret):
        tkv.vault_for_reference(ref)
    acme = tkv.client_for_token(f"tok-{ACME}")
    with pytest.raises(Denied):  # and OpenBAO refuses it too, by policy
        acme.retrieve_secret(ref)


def test_without_a_mount_writes_fall_back_to_the_shared_mount(bao):
    with tenant_scope(ACME), patch.object(tkv, "_engine", return_value=None):
        ref = tkv.vault_for_writes().store_secret("k", ARMORED, "backup_key", ACME)[
            "vault_path"
        ]
        assert ref.startswith("secret/data/secrets/backup_key/")
        assert tkv.vault_for_reference(ref).retrieve_secret(ref)["content"] == ARMORED


def _old_keys(session, bao):
    s = _setup(session)
    old = FakeClient(bao).store_secret("key", ARMORED, "backup_key", ACME)["vault_path"]
    s.policy.encrypt_public_key, s.policy.encrypt_key_ref = "PUB", old
    session.add(models.BackupPolicyKey(
        id=uuid.uuid4(), policy_id=s.policy.id, fingerprint="F" * 40, key_ref=old,
        created_at=datetime(2026, 12, 1),
    ))  # fmt: skip
    session.commit()
    return s, old


def test_existing_keys_move_and_the_old_copy_goes_only_after(session, bao):
    s, old = _old_keys(session, bao)
    # Before the move: the old path is still read.
    with tenant_scope(ACME):
        assert backup_keys_read.secret_keys(s.policy, db=session) == [ARMORED]
    _tenant_vault(bao, ACME)
    assert tkv.migrate(session, ACME) == 1
    new = s.policy.encrypt_key_ref
    assert new.startswith(f"sysmanage-backup-{ACME}/") and old not in bao.data
    assert {k.key_ref for k in session.query(models.BackupPolicyKey)} == {new}
    assert bao.settings[ACME] is True
    with tenant_scope(ACME):
        assert backup_keys_read.secret_keys(s.policy, db=session) == [ARMORED]
        with pytest.raises(tkv.KeyVaultRefused):  # moved: the old path is retired
            tkv.vault_for_reference(old)


def test_a_failed_copy_leaves_every_key_where_its_row_says(session, bao):
    s, old = _old_keys(session, bao)
    _tenant_vault(bao, ACME)
    with patch.object(tkv, "_copy", side_effect=tkv.KeyVaultRefused("not_verified")):
        assert tkv.migrate(session, ACME) == 0
    assert s.policy.encrypt_key_ref == old and old in bao.data
    assert not bao.settings.get(ACME)


def test_a_key_written_to_the_shared_mount_later_reopens_the_move(session, bao):
    _tenant_vault(bao, ACME)
    assert (
        tkv.migrate(session, ACME) == 0 and bao.settings[ACME] is True
    )  # nothing to move
    s, _old = _old_keys(session, bao)  # an older backup engine wrote one there
    assert tkv.migrate(session, ACME) == 1
    assert tkv.tenant_of_reference(s.policy.encrypt_key_ref) == ACME


def test_the_bootstrap_lets_the_server_make_tenant_mounts_and_nothing_more():
    calls = []

    def bao(_addr, _token, method, path, payload=None):
        calls.append((method, path, payload))
        return 200, {}

    def bao_answering_auth(addr, token, method, path, payload=None):
        if path == "sys/auth":
            return 200, {"data": {"token/": {"accessor": "auth_token_x1"}}}
        return bao(addr, token, method, path, payload)

    with patch.object(boot, "_bao", bao_answering_auth):
        boot._write_scoped_policy("a", "t", "secret", "database")
        boot._write_tenant_vault_role("a", "t")
    policy = calls[0][2]["policy"]
    assert 'path "sys/mounts/sysmanage-backup-*"' in policy
    assert 'path "auth/token/create/sysmanage-tenant-backup"' in policy
    # It may delete the per-tenant policies of old tenants, never write one
    # (a policy it writes could grant its own token everything).
    assert (
        'path "sys/policies/acl/sysmanage-backup-*" { capabilities = ["delete"] }'
        in policy
    )
    assert calls[1][1] == "sys/policies/acl/sysmanage-tenant-backup"
    fixed = calls[1][2]["policy"]
    assert "sysmanage-backup-{{identity.entity.aliases.auth_token_x1.name}}" in fixed
    role = calls[2][2]
    assert calls[2][1] == "auth/token/roles/sysmanage-tenant-backup"
    assert role["allowed_policies"] == ["sysmanage-tenant-backup"]
    assert role["allowed_policies_glob"] == [] and role["orphan"]
    assert role["allowed_entity_aliases"] == ["*-*-*-*-*"]


# ---------------------------------------------------------------------------
# The engine: making the mount, the policy and the token
# ---------------------------------------------------------------------------


@pytest.fixture
def vault_engine():
    from tests.test_backup_pool_isolation import _load_engine  # noqa: PLC0415

    mod = _load_engine()
    if mod is None or not hasattr(mod, "ensure_tenant_backup_vault"):
        pytest.skip("this multitenancy_engine build predates tenant key mounts")
    return mod


def _ensure(mod, bao, tenant):
    return mod.ensure_tenant_backup_vault(
        tenant, vault=FakeClient(bao), secrets=bao.secrets,
        client_for=tkv.client_for_token,
    )  # fmt: skip


def test_the_engine_makes_each_tenants_mount_policy_and_token_once(vault_engine, bao):
    made = _ensure(vault_engine, bao, ACME)
    assert (
        made["mount"] and made["token"] and made["mount_name"] == tkv.mount_name(ACME)
    )
    again = _ensure(vault_engine, bao, ACME)
    assert not again["mount"] and not again["token"]  # idempotent: kept
    _ensure(vault_engine, bao, GLOBEX)
    acme, globex = (
        bao.secrets.get_tenant_secret(t, tkv.TOKEN_SECRET) for t in (ACME, GLOBEX)
    )
    assert acme != globex
    a_client = tkv.client_for_token(acme, tkv.mount_name(ACME))
    ref = a_client.store_secret("k", ARMORED, "backup_key", ACME)["vault_path"]
    with pytest.raises(Denied):
        tkv.client_for_token(globex).retrieve_secret(ref)
    with pytest.raises(Denied):
        FakeClient(bao).retrieve_secret(ref)  # the server's token: no


def test_tenant_deletion_keeps_the_keys_unless_they_are_to_be_deleted(
    vault_engine, bao
):
    _ensure(vault_engine, bao, ACME)
    token = bao.secrets.get_tenant_secret(ACME, tkv.TOKEN_SECRET)
    vault_engine.teardown_tenant_backup_vault(ACME, False, vault=FakeClient(bao),
                                              secrets=bao.secrets)  # fmt: skip
    assert token not in bao.tokens and tkv.mount_name(ACME) in bao.mounts
    vault_engine.teardown_tenant_backup_vault(ACME, True, vault=FakeClient(bao),
                                              secrets=bao.secrets)  # fmt: skip
    assert tkv.mount_name(ACME) not in bao.mounts


class _NoRoleEngine:
    """An engine whose OpenBAO has no tenant token role yet (an installation
    that has not rerun the bootstrap), or that fails some other way."""

    def __init__(self, message):
        self.message = message

    def ensure_tenant_backup_vault(self, tenant_id):
        raise RuntimeError(self.message)


def test_a_missing_token_role_says_the_one_step_without_a_traceback(bao, caplog):
    assert tkv.TENANT_VAULT_ROLE == boot.TENANT_VAULT_ROLE
    engine = _NoRoleEngine(
        'Vault API error: {"errors":["unknown role sysmanage-tenant-backup"]}'
    )
    with patch.object(tkv, "_engine", return_value=engine):
        assert tkv.ensure(ACME) is None
    (record,) = [r for r in caplog.records if r.name == tkv.logger.name]
    assert record.levelname == "WARNING" and record.exc_info is None
    assert "make provision-bootstrap" in record.getMessage()
    assert ACME in record.getMessage()


def test_any_other_mount_failure_is_still_logged_with_its_traceback(bao, caplog):
    with patch.object(tkv, "_engine", return_value=_NoRoleEngine("permission denied")):
        assert tkv.ensure(ACME) is None
    (record,) = [r for r in caplog.records if r.name == tkv.logger.name]
    assert record.levelname == "ERROR" and record.exc_info is not None


def test_another_tenants_shared_mount_key_is_refused_for_every_caller(bao):
    """Found in the 27.4 lab proof (2026-12-02): a reference under another
    tenant's path in the SHARED mount (a key from before the move) came back
    with the server's client, so a caller without the key release's own check
    (the signing key, the break-glass export) could read it."""
    theirs = f"secret/data/secrets/backup_key/{GLOBEX}/k1"
    with tenant_scope(ACME), pytest.raises(scope.ForeignSecret):
        tkv.vault_for_reference(theirs)
    with pytest.raises(scope.ForeignSecret):
        tkv.vault_for_reference(theirs, tenant_id=ACME)
    with tenant_scope(GLOBEX):  # its own tenant still reads it
        assert tkv.vault_for_reference(theirs) is not None
    server = "secret/data/secrets/backup_key/server/k1"  # server scope: never foreign
    with tenant_scope(ACME):
        assert tkv.vault_for_reference(server) is not None
