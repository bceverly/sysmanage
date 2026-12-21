# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""More of tests/test_error_messages_fixed.py: the agent message handlers,
the engine pass-throughs (an engine's own refusal still reaches the
operator, anything else does not), and the services whose refusals the API
passes through."""

# pylint: disable=missing-function-docstring,redefined-outer-name,protected-access

import asyncio
import logging
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import polib
import pytest
from fastapi import HTTPException

from backend import i18n
from backend.api import (
    backups_drills,
    cloud_backup_kinds,
    content_lifecycle_promotion,
    email,
    fips_actions,
    grafana_integration,
    graylog_integration,
    lifecycle_actions,
    message_handlers,
    package_handlers,
    repository_mirroring_setup,
)
from backend.api.handlers import (
    commercial_antivirus_handlers,
    infrastructure_handlers,
    process_handlers,
    software_package_handlers,
)
from backend.i18n import language_scope
from backend.services import backup_breakglass, backup_key_release, dynamic_secrets
from backend.services.vault_service import VaultError

SOURCE_LOCALES = Path(i18n.__file__).parent / "locales"
# The exception text the answer must not carry and the log must.  Not
# secret-shaped: the server redacts passwords in every log record
# (backend/utils/log_redaction.py), so "password=..." never reaches the log.
SECRET = "db.internal:5432 refused the connection (marker 7f3a)"
HOST = str(uuid.uuid4())


@pytest.fixture(scope="module")
def compiled_catalogs(tmp_path_factory):
    root = tmp_path_factory.mktemp("locales")
    for po_path in SOURCE_LOCALES.glob("*/LC_MESSAGES/messages.po"):
        target = root / po_path.parent.relative_to(SOURCE_LOCALES)
        target.mkdir(parents=True)
        polib.pofile(str(po_path)).save_as_mofile(str(target / "messages.mo"))
    return root


@pytest.fixture(autouse=True)
def catalogs(compiled_catalogs, monkeypatch, caplog):
    monkeypatch.setattr(i18n, "_locale_dir", lambda: str(compiled_catalogs))
    monkeypatch.setattr(i18n, "TRANSLATIONS", {})
    caplog.set_level(logging.WARNING)


def _de(msgid):
    path = SOURCE_LOCALES / "de" / "LC_MESSAGES" / "messages.po"
    text = polib.pofile(str(path)).find(msgid).msgstr
    assert text and text != msgid
    return text


def _boom(*_args, **_kwargs):
    raise RuntimeError(SECRET)


def _broken_db():
    db = MagicMock()
    db.query.side_effect = RuntimeError(SECRET)
    db.execute.side_effect = RuntimeError(SECRET)
    return db


def _raises(call, status, msgid, caplog):
    with language_scope("de"), pytest.raises(HTTPException) as caught:
        call()
    assert caught.value.status_code == status
    assert caught.value.detail == _de(msgid)
    assert SECRET not in str(caught.value.detail)
    assert SECRET in caplog.text


# -- agent message handlers: the reply to the agent carries no exception text


HANDLERS = [
    (commercial_antivirus_handlers.handle_commercial_antivirus_status_update,
     {"products": [{"product_name": "x"}]}, "products_of",
     commercial_antivirus_handlers,
     "Failed to process commercial antivirus status update"),
    (process_handlers.handle_process_status_update, {"processes": []},
     None, None, "Failed to process process status update"),
    (infrastructure_handlers.handle_reboot_status_update,
     {"hostname": "h.example.com"}, None, None, "Failed to update reboot status"),
    (software_package_handlers.handle_antivirus_status_update,
     {"software_name": "clamav"}, None, None,
     "Failed to process antivirus status update"),
    (package_handlers.handle_packages_batch_start, {}, None, None,
     "Failed to start packages batch"),
    (message_handlers.handle_diagnostic_result, {}, None, None,
     "Failed to process diagnostic result"),
]  # fmt: skip


@pytest.mark.parametrize(
    "handler,message,break_name,break_in,msgid",
    HANDLERS,
    ids=[h[0].__module__.rsplit(".", 1)[-1] for h in HANDLERS],
)
def test_a_handler_failure_replies_with_the_fixed_message(
    handler, message, break_name, break_in, msgid, caplog
):
    caplog.set_level(logging.ERROR, logger="debug_logger")
    connection = SimpleNamespace(host_id=HOST, hostname="h.example.com")
    patches = [patch.object(break_in, break_name, _boom)] if break_name else []
    if handler is message_handlers.handle_diagnostic_result:
        patches = [patch("backend.api.diagnostics.process_diagnostic_result", _boom)]
    for patcher in patches:
        patcher.start()
    try:
        with language_scope("de"):
            reply = asyncio.run(handler(_broken_db(), connection, dict(message)))
    finally:
        for patcher in patches:
            patcher.stop()
    assert reply["message_type"] == "error"
    assert reply["message"] == _de(msgid)
    assert SECRET not in str(reply)
    assert SECRET in caplog.text


# -- integrations: a broken URL property is logged, not echoed


class _BrokenSettings:  # pylint: disable=too-few-public-methods
    enabled = True

    @property
    def grafana_url(self):
        raise RuntimeError(SECRET)

    graylog_url = grafana_url


def _settings_session(module):
    factory = MagicMock()
    query = factory.return_value.__enter__.return_value.query.return_value
    query.options.return_value.first.return_value = _BrokenSettings()
    return [patch.object(module, "sessionmaker", MagicMock(return_value=factory)),
            patch.object(module.db, "get_engine", MagicMock())]  # fmt: skip


def test_grafana_health_with_a_broken_url(caplog):
    patches = _settings_session(grafana_integration)
    for patcher in patches:
        patcher.start()
    try:
        _raises(grafana_integration.check_grafana_health, 500,
                "Error retrieving Grafana URL", caplog)  # fmt: skip
    finally:
        for patcher in patches:
            patcher.stop()


def test_graylog_health_with_a_broken_url(caplog):
    patches = _settings_session(graylog_integration)
    for patcher in patches:
        patcher.start()
    try:
        _raises(graylog_integration.check_graylog_health, 500,
                "Error retrieving Graylog URL", caplog)  # fmt: skip
    finally:
        for patcher in patches:
            patcher.stop()


def test_test_email_failure(caplog):
    caplog.set_level(logging.ERROR)
    with patch.object(email.email_service, "is_enabled", _boom), language_scope("de"):
        reply = email.test_email_config(
            email.EmailTestRequest(to_address="a@example.com"), "a@example.com"
        )
    assert reply.success is False
    assert reply.message == _de(
        "Error sending test email; see the server log for details"
    )
    assert SECRET in caplog.text


# -- engines: their own refusal passes, anything else is a fixed 500


class EngineRefusal(Exception):
    """Stands in for an engine's own refusal class."""


