# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Server errors answer with a fixed, translated message; the exception's
text (a database error, a path, a host name) goes to the server log only.

One endpoint per module that used to answer ``_("Failed to X: %s") % str(e)``.
Each case makes the endpoint's work raise an exception carrying a marker,
then checks the answer is the catalog's German text for the fixed message,
the marker is not in it, and the marker IS in the log.
"""

# pylint: disable=missing-function-docstring,redefined-outer-name,protected-access

import asyncio
import logging
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import polib
import pytest
from fastapi import HTTPException

from backend import i18n
from backend.api import (
    airgap_keys,
    antivirus_defaults,
    antivirus_status,
    audit_log,
    certificates,
    cloud_backup,
    commercial_antivirus_status,
    cve_refresh_settings,
    default_repositories,
    enabled_package_managers,
    federation_identity,
    firewall_roles,
    firewall_status,
    host_ubuntu_pro,
    image_mode_actions,
    license_management,
    packages,
    packages_helpers,
    packages_operations,
    third_party_repos,
    ubuntu_pro_settings,
    user_preferences,
)
from backend.api.opentelemetry import deployment as otel_deployment
from backend.api.opentelemetry import eligibility as otel_eligibility
from backend.api.opentelemetry import grafana_connection as otel_grafana
from backend.api.opentelemetry import service_control as otel_service
from backend.api.opentelemetry import status as otel_status
from backend.api.updates import execution_routes, query_routes
from backend.i18n import language_scope

SOURCE_LOCALES = Path(i18n.__file__).parent / "locales"
# The exception text the answer must not carry and the log must.  Not
# secret-shaped: the server redacts passwords in every log record
# (backend/utils/log_redaction.py), so "password=..." never reaches the log.
SECRET = "db.internal:5432 refused the connection (marker 7f3a)"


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
    """A session whose every query fails with the marker."""
    db = MagicMock()
    db.query.side_effect = RuntimeError(SECRET)
    db.begin_nested.side_effect = RuntimeError(SECRET)
    return db


def _admin():
    user = MagicMock(userid="admin@example.com")
    user.has_role.return_value = True
    return user


def _failing_sessionmaker():
    """``sessionmaker(...)()`` whose session fails on first use."""
    factory = MagicMock()
    session = factory.return_value.__enter__.return_value
    session.query.side_effect = RuntimeError(SECRET)
    session.execute.side_effect = RuntimeError(SECRET)
    return MagicMock(return_value=factory)


def _call(fn):
    result = fn()
    if asyncio.iscoroutine(result):
        result = asyncio.run(result)
    return result


def _expect(call, status, msgid, caplog):
    with language_scope("de"), pytest.raises(HTTPException) as caught:
        _call(call)
    assert caught.value.status_code == status
    assert caught.value.detail == _de(msgid)
    assert SECRET not in str(caught.value.detail)
    assert SECRET in caplog.text


HOST = str(uuid.uuid4())

# (id, patches as (target, attribute, value), call, status, fixed msgid)
CASES = [
    ("antivirus_defaults", [],
     lambda: antivirus_defaults.get_antivirus_defaults(_broken_db()),
     500, "Failed to retrieve antivirus defaults"),
    ("antivirus_status", [],
     lambda: antivirus_status.get_antivirus_status(HOST, _broken_db()),
     500, "Failed to retrieve antivirus status"),
    ("audit_log", [(audit_log, "_authorize_view_audit_log", MagicMock()),
                   (audit_log, "_default_date_range", _boom)],
     lambda: audit_log.list_audit_logs(MagicMock(), 100, 0, _broken_db(),
                                       current_user="admin@example.com"),
     500, "Failed to retrieve audit logs"),
    ("certificates", [(certificates.certificate_manager,
                       "get_server_certificate_fingerprint", _boom)],
     certificates.get_server_fingerprint, 500, "Failed to get server fingerprint"),
    ("commercial_antivirus_status", [],
     lambda: commercial_antivirus_status.get_commercial_antivirus_status(
         HOST, _broken_db()),
     500, "Failed to retrieve commercial antivirus status"),
    ("cve_refresh_settings", [(cve_refresh_settings, "_check_vuln_engine_module",
                               MagicMock()),
                              (cve_refresh_settings.cve_refresh_service,
                               "get_settings", _boom)],
     lambda: cve_refresh_settings.get_cve_refresh_settings(MagicMock()),
     500, "Failed to retrieve CVE refresh settings"),
    ("default_repositories", [],
     lambda: default_repositories.get_default_repositories(
         _broken_db(), current_user=_admin()),
     500, "Failed to retrieve default repositories"),
    ("enabled_package_managers", [],
     lambda: enabled_package_managers.get_enabled_package_managers(
         _broken_db(), current_user=_admin()),
     500, "Failed to retrieve enabled package managers"),
    ("firewall_roles", [],
     lambda: firewall_roles.get_firewall_roles(_broken_db(), current_user=_admin()),
     500, "Failed to retrieve firewall roles"),
    ("firewall_status", [],
     lambda: firewall_status.get_firewall_status(HOST, _broken_db()),
     500, "Failed to retrieve firewall status"),
    ("host_ubuntu_pro", [(host_ubuntu_pro, "sessionmaker", MagicMock()),
                         (host_ubuntu_pro, "get_request_engine", MagicMock()),
                         (host_ubuntu_pro, "get_host_by_id", _boom)],
     lambda: host_ubuntu_pro.attach_ubuntu_pro(HOST, MagicMock(token="t"),
                                               current_user=_admin()),
     500, "Failed to request Ubuntu Pro attach"),
    ("license_management", [(license_management, "_require_admin", MagicMock()),
                            (license_management.license_service, "install_license",
                             AsyncMock(side_effect=RuntimeError(SECRET)))],
     lambda: license_management.install_license(MagicMock(license_key="k"),
                                                MagicMock(), "admin@example.com"),
     500, "License installation failed"),
    ("opentelemetry.deployment", [],
     lambda: otel_deployment.deploy_opentelemetry(HOST, _broken_db(), "a@b.c"),
     500, "Failed to deploy OpenTelemetry"),
    ("opentelemetry.eligibility", [],
     lambda: otel_eligibility.check_opentelemetry_eligibility(
         HOST, "a@b.c", _broken_db()),
     500, "Failed to check OpenTelemetry eligibility"),
    ("opentelemetry.grafana_connection", [],
     lambda: otel_grafana.connect_opentelemetry_to_grafana(
         HOST, _broken_db(), "a@b.c"),
     500, "Failed to connect OpenTelemetry to Grafana"),
    ("opentelemetry.service_control", [],
     lambda: otel_service.start_opentelemetry(HOST, _broken_db(), "a@b.c"),
     500, "Failed to start OpenTelemetry"),
    ("opentelemetry.status", [(otel_status, "request_sessionmaker", _boom)],
     lambda: otel_status.get_opentelemetry_status(HOST, MagicMock()),
     500, "Failed to get OpenTelemetry status"),
    ("packages", [],
     lambda: packages.get_package_managers(None, None, _broken_db()),
     500, "Failed to retrieve package managers"),
    ("packages_helpers", [(packages_helpers, "sessionmaker", _failing_sessionmaker()),
                          (packages_helpers.db_module, "get_engine", MagicMock())],
     packages_helpers.get_packages_summary_sync,
     500, "Failed to retrieve package summary"),
    ("packages_operations", [(packages_operations, "sessionmaker", _boom)],
     lambda: packages_operations.install_packages_operation(
         HOST, MagicMock(), MagicMock(), "a@b.c"),
     500, "Failed to queue package installation"),
    ("third_party_repos", [(third_party_repos, "_list_third_party_repositories_sync",
                            _boom)],
     lambda: third_party_repos.list_third_party_repositories(HOST, "a@b.c"),
     500, "Failed to list third-party repositories"),
    ("ubuntu_pro_settings", [],
     lambda: ubuntu_pro_settings.get_ubuntu_pro_settings(_broken_db()),
     500, "Failed to retrieve Ubuntu Pro settings"),
    ("updates.execution_routes", [(execution_routes, "request_sessionmaker", _boom)],
     lambda: execution_routes.get_execution_log(uuid.uuid4(), 50, 0),
     500, "Failed to get execution log"),
    ("updates.query_routes", [(query_routes, "request_sessionmaker", _boom)],
     query_routes.get_update_summary, 500, "Failed to get update summary"),
    ("user_preferences", [],
     lambda: user_preferences.get_column_preferences("hosts", _broken_db(),
                                                     current_user="a@b.c"),
     500, "Failed to retrieve column preferences"),
    ("airgap_keys.bad_key", [(airgap_keys.airgap_signing_service,
                              "import_trusted_collector",
                              MagicMock(side_effect=ValueError(SECRET)))],
     lambda: airgap_keys.import_trusted_collector(
         airgap_keys.ImportTrustedCollector(name="c", public_key_pem="x")),
     400, "Invalid public key"),
    ("airgap_keys.keyring", [(airgap_keys.airgap_signing_service,
                              "import_trusted_collector",
                              MagicMock(side_effect=OSError(SECRET)))],
     lambda: airgap_keys.import_trusted_collector(
         airgap_keys.ImportTrustedCollector(name="c", public_key_pem="x")),
     500, "Could not write key to keyring"),
    ("federation_identity", [(federation_identity.federation_identity_service,
                              "import_federation_peer",
                              MagicMock(side_effect=ValueError(SECRET)))],
     lambda: federation_identity.import_trusted_peer(
         federation_identity.ImportTrustedPeer(name="p", public_key_pem="x")),
     400, "Invalid public key"),
    ("cloud_backup", [],
     lambda: cloud_backup._store(_boom, "account-1", "secret",
                                 i18n._("OpenBAO could not store the password")),
     503, "OpenBAO could not store the password"),
    ("image_mode_actions", [],
     lambda: image_mode_actions._build_plan(
         MagicMock(build_image_apply_plan=_boom, ImageModeError=None),
         "apply", "bootc", None),
     500, "Could not build the image-mode plan"),
]  # fmt: skip


@pytest.mark.parametrize(
    "patches,call,status,msgid",
    [case[1:] for case in CASES],
    ids=[case[0] for case in CASES],
)
def test_the_answer_is_fixed_and_the_detail_is_logged(
    patches, call, status, msgid, caplog
):
    with _patched(patches):
        _expect(call, status, msgid, caplog)


class _patched:  # pylint: disable=too-few-public-methods
    """Every ``(target, attribute, value)`` patched for the block."""

    def __init__(self, patches):
        self.patchers = [patch.object(t, a, v) for t, a, v in patches]

    def __enter__(self):
        for patcher in self.patchers:
            patcher.start()

    def __exit__(self, *exc):
        for patcher in reversed(self.patchers):
            patcher.stop()
