# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Regression tests for ROADMAP 28.5 fixes that shipped without a test of
their own (security regression suite, ROADMAP 28.7).  Each docstring names
the finding id it covers in tests/security_regression/findings/28-5.yaml."""

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from backend.api import external_idp, invitations, password_reset
from backend.persistence import db as persistence_db
from backend.persistence import models
from backend.security import at_rest

SECURITY = {"jwt_secret": "a-test-jwt-secret-for-the-backfill"}
SECRET_VALUE = "s3cr3t-bound-value-never-in-errors"
PROVIDER_ID = "6f1c1a52-0000-4000-8000-000000000001"


def test_database_errors_carry_no_bound_values():
    """r285-db-errors-carry-bound-values: a database error's text (and
    SQLAlchemy's own logging) used to include the statement's bound values,
    which carry password hashes and tokens."""
    assert persistence_db.HA_ENGINE_KWARGS.get("hide_parameters") is True
    kwargs = {
        k: v for k, v in persistence_db.HA_ENGINE_KWARGS.items() if k != "pool_recycle"
    }
    engine = sa.create_engine("sqlite://", **kwargs)
    try:
        with engine.begin() as conn:
            conn.execute(sa.text("CREATE TABLE t (k TEXT PRIMARY KEY)"))
            conn.execute(sa.text("INSERT INTO t VALUES (:k)"), {"k": SECRET_VALUE})
        with pytest.raises(IntegrityError) as caught, engine.begin() as conn:
            conn.execute(sa.text("INSERT INTO t VALUES (:k)"), {"k": SECRET_VALUE})
        assert SECRET_VALUE not in str(caught.value)
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "model, column",
    [
        (models.CveRefreshSettings, "nvd_api_key"),
        (models.FederationSite, "coordinator_outbound_bearer_token"),
        (models.FederationCoordinator, "sync_bearer_token"),
    ],
)
def test_credentials_the_server_sends_are_encrypted_at_rest(model, column):
    """r285-sent-credentials-in-clear-at-rest: the NVD API key and the
    federation bearer tokens were stored in clear; the column now encrypts
    on the way in."""
    column_type = model.__table__.c[column].type
    assert isinstance(
        column_type, at_rest._Encrypted
    )  # pylint: disable=protected-access
    with patch.object(
        at_rest.config, "get_config", return_value={"security": SECURITY}
    ):
        stored = column_type.process_bind_param(SECRET_VALUE, None)
        assert stored.startswith(at_rest.PREFIX) and SECRET_VALUE not in stored
        assert column_type.process_result_value(stored, None) == SECRET_VALUE


def _provider():
    return SimpleNamespace(
        id=PROVIDER_ID,
        tenant_id="7a2b0000-0000-4000-8000-000000000002",
        jit_provisioning=True,
        jit_default_role="viewer",
    )


@pytest.mark.parametrize(
    "account",
    [
        {"active": False, "is_admin": False, "external_idp_provider_id": None},
        {"active": True, "is_admin": True, "external_idp_provider_id": None},
        {
            "active": True,
            "is_admin": False,
            "external_idp_provider_id": "9c3d0000-0000-4000-8000-000000000003",
        },
    ],
)
def test_sso_jit_never_links_a_disabled_admin_or_foreign_account(account):
    """r285-sso-jit-links-privileged-accounts: just-in-time SSO sign-in
    re-enabled a disabled account and linked an administrator's or another
    provider's account with the same address; it now refuses all three and
    changes nothing."""
    user = SimpleNamespace(userid="ops@example.com", **account)
    before = dict(vars(user))
    session = MagicMock()
    session.query.return_value.filter.return_value.first.return_value = user
    with patch("backend.persistence.partitions.partition_session") as partition:
        result = external_idp._jit_provision_user(  # pylint: disable=protected-access
            session, _provider(), "ops@example.com", "subject-1"
        )
    assert result is None
    assert vars(user) == before
    partition.assert_not_called()
    session.commit.assert_not_called()


def test_sso_jit_still_links_a_plain_account_of_the_same_provider():
    """r285-sso-jit-links-privileged-accounts: the control case."""
    user = SimpleNamespace(
        active=True, is_admin=False, external_idp_provider_id=PROVIDER_ID
    )
    assert external_idp._jit_may_link(
        user, _provider()
    )  # pylint: disable=protected-access


@contextmanager
def _capture_links(module, sender):
    """The link text each email of ``module`` would carry, captured at
    ``sender`` (an object, attribute name) before anything is sent."""
    sent = []

    def capture(*args, **_kwargs):
        sent.append(" ".join(str(a) for a in args))
        return ("subject", "body", "html")

    with patch.object(
        module.email_service, "is_enabled", return_value=True
    ), patch.object(
        module, "build_public_base_url", return_value="https://sm.example"
    ), patch.object(
        *sender, side_effect=capture
    ), patch.object(
        module.email_service, "send_email", return_value=True
    ):
        yield sent


def test_link_tokens_travel_in_the_url_fragment():
    """r285-link-tokens-weak-and-logged: reset and invitation tokens went in
    the link's path or query string, where proxies and web servers log them;
    they now travel only in the fragment, which no request carries."""
    links = []
    with _capture_links(
        password_reset, (password_reset, "_send_account_email")
    ) as sent:
        password_reset.send_password_reset_email(
            "ops@example.com", "TOKEN123", MagicMock(), "en"
        )
        password_reset.send_initial_setup_email(
            "ops@example.com", "TOKEN123", MagicMock(), "en"
        )
        links += sent
    with patch.object(invitations, "resolve_tenant_for_email", return_value=None):
        with _capture_links(
            invitations, (invitations.account_emails, "compose")
        ) as sent:
            invitations.send_invitation_email(
                "ops@example.com", "TOKEN123", MagicMock(), "en"
            )
            links += sent
    assert len(links) == 3
    assert sum("/reset-password#token=TOKEN123" in link for link in links) == 2
    assert sum("/accept-invitation#token=TOKEN123" in link for link in links) == 1
    assert not any("?token=" in link or "/TOKEN123" in link for link in links)
