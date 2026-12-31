# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""An OpenBAO outage is seen everywhere (ROADMAP 28.5): the identity
provider secrets (OIDC client secret, SAML SP key, SCIM bearer token) and a
Mac's volume owner password say that OpenBAO is down instead of "invalid
token", "could not be resolved" or a bare "check that it is running"."""

# pylint: disable=redefined-outer-name,protected-access

import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.api import external_idp, scim, sso_session, sso_state
from backend.persistence import models
from backend.persistence.db import Base
from backend.services import openbao_health
from backend.services import volume_owner_credentials as credentials
from backend.services import volume_owner_dispatch as dispatch

SEALED = "The secret store (OpenBAO) is sealed, so this cannot be done now."
CONSOLE = "https://console.example.com"
REF = "secret/data/secrets/idp/server/abc"
PASSWORD = "c0rrect-H0rse-volume-owner"  # nosec B105  # a test value


@pytest.fixture
def down():
    with patch.object(openbao_health, "outage_detail", return_value=SEALED):
        yield


@pytest.fixture
def up():
    with patch.object(openbao_health, "outage_detail", return_value=None):
        yield


@pytest.fixture
def unreadable():
    with patch.object(external_idp, "_resolve_secret", return_value=None):
        yield


@pytest.fixture
def console():
    with patch.object(sso_session, "_console_url", return_value=CONSOLE):
        yield


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()
    engine.dispose()


# --- _resolve_required --------------------------------------------------------


def test_a_resolved_secret_is_returned_without_asking_openbao():
    with patch.object(external_idp, "_resolve_secret", return_value="s3"), patch.object(
        openbao_health, "outage_detail"
    ) as asked:
        assert external_idp._resolve_required(REF) == "s3"
    asked.assert_not_called()


@pytest.mark.parametrize("secret_id", [None, "", "literal:"])
def test_no_reference_or_a_literal_never_blames_openbao(secret_id, down):
    assert not external_idp._resolve_required(secret_id)


def test_an_unread_secret_while_openbao_is_down_is_a_503_naming_it(down, unreadable):
    with pytest.raises(HTTPException) as refused:
        external_idp._resolve_required(REF)
    assert refused.value.status_code == 503
    assert refused.value.detail == SEALED
    assert external_idp._reason(refused.value) == sso_session.REASON_SECRET_STORE


def test_an_unread_secret_with_openbao_up_keeps_the_old_answer(up, unreadable):
    assert external_idp._resolve_required(REF) is None


def test_other_refusals_keep_their_reason():
    assert external_idp._reason(HTTPException(status_code=403)) is None


# --- OIDC / SAML sign-in ------------------------------------------------------


def test_oidc_callback_lands_with_the_secret_store_reason(db, console, down):
    provider_id = uuid.uuid4()
    db.add(
        models.ExternalIdpProvider(
            id=provider_id,
            name="Okta",
            type="oidc",
            enabled=True,
            oidc_client_secret_secret_id=REF,
        )
    )
    db.commit()
    sso_state.save(db, "state-1", provider_id)
    request = MagicMock()
    request.query_params = {"code": "c", "state": "state-1"}
    engine = MagicMock()
    with patch("backend.api.external_idp.module_loader") as loader, patch.object(
        external_idp, "_resolve_secret", return_value=None
    ):
        loader.get_module.return_value = engine
        result = external_idp.oidc_callback(str(provider_id), request, db)
    assert result.headers["location"] == (
        f"{CONSOLE}/login/sso?error=secret_store_unavailable"
    )
    engine.exchange_oidc_code.assert_not_called()


def _saml_provider(secret_id=REF):
    return SimpleNamespace(
        id=uuid.uuid4(),
        type="saml",
        enabled=True,
        saml_sp_private_key_secret_id=secret_id,
        to_dict=dict,
    )