def _engine(error_name, method, error):
    engine = MagicMock()
    setattr(engine, error_name, EngineRefusal)
    getattr(engine, method).side_effect = error
    return engine


def _mirror_setup(engine):
    with patch.object(repository_mirroring_setup, "_check_mirror_module",
                      return_value=engine):  # fmt: skip
        return repository_mirroring_setup.install_mirror_tools(
            HOST, MagicMock(package_manager="apt"), MagicMock()
        )


def test_mirror_setup_passes_the_engine_refusal_only(caplog):
    refused = _engine("MirrorConfigError", "build_mirror_setup_install_plan",
                      EngineRefusal("Unknown package manager for mirror setup"))  # fmt: skip
    with pytest.raises(HTTPException) as caught:
        _mirror_setup(refused)
    assert caught.value.status_code == 400
    assert caught.value.detail == "Unknown package manager for mirror setup"
    broken = _engine("MirrorConfigError", "build_mirror_setup_install_plan",
                     RuntimeError(SECRET))  # fmt: skip
    _raises(lambda: _mirror_setup(broken), 500,
            "Could not build the mirror tools install plan", caplog)  # fmt: skip


def _fips(engine, db_session):
    host = MagicMock(id=uuid.uuid4())
    db_session.query.return_value.filter.return_value.first.return_value = host
    with patch.object(fips_actions, "_require_fips_license"), patch.object(
        fips_actions, "_compliance_engine", return_value=engine
    ), patch.object(fips_actions, "_require_role"):
        return fips_actions._change_fips(
            str(host.id), True, MagicMock(method=None), db_session, "a@b.c"
        )


def test_fips_passes_the_engine_refusal_only(caplog):
    refused = _engine("ComplianceError", "plan_fips_change",
                      EngineRefusal("FIPS mode is already enabled on this host."))  # fmt: skip
    with pytest.raises(HTTPException) as caught:
        _fips(refused, MagicMock())
    assert caught.value.status_code == 400
    assert caught.value.detail == "FIPS mode is already enabled on this host."
    broken = _engine("ComplianceError", "plan_fips_change", RuntimeError(SECRET))
    _raises(lambda: _fips(broken, MagicMock()), 500,
            "Could not plan the FIPS mode change", caplog)  # fmt: skip


def test_release_upgrade_passes_the_engine_refusal_only(caplog):
    def upgrade(error):
        engine = MagicMock()
        engine.LifecycleServiceError = EngineRefusal
        engine._lifecycle_service.create_upgrade_job.side_effect = error
        tenant_db = MagicMock()
        tenant_db.query.return_value.filter.return_value.first.return_value = MagicMock(
            id=uuid.uuid4()
        )
        with patch.object(lifecycle_actions, "_require_lifecycle_license"), \
                patch.object(lifecycle_actions, "_require_role"), \
                patch.object(lifecycle_actions, "_lifecycle_engine",
                             return_value=engine):  # fmt: skip
            return lifecycle_actions.upgrade_host_release(
                HOST, MagicMock(to_version=None, method="apt"), tenant_db,
                MagicMock(), "a@b.c",
            )  # fmt: skip

    with pytest.raises(HTTPException) as caught:
        upgrade(EngineRefusal("Host not found"))
    assert (caught.value.status_code, caught.value.detail) == (400, "Host not found")
    _raises(lambda: upgrade(RuntimeError(SECRET)), 500,
            "Could not create the release upgrade job", caplog)  # fmt: skip


