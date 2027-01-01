# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""An OpenBAO outage is seen everywhere (ROADMAP 28.5, Bryan 2026-12-21),
beyond the banner and the alert (tests/test_openbao_health.py):

* a feature that cannot act says the secret store is down, and which way
  (``openbao_health.outage`` / ``outage_detail`` / ``explain``), in the
  request's language;
* an OpenBAO error no route caught is a 503 naming the outage, not a bare
  500, and never carries OpenBAO's own text;
* ``/api/health/secrets`` lets a monitor without a login see it;
* the leader's watch writes it to the server log: down, changed, still
  down, back.
"""

# pylint: disable=redefined-outer-name,unused-argument,protected-access

import asyncio
import logging
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import polib
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from backend import i18n
from backend.i18n import _, language_scope
from backend.services import openbao_health as oh
from backend.services import openbao_watch as watch
from backend.services.vault_service import VaultError

VAULT_ON = {"enabled": True, "url": "http://bao.example:8200"}
UNREACHABLE = {"reachable": False, "sealed": None}
SEALED = {"reachable": True, "sealed": True}
HEALTHY = {"reachable": True, "sealed": False}

SEALED_EN = (
    "The secret store (OpenBAO) is sealed, so this cannot be done now. "
    "Ask an administrator to unseal OpenBAO, then try again."
)
UNREACHABLE_EN = (
    "The secret store (OpenBAO) cannot be reached, so this cannot be done "
    "now. Ask an administrator to start OpenBAO, then try again."
)


SOURCE_LOCALES = Path(i18n.__file__).parent / "locales"


@pytest.fixture(scope="module")
def compiled_catalogs(tmp_path_factory):
    """The catalogs compiled from the .po files: the .mo files are not in
    the repository (*.mo is ignored), so CI has none unless a test builds
    them -- these tests passed on a developer machine and failed in CI."""
    root = tmp_path_factory.mktemp("locales")
    for po_path in SOURCE_LOCALES.glob("*/LC_MESSAGES/messages.po"):
        target = root / po_path.parent.relative_to(SOURCE_LOCALES)
        target.mkdir(parents=True)
        polib.pofile(str(po_path)).save_as_mofile(str(target / "messages.mo"))
    return root


@pytest.fixture(autouse=True)
def _fresh(compiled_catalogs, monkeypatch):
    oh.reset_cache()
    watch.reset()
    monkeypatch.setattr(i18n, "_locale_dir", lambda: str(compiled_catalogs))
    # Real catalogs: another test file can leave a mocked translation in
    # the shared cache (it patches gettext.translation while it is filled).
    with patch.dict(i18n.TRANSLATIONS, clear=True):
        yield
    oh.reset_cache()
    watch.reset()


@contextmanager
def _bao(probe=None, cfg=None):
    """OpenBAO configured (unless ``cfg`` says otherwise), probing as
    ``probe`` says."""
    with patch.object(
        oh.config, "get_vault_config", return_value=VAULT_ON if cfg is None else cfg
    ), patch.object(oh, "_probe", return_value=dict(probe or HEALTHY)) as probed:
        yield probed


# --- what a feature says ----------------------------------------------------


class TestOutage:
    def test_not_configured_is_no_outage_and_never_probes(self):
        with _bao(UNREACHABLE, cfg={"enabled": False}) as probed:
            assert oh.outage() is None
            assert oh.outage_detail() is None
            assert oh.explain("fallback") == "fallback"
        probed.assert_not_called()

    def test_healthy_keeps_the_features_own_message(self):
        with _bao(HEALTHY):
            assert oh.outage() is None
            assert oh.explain("fallback") == "fallback"

    def test_unreachable(self):
        with _bao(UNREACHABLE):
            assert oh.outage() == "unreachable"
            assert oh.outage_detail() == UNREACHABLE_EN
            assert oh.explain("fallback") == UNREACHABLE_EN

    def test_sealed(self):
        with _bao(SEALED):
            assert oh.outage() == "sealed"
            assert oh.explain("fallback") == SEALED_EN

    def test_translated_in_the_request_language(self):
        with _bao(SEALED), language_scope("de"):
            detail = oh.outage_detail()
        assert detail == _(SEALED_EN, "de")
        assert detail != SEALED_EN and "OpenBAO" in detail

    def test_every_locale_has_both_sentences(self):
        for lang in ("ar", "de", "es", "fr", "hi", "it", "ja", "ko", "nl", "pt"):
            for english in (SEALED_EN, UNREACHABLE_EN):
                assert _(english, lang) != english, (lang, english)
        for lang in ("ru", "zh_CN", "zh_TW"):
            assert _(SEALED_EN, lang) != SEALED_EN

    def test_after_a_failure_the_answer_is_fresh(self):
        """A cached "healthy" from 20 s ago must not hide the outage the
        feature just ran into: ``fresh`` re-probes after FRESH_SECONDS."""
        with patch.object(oh.config, "get_vault_config", return_value=VAULT_ON):
            with patch.object(oh, "_probe", return_value=dict(HEALTHY)):
                oh.status(now=100.0)
            with patch.object(oh, "_probe", return_value=dict(SEALED)) as probed:
                assert oh.status(now=120.0)["sealed"] is False  # cached
                assert oh.status(now=120.0, fresh=True)["sealed"] is True
                # A burst of failures probes once per FRESH_SECONDS.
                oh.status(now=121.0, fresh=True)
                assert probed.call_count == 1

    def test_a_status_error_is_no_outage(self):
        with patch.object(oh, "status", side_effect=RuntimeError("boom")):
            assert oh.outage() is None


# --- features ---------------------------------------------------------------


class TestFeatures:
    def test_held_ubuntu_pro_key_down_is_503_not_gone(self):
        from backend.services import ubuntu_pro_key_hold  # noqa: PLC0415

        vault = MagicMock()
        vault.retrieve_secret.side_effect = VaultError("connection refused")
        with _bao(SEALED), pytest.raises(HTTPException) as caught:
            ubuntu_pro_key_hold.read("ref-1", vault=vault)
        assert caught.value.status_code == 503
        assert caught.value.detail == SEALED_EN

    def test_held_ubuntu_pro_key_really_gone_is_still_409(self):
        from backend.services import ubuntu_pro_key_hold  # noqa: PLC0415

        vault = MagicMock()
        vault.retrieve_secret.return_value = {}
        with _bao(HEALTHY), pytest.raises(HTTPException) as caught:
            ubuntu_pro_key_hold.read("ref-1", vault=vault)
        assert caught.value.status_code == 409

    def test_ubuntu_pro_key_not_kept_names_the_outage(self):
        from backend.services import ubuntu_pro_key_hold  # noqa: PLC0415

        vault = MagicMock()
        vault.store_secret.side_effect = VaultError("refused")
        with _bao(UNREACHABLE), pytest.raises(HTTPException) as caught:
            ubuntu_pro_key_hold.store("key", vault=vault)
        assert caught.value.status_code == 503
        assert caught.value.detail == UNREACHABLE_EN

    def test_cloud_backup_password_down(self):
        from backend.services import cloud_backup_secrets  # noqa: PLC0415

        vault = MagicMock()
        vault.retrieve_secret.return_value = {}
        with _bao(SEALED), pytest.raises(cloud_backup_secrets.SecretRefused) as no:
            cloud_backup_secrets.read_password("ref-1", vault=vault)
        assert no.value.status == 503
        assert str(no.value) == SEALED_EN

    def test_dynamic_lease_renewal_names_the_outage_and_hides_openbao_text(
        self, caplog
    ):
        from backend.services import dynamic_secrets  # noqa: PLC0415

        db = MagicMock()
        db.query.return_value.filter.return_value.first.return_value = None
        vault = MagicMock()
        vault.return_value._make_request.side_effect = VaultError(
            "http://bao.example:8200/v1/secret/data/x permission denied"
        )
        caplog.set_level(logging.WARNING)
        with _bao(UNREACHABLE), patch.object(
            dynamic_secrets, "VaultService", vault
        ), pytest.raises(dynamic_secrets.DynamicSecretError) as caught:
            dynamic_secrets.renew_lease(
                db,
                kind=dynamic_secrets.LEASE_KINDS[0],
                backend_role="readonly",
                vault_lease_id="lease-path",
            )
        assert caught.value.status == 503
        assert str(caught.value) == UNREACHABLE_EN
        assert "permission denied" not in str(caught.value)
        assert "permission denied" not in caplog.text

    def test_stored_secret_store_failure_names_the_outage(self):
        from backend.api.secrets import crud  # noqa: PLC0415

        service = MagicMock()
        service.return_value.store_secret.side_effect = VaultError("x")
        body = MagicMock(
            name="n", content="c", secret_type="ssh_key", secret_subtype="private"
        )
        with _bao(SEALED), patch.object(crud, "VaultService", service), patch.object(
            crud, "_check_secrets_module"
        ), pytest.raises(HTTPException) as caught:
            crud.create_secret(body, db=MagicMock(), current_user="u")
        assert caught.value.status_code == 503
        assert caught.value.detail == SEALED_EN


# --- an OpenBAO error no route caught ----------------------------------------


def _app_raising(error):
    from backend.startup.exception_handlers import (  # noqa: PLC0415
        register_exception_handlers,
    )

    app = FastAPI()
    register_exception_handlers(app, ["http://ui.example"])

    @app.get("/boom")
    def boom():
        raise error

    return TestClient(app, raise_server_exceptions=False)


class TestVaultErrorHandler:
    def test_outage_is_503_naming_it(self):
        client = _app_raising(VaultError("http://bao.example:8200/v1/secret leak"))
        with _bao(SEALED):
            response = client.get("/boom", headers={"Origin": "http://ui.example"})
        assert response.status_code == 503
        body = response.json()
        assert body == {"detail": SEALED_EN, "reason": "secret_store_unavailable"}
        assert response.headers["access-control-allow-origin"] == "http://ui.example"

    def test_other_error_is_502_without_openbao_text(self):
        client = _app_raising(VaultError("permission denied on secret/data/x"))
        with _bao(HEALTHY):
            response = client.get("/boom")
        assert response.status_code == 502
        body = response.json()
        assert body["reason"] == "secret_store_error"
        assert "permission denied" not in response.text
        assert body["detail"] == (
            "The secret store (OpenBAO) could not complete this request."
        )

    def test_transient_error_is_503(self):
        client = _app_raising(VaultError("timeout", transient=True))
        with _bao(HEALTHY):
            response = client.get("/boom")
        assert response.status_code == 503
        assert response.json()["reason"] == "secret_store_unavailable"


# --- /api/health/secrets ------------------------------------------------------


def _probe_client():
    from backend.api.openbao_readiness import (  # noqa: PLC0415
        register_secret_store_health,
    )

    app = FastAPI()
    register_secret_store_health(app)
    return TestClient(app)


class TestReadiness:
    def test_not_configured_is_healthy(self):
        with _bao(UNREACHABLE, cfg={"enabled": False}) as probed:
            response = _probe_client().get("/api/health/secrets")
        assert response.status_code == 200
        assert response.json() == {
            "status": "healthy",
            "secret_store": "not_configured",
        }
        probed.assert_not_called()

    def test_up(self):
        with _bao(HEALTHY):
            response = _probe_client().get("/api/health/secrets")
        assert response.status_code == 200
        assert response.json()["secret_store"] == "up"

    @pytest.mark.parametrize("probe", [UNREACHABLE, SEALED])
    def test_down_is_503_and_says_only_down(self, probe):
        with _bao(probe):
            client = _probe_client()
            response = client.get("/api/health/secrets")
            head = client.head("/api/health/secrets")
        assert response.status_code == 503 and head.status_code == 503
        assert response.json() == {"status": "unhealthy", "secret_store": "down"}
        assert "sealed" not in response.text

    def test_mounted_by_the_app(self):
        from backend.main import app  # noqa: PLC0415

        paths = {getattr(route, "path", None) for route in app.routes}
        assert "/api/health/secrets" in paths


# --- the server log -------------------------------------------------------------


class TestWatch:
    def _observe(self, probe, now):
        with _bao(probe):
            oh.reset_cache()
            return watch.observe(now=now)

    def test_healthy_logs_nothing(self, caplog):
        caplog.set_level(logging.INFO, logger=watch.__name__)
        assert self._observe(HEALTHY, 0.0) is None
        assert caplog.records == []

    def test_down_then_reminder_then_back(self, caplog):
        caplog.set_level(logging.INFO, logger=watch.__name__)
        with patch.object(oh, "affected_features", return_value=["stored_secrets"]):
            assert self._observe(UNREACHABLE, 0.0) == "unreachable"
            assert self._observe(UNREACHABLE, 60.0) == "unreachable"  # quiet
            assert self._observe(UNREACHABLE, 15 * 60.0) == "unreachable"
            assert self._observe(HEALTHY, 20 * 60.0) is None
        levels = [(r.levelname, r.getMessage()) for r in caplog.records]
        assert len(levels) == 3, levels
        assert levels[0][0] == "WARNING"
        assert "http://bao.example:8200 is unreachable" in levels[0][1]
        assert "stored_secrets" in levels[0][1]
        assert levels[1][0] == "WARNING" and "for 15 minutes" in levels[1][1]
        assert levels[2][0] == "INFO"
        assert "serves secrets again (it was unreachable for 20 minutes)" in (
            levels[2][1]
        )

    def test_change_from_unreachable_to_sealed(self, caplog):
        caplog.set_level(logging.WARNING, logger=watch.__name__)
        self._observe(UNREACHABLE, 0.0)
        self._observe(SEALED, 60.0)
        messages = [r.getMessage() for r in caplog.records]
        assert len(messages) == 2
        assert "changed from unreachable to sealed" in messages[1]

    def test_no_token_in_the_log(self, caplog):
        caplog.set_level(logging.INFO, logger=watch.__name__)
        with patch.object(
            oh.config,
            "get_vault_config",
            return_value=dict(VAULT_ON, token="s.supersecret"),
        ), patch.object(oh, "_probe", return_value=dict(SEALED)):
            watch.observe(now=0.0)
        assert "supersecret" not in caplog.text

    def test_not_configured_does_not_start(self):
        with _bao(cfg={"enabled": False}):
            assert watch.start() is None

    def test_starts_on_the_leader(self):
        task = MagicMock()
        task.done.return_value = False

        def _take(coro):
            coro.close()
            return task

        with _bao(), patch(
            "backend.startup.leadership.singleton_task", side_effect=_take
        ):
            watch._TASK = None
            try:
                assert watch.start() is task
                assert watch.start() is task  # not twice
            finally:
                watch._TASK = None

    def test_start_failure_is_not_fatal(self):
        def _fail(coro):
            raise RuntimeError("no loop")

        with _bao(), patch(
            "backend.startup.leadership.singleton_task", side_effect=_fail
        ):
            watch._TASK = None
            assert watch.start() is None

    def test_service_runs_the_tick(self):
        async def _run():
            with patch.object(watch, "run_periodic", new=AsyncMock()) as periodic:
                await watch.openbao_watch_service()
            return periodic.call_args

        call = asyncio.run(_run())
        assert call.args[1] is watch.run_one_tick
        assert call.args[2] == watch.TICK_INTERVAL_SECONDS

    def test_lifecycle_starts_it(self):
        from backend.startup import lifecycle  # noqa: PLC0415

        with patch.object(watch, "start", return_value=None) as start:
            lifecycle._start_openbao_watch()
        start.assert_called_once()

    def test_lifecycle_survives_a_failure(self):
        from backend.startup import lifecycle  # noqa: PLC0415

        with patch.object(watch, "start", side_effect=RuntimeError("x")):
            lifecycle._start_openbao_watch()  # no raise


def test_watch_log_drops_userinfo_from_the_address():
    with patch.object(
        oh.config,
        "get_vault_config",
        return_value={"enabled": True, "url": "https://ops:hunter2@bao.example:8200"},
    ):
        assert watch._address() == "https://bao.example:8200"


class TestEscrowWatch:
    """The unseal material stops being escrowed: the log says so without
    anyone opening the OpenBAO card."""

    def _look(self, state, now):
        with patch.object(watch, "_escrow_state", return_value=state):
            return watch.observe_escrow(now=now)

    def test_ok_at_start_logs_nothing(self, caplog):
        caplog.set_level(logging.INFO, logger=watch.__name__)
        assert self._look("ok", 0.0) == "ok"
        assert self._look("unknown", 60.0) == "unknown"
        assert self._look("not_applicable", 120.0) == "not_applicable"
        assert caplog.records == []

    def test_changed_then_daily_then_confirmed(self, caplog):
        caplog.set_level(logging.INFO, logger=watch.__name__)
        self._look("ok", 0.0)
        self._look("changed", 60.0)
        self._look("changed", 3600.0)  # quiet
        self._look("changed", 60.0 + 24 * 3600)  # daily reminder
        self._look("ok", 90000.0)
        records = [(r.levelname, r.getMessage()) for r in caplog.records]
        assert [level for level, _m in records] == ["WARNING", "WARNING", "INFO"]
        assert "is changed" in records[0][1] and "init.json" in records[0][1]
        assert "confirmed saved" in records[2][1]

    def test_unconfirmed_warns_at_start(self, caplog):
        caplog.set_level(logging.WARNING, logger=watch.__name__)
        self._look("unconfirmed", 0.0)
        assert "not confirmed saved" in caplog.text

    def test_unreadable_state_is_quiet(self, caplog):
        caplog.set_level(logging.INFO, logger=watch.__name__)
        with patch.object(watch, "_escrow_state", side_effect=RuntimeError("db")):
            assert watch.observe_escrow(now=0.0) is None
        assert caplog.records == []

    def test_reads_the_bootstrap_database(self):
        from backend.services import openbao_escrow  # noqa: PLC0415

        session = MagicMock()
        with patch("sqlalchemy.orm.sessionmaker", return_value=lambda: session), patch(
            "backend.persistence.db.get_engine"
        ), patch.object(
            openbao_escrow, "status", return_value={"state": "changed"}
        ) as status:
            assert watch._escrow_state() == "changed"
        status.assert_called_once_with(session)
        session.close.assert_called_once()

    def test_one_tick_does_both(self):
        with patch.object(watch, "observe", return_value="sealed"), patch.object(
            watch, "observe_escrow", return_value="ok"
        ):
            assert watch.run_one_tick() == {"problem": "sealed", "escrow": "ok"}


def test_recovery_does_not_forget_the_escrow_warning(caplog):
    """Lab 2026-12-26: OpenBAO coming back re-logged an escrow warning
    already given; recovery forgets only the outage."""
    caplog.set_level(logging.WARNING, logger=watch.__name__)
    with patch.object(watch, "_escrow_state", return_value="changed"):
        watch.observe_escrow(now=0.0)
    with _bao(UNREACHABLE):
        watch.observe(now=60.0)
    with _bao(HEALTHY):
        oh.reset_cache()
        watch.observe(now=120.0)
    with patch.object(watch, "_escrow_state", return_value="changed"):
        watch.observe_escrow(now=180.0)
    escrow = [r for r in caplog.records if "unseal material" in r.getMessage()]
    assert len(escrow) == 1
