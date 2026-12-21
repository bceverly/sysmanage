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


@pytest.fixture(autouse=True)
def _reset_auth_throttles_and_session_cache():
    """In-process auth state must not leak between tests (ROADMAP 28.5):
    link-token and API-key throttles, and the session liveness cache."""
    from backend.auth import api_key, session_state
    from backend.security import link_tokens

    link_tokens.reset_all()
    api_key.reset_failures()
    session_state.clear_cache()


def pytest_configure(config):
    """Under SYSMANAGE_LOG_SCAN=1 (`make scan-test-logs`, ROADMAP 28.5): the
    backend logs at DEBUG and each xdist worker writes its own --log-file,
    as tests/conftest.py does for the other tree.  Also marks this tree's
    security regression tests (ROADMAP 28.7)."""
    from tests.security_regression import suite as security_regression

    security_regression.register(config)
    if not os.environ.get("SYSMANAGE_LOG_SCAN"):
        return
    import gc  # noqa: PLC0415
    import logging  # noqa: PLC0415

    from backend.utils import verbosity_logger  # noqa: PLC0415

    logging.getLogger("backend").setLevel(logging.DEBUG)
    every_level = "DEBUG|INFO|WARNING|ERROR|CRITICAL"
    verbosity_logger.get_log_levels = lambda: every_level
    for obj in gc.get_objects():
        if isinstance(obj, verbosity_logger.FlexibleLogger):
            obj.enabled_levels = (
                obj._parse_enabled_levels()
            )  # pylint: disable=protected-access
    worker = os.environ.get("PYTEST_XDIST_WORKER")
    if worker and config.option.log_file:
        config.option.log_file = f"{config.option.log_file}.{worker}"
