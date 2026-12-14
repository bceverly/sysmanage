# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Shared fixtures for the backend/tests tree (run as its own pytest process)."""

import os

import pytest

# No /etc/sysmanage.yaml needed: the example config is read only in the
# explicit development mode (backend/config/dev_mode.py, 28.28).
os.environ.setdefault("SYSMANAGE_DEV_MODE", "1")


@pytest.fixture(autouse=True)
def _no_real_email(monkeypatch):
    """No test may reach a real SMTP server -- see tests/smtp_guard.py."""
    from tests import smtp_guard  # noqa: PLC0415

    smtp_guard.install(monkeypatch)  # monkeypatch undoes it after the test


@pytest.fixture(autouse=True)
def _single_tenant_unless_a_test_says_otherwise(monkeypatch):
    """Single-tenant, as CI runs, whatever the developer's sysmanage.yaml says
    -- see the same guard in tests/conftest.py (stray audit rows reached a
    real dev database, 2026-10-16).  A test that needs multi-tenancy patches
    it on itself."""
    from backend.config import config  # noqa: PLC0415

    section = dict(config.config.get("multitenancy") or {})
    section["enabled"] = False
    monkeypatch.setitem(config.config, "multitenancy", section)
    monkeypatch.delenv("SYSMANAGE_MULTITENANCY", raising=False)


@pytest.fixture(scope="session", autouse=True)
def _command_keys_in_a_temporary_directory(tmp_path_factory):
    """Messages queued for a host are signed (ROADMAP 28.4); no test may write
    the signing keys into the real certificates directory."""
    from unittest.mock import patch  # noqa: PLC0415

    from backend.security import command_keys  # noqa: PLC0415

    from backend.security import queued_before_keys  # noqa: PLC0415

    path = tmp_path_factory.mktemp("command-keys") / command_keys.KEY_FILE
    # Fresh keys would start a sweep of the configured (real) database.
    with patch.object(command_keys, "key_path", return_value=path), patch.object(
        queued_before_keys, "start", return_value=None
    ):
        yield