def test_saml_start_lands_with_the_secret_store_reason(console, down, unreadable):
    engine = MagicMock()
    with patch.object(
        external_idp, "_check_idp_module", return_value=engine
    ), patch.object(
        external_idp, "_get_provider_or_404", return_value=_saml_provider()
    ):
        result = external_idp.saml_start("p", db=MagicMock())
    assert result.status_code == 303
    assert result.headers["location"].endswith("?error=secret_store_unavailable")
    engine.build_saml_authn_request.assert_not_called()


def test_saml_config_without_a_key_needs_no_openbao(down):
    with patch.object(external_idp, "_resolve_secret") as resolve:
        config = external_idp._saml_config(_saml_provider(secret_id=None))
    assert "saml_sp_private_key" not in config
    resolve.assert_not_called()


# --- SCIM ---------------------------------------------------------------------


def _scim_request(token="t0ken"):
    return SimpleNamespace(headers={"authorization": f"Bearer {token}"})


def test_scim_answers_503_not_401_while_openbao_is_down(down, unreadable):
    # A 401 tells the IdP its token is wrong (some disable provisioning);
    # a 503 tells it to retry later.
    provider = SimpleNamespace(scim_bearer_token_secret_id=REF)
    with pytest.raises(HTTPException) as refused:
        scim._authenticate(provider, _scim_request())
    assert refused.value.status_code == 503
    assert refused.value.detail == SEALED


def test_scim_wrong_token_is_still_401(up):
    provider = SimpleNamespace(scim_bearer_token_secret_id=REF)
    with patch.object(external_idp, "_resolve_secret", return_value="right"):
        with pytest.raises(HTTPException) as refused:
            scim._authenticate(provider, _scim_request("wrong"))
    assert refused.value.status_code == 401


def test_scim_right_token_passes(up):
    provider = SimpleNamespace(scim_bearer_token_secret_id=REF)
    with patch.object(external_idp, "_resolve_secret", return_value="right"):
        scim._authenticate(provider, _scim_request("right"))


# --- volume owner password ----------------------------------------------------


class RefusingVault:
    """OpenBAO that refuses everything."""

    def store_secret(self, **_kwargs):
        raise RuntimeError("connection refused")

    def retrieve_secret(self, _path, vault_token=None):
        raise RuntimeError("connection refused")


def _mac(db):
    host = models.Host(id=uuid.uuid4(), fqdn="mac.example", active=True)
    db.add(host)
    db.commit()
    return host


def test_saving_a_password_while_openbao_is_down_names_the_outage(db, down):
    with pytest.raises(credentials.CredentialRefused) as refused:
        credentials.store(
            db, _mac(db), "admin", PASSWORD, "op@example.com", vault=RefusingVault()
        )
    assert refused.value.status == 503
    assert str(refused.value) == SEALED
    assert PASSWORD not in str(refused.value)


def test_saving_a_password_openbao_refuses_otherwise_keeps_the_old_text(db, up):
    with pytest.raises(credentials.CredentialRefused) as refused:
        credentials.store(
            db, _mac(db), "admin", PASSWORD, "op@example.com", vault=RefusingVault()
        )
    assert refused.value.status == 503
    assert "check that it is running" in str(refused.value)


def _audited(db, outcome, problem):
    with patch("backend.services.audit_service.AuditService.log") as log, patch(
        "backend.persistence.db.get_engine", return_value=db.get_bind()
    ), patch.object(openbao_health, "outage", return_value=problem):
        dispatch._audit("h1", "mac.example", "apply_updates", "admin", outcome)
    return log.call_args.kwargs["details"]


@pytest.mark.parametrize(
    "problem, recorded",
    [("sealed", "sealed"), ("unreachable", "unreachable"), (None, "error")],
)
def test_an_unsent_password_audit_says_why_openbao_failed(db, problem, recorded):
    details = _audited(db, "vault_unavailable", problem)
    assert details["secret_store"] == recorded
    assert details["outcome"] == "vault_unavailable"


def test_a_sent_password_audit_does_not_ask_openbao(db):
    details = _audited(db, "sent", "sealed")
    assert "secret_store" not in details