def test_repoint_passes_the_engine_refusal_only(caplog):
    mirror = SimpleNamespace(name="noble-main", package_manager="apt", suite="",
                             components="main")  # fmt: skip
    clm = MagicMock()
    clm.resolve_content_view_url.return_value = "https://mirror.example/cv"

    def plan(error):
        repo = MagicMock()
        repo.MirrorConfigError = EngineRefusal
        repo.build_apt_apply_default_mirror_plan.side_effect = error
        return content_lifecycle_promotion._build_repoint_plan(
            repo, clm, "h.example.com", "cv-1", "prod", [mirror]
        )

    with language_scope("de"), pytest.raises(HTTPException) as caught:
        plan(EngineRefusal("apt apply requires mirror_url + suite"))
    assert caught.value.status_code == 400
    assert "apt apply requires mirror_url + suite" in caught.value.detail
    with language_scope("de"), pytest.raises(HTTPException) as caught:
        plan(RuntimeError(SECRET))
    assert caught.value.status_code == 500
    assert caught.value.detail == _de("Cannot repoint mirror '%(name)s'") % {
        "name": "noble-main"
    }
    assert SECRET in caplog.text


# -- backups


def test_drill_refusal_codes_and_anything_else(caplog):
    host = MagicMock(id=uuid.uuid4(), fqdn="h.example.com")

    def put(error):
        with patch.object(backups_drills, "_require"), patch.object(
            backups_drills, "_engine_or_402"
        ), patch.object(backups_drills, "_host_or_404", return_value=host), \
                patch.object(backups_drills.drills, "save_policy",
                             side_effect=error):  # fmt: skip
            backups_drills.put_drill(
                str(host.id), backups_drills.DrillBody(hypervisor_host_id="kvm"),
                MagicMock(), MagicMock(userid="a@b.c"),
            )  # fmt: skip

    _raises(lambda: put(ValueError(SECRET)), 409,
            "The restore drill schedule could not be saved", caplog)  # fmt: skip
    with language_scope("de"), pytest.raises(HTTPException) as caught:
        put(ValueError("too_many"))
    assert caught.value.detail == _de("A drill can have at most 20 checks")


def test_icloud_drive_key_failure_is_503(caplog):
    account = MagicMock(id="acct")
    with patch.object(cloud_backup_kinds.account_api, "_account_or_404",
                      return_value=account), \
            patch.object(cloud_backup_kinds, "_row_or_404"), \
            patch.object(cloud_backup_kinds.kinds, "queue_kind_run", _boom):  # fmt: skip
        _raises(lambda: cloud_backup_kinds.cloud_kind_connect(
            "acct", cloud_backup_kinds.kinds.DRIVE, MagicMock(), MagicMock()),
            503, "OpenBAO could not store the iCloud Drive configuration key",
            caplog)  # fmt: skip


def test_gpg_stderr_is_logged_not_raised(caplog):
    done = SimpleNamespace(returncode=2, stderr=SECRET.encode(), stdout=b"")
    with language_scope("de"), pytest.raises(backup_breakglass.BreakGlassError) as e:
        backup_breakglass._gpg("gpg", "/home", ["--list-keys"],
                               lambda *a, **k: done)  # fmt: skip
    assert str(e.value) == _de("gpg failed; see the server log for details")
    assert SECRET in caplog.text


def test_unreadable_backup_key_is_a_fixed_refusal(caplog):
    caplog.set_level(logging.ERROR)
    run = MagicMock(action="backup", policy_id=uuid.uuid4())
    with patch.object(backup_key_release, "_run_for", return_value=run), \
            patch.object(backup_key_release, "_check_run"), \
            patch.object(backup_key_release.jobs, "encrypted", return_value=True), \
            patch.object(backup_key_release.backup_keys_read, "secret_keys", _boom), \
            language_scope("de"), \
            pytest.raises(backup_key_release.KeyRefused) as refused:  # fmt: skip
        backup_key_release.release(MagicMock(), HOST, run.id)
    assert refused.value.status == 503
    assert str(refused.value) == _de(
        "The backup key could not be read; see the server log for details"
    )
    assert SECRET in caplog.text


def test_a_failed_lease_stores_a_code_not_openbao_text(caplog):
    caplog.set_level(logging.ERROR)
    vault = MagicMock()
    vault.return_value._make_request.side_effect = VaultError(SECRET)
    db = MagicMock()
    with patch.object(dynamic_secrets, "VaultService", vault), pytest.raises(
        dynamic_secrets.DynamicSecretError
    ):
        dynamic_secrets.issue_lease(
            db, kind=dynamic_secrets.LEASE_KINDS[0], backend_role="readonly",
            name="lease", ttl_seconds=None, issued_by_user_id=None,
        )  # fmt: skip
    stored = db.add.call_args[0][0]
    assert stored.secret_metadata == {"error": "vault_store_failed"}
    assert SECRET in caplog.text
