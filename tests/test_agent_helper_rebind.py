# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""``POST /api/agent/helper-rebind``: a statement, signed for the asking host,
that moves its root helper from the id of a DELETED host (Bryan's decision
2026-12-27) -- issued only for an approved, authenticated host whose old id no
longer exists anywhere on this server."""

# pylint: disable=redefined-outer-name

import uuid
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from backend.api import agent_helper_rebind as api
from backend.persistence import models
from backend.security import command_keys, signed_command

NEW = "a374a53c-0b8e-4f0a-9d2c-6f5e4d3c2b1a"
OLD = "9d6cd2cf-1a2b-4c3d-8e4f-5a6b7c8d9e0f"
OTHER = "0b3c6a5e-9f0e-4d43-a3a6-3f3d2a7c1e11"


def _host(session, host_id, approval="approved"):
    session.add(
        models.Host(
            id=uuid.UUID(host_id), fqdn=f"{host_id[:8]}.example", active=True,
            status="up", approval_status=approval, host_token=f"t-{host_id}",
        )
    )  # fmt: skip
    session.commit()


def _call(session, from_host_id, host_id=NEW):
    payload = api.RebindRequest(host_id=host_id, from_host_id=from_host_id)

    def verify(db, hid, _token, _request):
        return db.query(models.Host).filter(models.Host.id == uuid.UUID(hid)).one()

    with patch.object(
        api, "_authenticated_host_id", return_value=host_id
    ), patch.object(api, "_host_session", side_effect=lambda _h, db: db), patch.object(
        api, "_verify_host", side_effect=verify
    ), patch.object(
        api, "refuse_plain_if_required"
    ):
        return api.agent_helper_rebind(
            request=SimpleNamespace(), payload=payload, authorization="Bearer x",
            x_host_token="t", db=session,
        )  # fmt: skip


def _refused(session, from_host_id, host_id=NEW):
    with pytest.raises(HTTPException) as caught:
        _call(session, from_host_id, host_id)
    return caught.value


def _audits(session):
    return [
        (row.result, (row.details or {}).get("reason"))
        for row in session.query(models.AuditLog).all()
        if str(row.description).startswith("Root helper rebind")
    ]


def test_a_deleted_old_host_gets_a_statement_signed_for_the_new_one(db_session):
    _host(db_session, NEW)
    response = _call(db_session, OLD.upper())
    assert response.headers["cache-control"] == "no-store"
    statement = __import__("json").loads(response.body)["statement"]
    assert statement["message_type"] == "helper_rebind"
    assert statement["data"] == {"purpose": "helper_rebind", "from_host_id": OLD,
                                 "to_host_id": NEW}  # fmt: skip
    meta = statement["signature"]
    assert meta["host_id"] == NEW
    assert meta["expires_at"] - meta["issued_at"] == api.STATEMENT_SECONDS
    # Genuine under the keys the server announces (as the helper checks it).
    keys = {key.kid: key for key in command_keys.published()}
    signed_command.verify(statement, keys, NEW, meta["issued_at"])
    assert [r for r, _reason in _audits(db_session)] == ["SUCCESS"]


def test_an_old_host_that_still_exists_is_refused(db_session):
    _host(db_session, NEW)
    _host(db_session, OLD)
    error = _refused(db_session, OLD)
    assert error.status_code == 409
    assert error.detail["code"] == "from_host_exists"
    assert "reset-pin" in error.detail["message"]
    assert _audits(db_session) == [("FAILURE", "from_host_exists")]


def test_an_unapproved_host_is_refused(db_session):
    _host(db_session, NEW, approval="pending")
    error = _refused(db_session, OLD)
    assert (error.status_code, error.detail["code"]) == (403, "host_not_approved")


def test_the_same_id_or_a_malformed_one_is_refused(db_session):
    _host(db_session, NEW)
    error = _refused(db_session, NEW.upper())
    assert (error.status_code, error.detail["code"]) == (409, "same_host")
    error = _refused(db_session, "not-a-host")
    assert (error.status_code, error.detail["code"]) == (400, "bad_from_host")


def test_the_hosts_tokens_are_checked_first(db_session):
    payload = api.RebindRequest(host_id=NEW, from_host_id=OLD)
    with patch.object(
        api, "_authenticated_host_id", side_effect=HTTPException(status_code=401)
    ), patch.object(api, "refuse_plain_if_required"), patch.object(
        api.command_keys, "sign_statement"
    ) as sign:
        with pytest.raises(HTTPException) as caught:
            api.agent_helper_rebind(
                request=SimpleNamespace(), payload=payload, authorization=None,
                x_host_token=None, db=db_session,
            )  # fmt: skip
    assert caught.value.status_code == 401
    sign.assert_not_called()


def test_a_server_that_cannot_sign_says_so(db_session):
    _host(db_session, NEW)
    with patch.object(api.command_keys, "sign_statement", return_value=None):
        error = _refused(db_session, OLD)
    assert (error.status_code, error.detail["code"]) == (503, "cannot_sign")


class _Ctx:
    def __init__(self, session):
        self.session = session

    def __enter__(self):
        return self.session

    def __exit__(self, *_):
        return False


@pytest.mark.parametrize("fail", [None, "registry", "tenant"])
def test_every_tenant_database_is_searched_and_a_failure_refuses(
    db_session, engine, fail
):
    """Multi-tenancy: the old host in a tenant's database still exists; a
    database that cannot be searched is a refusal, never a yes."""
    _host(db_session, OLD)  # the tenant database's row (same engine)
    rows = SimpleNamespace(distinct=lambda: SimpleNamespace(all=lambda: [("t-1",)]))
    registry = SimpleNamespace(query=lambda _column: rows)

    def partition_session(partition):
        assert partition == api.partitions.PARTITION_REGISTRY
        if fail == "registry":
            raise RuntimeError("registry down")
        return _Ctx(registry)

    def resolve_engine(partition, tenant_id):
        assert (partition, tenant_id) == (api.partitions.PARTITION_TENANT, "t-1")
        if fail == "tenant":
            raise RuntimeError("tenant unreachable")
        return engine

    with patch.object(
        api.config, "is_multitenancy_enabled", return_value=True
    ), patch.object(
        api.partitions, "partition_session", side_effect=partition_session
    ), patch.object(
        api.partitions, "resolve_engine", side_effect=resolve_engine
    ):
        if fail:
            with pytest.raises(api.LookupFailed):
                api.host_exists_anywhere(uuid.UUID(OTHER))
        else:
            assert api.host_exists_anywhere(uuid.UUID(OLD)) is True
            assert api.host_exists_anywhere(uuid.UUID(OTHER)) is False


def test_a_lookup_failure_is_a_503(db_session):
    _host(db_session, NEW)
    with patch.object(
        api, "host_exists_anywhere", side_effect=api.LookupFailed("registry down")
    ):
        error = _refused(db_session, OLD)
    assert (error.status_code, error.detail["code"]) == (503, "lookup_failed")
