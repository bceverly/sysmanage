# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""OpenBAO's unseal material is escrowed, and the server says when it is not
(ROADMAP 28.5, Bryan 2026-12-22).

The server reads only the fingerprint the root helper writes (the SHA-256 of
init.json), compares it with the one the operator last confirmed saving, and
warns while there is none or it differs.  Confirming records the current one
and is audited.
"""

import os
import time
from unittest.mock import patch

import pytest

from backend.persistence import models
from backend.services import openbao_escrow

FP_ONE = "a" * 64
FP_TWO = "b" * 64


class _User:  # pylint: disable=too-few-public-methods
    id = None
    userid = "admin@example.com"

    def __init__(self, *held):
        self.held = held

    def has_any_role(self, roles):
        return any(role.value in self.held for role in roles)


@pytest.fixture
def state(tmp_path):
    """The server's state directory, OpenBAO configured, a helper installed."""
    with patch.object(
        openbao_escrow.server_restart,
        "request_path",
        return_value=str(tmp_path / "restart-request"),
    ), patch.object(
        openbao_escrow.openbao_health, "configured", return_value=True
    ), patch.object(
        openbao_escrow.server_restart, "helper_installed", return_value=True
    ), patch.object(
        openbao_escrow.server_restart, "in_container", return_value=False
    ):
        yield tmp_path


def _write(state, value):
    (state / openbao_escrow.FINGERPRINT_NAME).write_text(value + "\n", "ascii")


class TestStatus:
    def test_not_configured(self, db_session):
        with patch.object(
            openbao_escrow.openbao_health, "configured", return_value=False
        ):
            assert openbao_escrow.status(db_session) == {
                "state": "not_applicable",
                "warn": False,
            }

    def test_unknown_without_a_fingerprint_and_asks_the_helper(self, db_session, state):
        found = openbao_escrow.status(db_session)
        assert found["state"] == "unknown" and found["warn"] is False
        assert (state / openbao_escrow.REQUEST_NAME).exists()

    def test_unconfirmed_then_ok_then_changed(self, db_session, state):
        _write(state, FP_ONE)
        found = openbao_escrow.status(db_session)
        assert found["state"] == "unconfirmed" and found["warn"] is True
        assert found["current"] == FP_ONE[: openbao_escrow.SHOWN_PREFIX]

        openbao_escrow.confirm(db_session, _User())
        found = openbao_escrow.status(db_session)
        assert found["state"] == "ok" and found["warn"] is False
        assert found["confirmed_by"] == "admin@example.com"
        assert found["confirmed_at"]

        _write(state, FP_TWO)  # init.json was rewritten
        found = openbao_escrow.status(db_session)
        assert found["state"] == "changed" and found["warn"] is True

        openbao_escrow.confirm(db_session, _User())
        assert openbao_escrow.status(db_session)["state"] == "ok"

    def test_the_whole_fingerprint_never_leaves(self, db_session, state):
        _write(state, FP_ONE)
        openbao_escrow.confirm(db_session, _User())
        assert FP_ONE not in str(openbao_escrow.status(db_session))

    def test_confirm_is_audited(self, db_session, state):
        _write(state, FP_ONE)
        openbao_escrow.confirm(db_session, _User())
        row = (
            db_session.query(models.AuditLog)
            .filter(models.AuditLog.description == openbao_escrow.CONFIRM_AUDIT)
            .one()
        )
        assert row.username == "admin@example.com"
        assert FP_ONE not in str(row.details)

    def test_nothing_to_confirm_without_a_fingerprint(self, db_session, state):
        with pytest.raises(openbao_escrow.FingerprintUnknown):
            openbao_escrow.confirm(db_session, _User())

    @pytest.mark.parametrize("bad", ["", "xyz", "A" * 63, FP_ONE + "\nmore"])
    def test_a_malformed_file_is_no_fingerprint(self, state, bad):
        _write(state, bad)
        if bad.startswith(FP_ONE):
            # The first word is a fingerprint; what follows is ignored.
            assert openbao_escrow.read_fingerprint()[0] == FP_ONE
        else:
            assert openbao_escrow.read_fingerprint() == (None, None)

    def test_a_linked_fingerprint_file_is_ignored(self, state, tmp_path):
        target = tmp_path / "elsewhere"
        target.write_text(FP_ONE, "ascii")
        os.symlink(target, state / openbao_escrow.FINGERPRINT_NAME)
        assert openbao_escrow.read_fingerprint() == (None, None)

    def test_a_fresh_fingerprint_asks_nothing_an_old_one_asks(self, state):
        _write(state, FP_ONE)
        openbao_escrow.current_fingerprint()
        assert not (state / openbao_escrow.REQUEST_NAME).exists()
        later = time.time() + openbao_escrow.REFRESH_SECONDS + 5
        assert openbao_escrow.current_fingerprint(later) == FP_ONE
        assert (state / openbao_escrow.REQUEST_NAME).exists()

    def test_no_helper_no_request(self, state):
        with patch.object(
            openbao_escrow.server_restart, "helper_installed", return_value=False
        ):
            assert openbao_escrow.request_refresh() is False
        assert not (state / openbao_escrow.REQUEST_NAME).exists()


class TestEndpoints:
    URL = "/api/v1/openbao/unseal-escrow"

    @pytest.fixture
    def as_user(self, client, engine):
        # pylint: disable=import-outside-toplevel
        from backend.auth.auth_bearer import require_authenticated_user

        def use(*held):
            client.app.dependency_overrides[require_authenticated_user] = lambda: _User(
                *held
            )

        with patch(
            "backend.api.openbao_escrow.db_module.get_engine", return_value=engine
        ):
            yield use

    def test_read_and_confirm(self, client, auth_headers, as_user, state):
        _write(state, FP_ONE)
        as_user("Start Vault")
        assert client.get(self.URL, headers=auth_headers).json()["state"] == (
            "unconfirmed"
        )
        response = client.post(self.URL + "/confirm", headers=auth_headers)
        assert response.status_code == 200
        assert response.json()["state"] == "ok"

    def test_manage_backups_reads_but_cannot_confirm(
        self, client, auth_headers, as_user, state
    ):
        _write(state, FP_ONE)
        as_user("Manage Backups")
        assert client.get(self.URL, headers=auth_headers).status_code == 200
        assert (
            client.post(self.URL + "/confirm", headers=auth_headers).status_code == 403
        )

    def test_no_role_no_answer(self, client, auth_headers, as_user, state):
        as_user()
        assert client.get(self.URL, headers=auth_headers).status_code == 403

    def test_confirm_without_a_fingerprint_is_a_conflict(
        self, client, auth_headers, as_user, state
    ):
        as_user("Stop Vault")
        assert (
            client.post(self.URL + "/confirm", headers=auth_headers).status_code == 409
        )
