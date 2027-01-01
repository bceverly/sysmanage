# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Operator-blind backup keys for tenants (ROADMAP 28.5): the pure rules.
A policy keyed to a tenant's own key is one SysManage cannot read; secret
keys never get in; the sealed copy is checked before gpg is asked; and
nothing applies outside a tenant of a multi-tenant server."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.api import backups_key_host as key_host_api
from backend.api import backups_tenant_key as key_api
from backend.services import backup_jobs as jobs
from backend.services import backup_sealed_copy as sealed_copy
from backend.services import backup_tenant_key as tenant_key


def _policy(**over):
    fields = {"encrypt_public_key": "pub", "encrypt_key_ref": None,
              "server_preset": False, "tenant_keyed": False}  # fmt: skip
    fields.update(over)
    return SimpleNamespace(**fields)


def test_a_tenant_keyed_policy_is_one_sysmanage_cannot_read():
    assert jobs.escrow_keyed(_policy(tenant_keyed=True))
    assert jobs.escrow_keyed(_policy(server_preset=True))
    assert not jobs.escrow_keyed(_policy())
    # A key in OpenBAO, or no encryption at all, is not held elsewhere.
    assert not jobs.escrow_keyed(_policy(tenant_keyed=True, encrypt_key_ref="ref"))
    assert not jobs.escrow_keyed(_policy(tenant_keyed=True, encrypt_public_key=None))


def test_refusals_name_the_tenant_key_only_for_a_tenant_keyed_policy():
    assert tenant_key.refusal_code("escrow_keyed", _policy(tenant_keyed=True)) == (
        "tenant_keyed"
    )
    assert tenant_key.refusal_code("escrow_keyed", _policy(server_preset=True)) == (
        "escrow_keyed"
    )
    assert tenant_key.refusal_code(None, _policy(tenant_keyed=True)) is None
    assert tenant_key.refusal_text(_policy(tenant_keyed=True)) == (
        tenant_key.TENANT_KEY_ONLY
    )


@pytest.mark.parametrize(
    "text",
    [
        # nosemgrep: generic.secrets.security.detected-pgp-private-key-block.detected-pgp-private-key-block -- a fake armor header with no key in it, to prove secret keys are refused
        "-----BEGIN PGP PRIVATE KEY BLOCK-----\nx\n",
        "restate-secret-key 1\nid 0123456789ABCDEF\nseed x\n",
        42,
        "x" * (tenant_key.MAX_KEY_BYTES + 1),
    ],
)
def test_only_a_public_key_is_ever_taken(text):
    with pytest.raises(tenant_key.TenantKeyRefused) as refused:
        tenant_key.inspect_key(text)
    assert refused.value.status == 422


@pytest.mark.parametrize(
    "text",
    [
        # nosemgrep: generic.secrets.security.detected-pgp-private-key-block.detected-pgp-private-key-block -- a fake armor header with no key in it, to prove secret keys are refused
        "-----BEGIN PGP PRIVATE KEY BLOCK-----\nx\n",
        "restate-secret-key 1\nseed x\n",
        "-----BEGIN PGP PUBLIC KEY BLOCK-----\nx\n",
        "-----BEGIN PGP MESSAGE-----\n" + "x" * sealed_copy.MAX_SEALED_BYTES,
        None,
    ],
)
def test_the_sealed_copy_is_refused_before_gpg_when_it_cannot_be_one(text):
    def never(*_args, **_kwargs):
        raise AssertionError("gpg was asked")

    with pytest.raises(sealed_copy.SealedCopyRefused):
        sealed_copy.recipients(text, run=never)


def test_nothing_applies_on_a_single_tenant_server():
    with patch.object(tenant_key.config, "is_multitenancy_enabled", return_value=False):
        assert tenant_key.multitenant() is False
        assert tenant_key.applies() is False


def test_every_route_needs_a_signed_in_user():
    paths = {route.path for route in key_api.router.routes}
    assert paths == {
        "/backups/tenant-key", "/backups/tenant-key/escrow",
        # the key host routes (backups_key_host), included in this router
        "/backups/tenant-key/key-host", "/backups/tenant-key/key-host/check",
        "/host/{host_id}/backup-key-host-drill", "/host/{host_id}/backup-tenant-switch",
    }  # fmt: skip
    assert key_api.router.dependencies  # JWTBearer on the whole router
    assert key_host_api.router.dependencies  # and on the key host routes too
