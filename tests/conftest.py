# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Pytest configuration and shared fixtures for SysManage server tests.
"""

import logging
import os

# The suites may run with no /etc/sysmanage.yaml: let the config loader read
# sysmanage-dev.yaml.example (and a server start accept its published
# jwt_secret), which only the explicit development mode allows (28.28).
os.environ.setdefault("SYSMANAGE_DEV_MODE", "1")

# Silence FastAPI startup-phase logger chatter BEFORE we import backend.main.
# That import builds the app (CORS generation, route registration,
# exception-handler setup, websocket queue init, lifespan probe), and each
# of those phases emits ~5-15 INFO lines.  Setting the floor to WARNING for
# the relevant package roots keeps test output focused on actual test
# results.  The pytest.ini ``log_level = WARNING`` covers test-time capture;
# this block covers import-time logging.
_QUIETED_LOGGERS = (
    "backend.startup",
    "backend.websocket",
    "backend.api",
    "backend.api.proplus_routes",
    "websocket.agent",
    "uvicorn",
    "uvicorn.access",
    "uvicorn.error",
)
for _noisy_logger in _QUIETED_LOGGERS:
    logging.getLogger(_noisy_logger).setLevel(logging.WARNING)

# Silence FlexibleLogger.debug/info during the import of backend.main below.
# FlexibleLogger (backend/utils/verbosity_logger.py) has its own gate that
# bypasses the standard ``logging`` level system -- it always installs a
# DEBUG-level handler and decides per-call from a parsed config.  Both
# behaviors mean backend.main's ~50 import-time INFO lines reach stderr
# regardless of pytest.ini ``log_level``.  We swap the methods to no-ops
# only for the duration of the import; tests that exercise
# FlexibleLogger.debug/info directly (test_verbosity_logger_comprehensive)
# get the originals back afterwards.
import backend.utils.verbosity_logger as _verbosity_logger  # noqa: E402

_orig_debug = _verbosity_logger.FlexibleLogger.debug
_orig_info = _verbosity_logger.FlexibleLogger.info
_verbosity_logger.FlexibleLogger.debug = lambda *_a, **_k: None
_verbosity_logger.FlexibleLogger.info = lambda *_a, **_k: None

from typing import Generator
from unittest.mock import AsyncMock, Mock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.api.proplus_routes import mount_proplus_stub_routes
from backend.auth.auth_bearer import JWTBearer
from backend.main import app
from backend.persistence.db import Base, get_db
from backend.persistence.models import *  # Import all models explicitly
from backend.websocket.connection_manager import ConnectionManager
from tests.security_regression import suite as security_regression

# A test id is printed whole under ``-v``.  One parametrized with a 1 MB
# string (tests/services/test_asset_tag_csv.py) stalled every CI backend job
# at the same spot until its 45-minute timeout (v3.11.0.2, 2026-10-16), and
# nothing pointed at it.  Refuse such ids at collection instead: give the
# parametrize ``ids=``.
MAX_TEST_ID_LENGTH = 500

# tests/ui/ is the Selenium browser suite: it starts its own throwaway
# PostgreSQL, server and Vite and drives real browsers, and runs only via
# `make test-ui` (the BSDs, where Playwright has no build).  A plain
# `pytest tests` leaves it out, as `make test-python` and CI do with
# --ignore=tests/ui/.  Naming it (`pytest tests/ui`) still runs it.
collect_ignore = ["ui"]


@pytest.fixture(scope="session", autouse=True)
def _command_keys_in_a_temporary_directory(tmp_path_factory):
    """Messages queued for a host are signed (ROADMAP 28.4); no test may write
    the signing keys into the real certificates directory."""
    from backend.security import command_keys  # noqa: PLC0415

    from backend.security import queued_before_keys  # noqa: PLC0415

    path = tmp_path_factory.mktemp("command-keys") / command_keys.KEY_FILE
    # Fresh keys would start a sweep of the configured (real) database.
    with patch.object(command_keys, "key_path", lambda: path), patch.object(
        queued_before_keys, "start", lambda: None
    ):
        yield


def pytest_collection_modifyitems(config, items):  # pylint: disable=unused-argument
    """Fail collection on a test id too long for a CI log line."""
    too_long = [item.nodeid for item in items if len(item.nodeid) > MAX_TEST_ID_LENGTH]
    if too_long:
        names = "\n".join(
            f"  {nodeid[:120]}... ({len(nodeid)} chars)" for nodeid in too_long
        )
        raise pytest.UsageError(
            f"test ids longer than {MAX_TEST_ID_LENGTH} characters (pass ids= to "
            f"the parametrize):\n{names}"
        )


# Register stub routes for Pro+ modules (no modules loaded in test environment).
# Done while FlexibleLogger.info is still no-op'd so the "Mounted 10 Pro+ stub
# route group(s)" line doesn't trail the test summary.
mount_proplus_stub_routes(app, {})

# Restore FlexibleLogger.debug/info now that backend.main's import-time spam
# has been suppressed.  Tests that exercise FlexibleLogger (e.g.
# test_verbosity_logger_comprehensive) need the real methods.
_verbosity_logger.FlexibleLogger.debug = _orig_debug
_verbosity_logger.FlexibleLogger.info = _orig_info

# Test configuration with different ports to avoid conflicts with dev server
TEST_CONFIG = {
    "api": {
        "host": "localhost",
        "port": 9443,  # Different from dev server (6443)
        "certFile": "/tmp/test-cert.pem",
        "chainFile": "/tmp/test-chain.pem",
        "keyFile": "/tmp/test-key.pem",
    },
    "webui": {"host": "localhost", "port": 9080},  # Different from dev server (8080)
    "monitoring": {"heartbeat_timeout": 5},
    "security": {
        "password_salt": "test_salt",
        "admin_userid": "admin@test.com",
        "admin_password": "testpass",
        "jwt_secret": "test_jwt_secret_key_for_testing_purposes_32bytes",
        "jwt_algorithm": "HS256",
        "jwt_auth_timeout": 3600,
        "jwt_refresh_timeout": 86400,
        "max_failed_logins": 5,
        "account_lockout_duration": 15,
    },
}


@pytest.fixture
def engine():
    """Create a test database engine with a fresh schema for each test.

    Uses an **in-memory** SQLite database shared across connections via
    ``StaticPool`` (so separate sessions -- e.g. the partition resolver's own
    sessionmaker -- see the same data).  In-memory avoids the per-test file
    create/fsync/unlink that makes the suite crawl on Windows; the DB is
    discarded when the engine is disposed at test teardown.
    """
    test_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    # Enter test mode to prevent production database access
    from backend.persistence.db import enter_test_mode

    enter_test_mode(test_engine)

    # Import models to ensure metadata registration, then build the schema once.
    from backend.persistence import models  # noqa: F401

    Base.metadata.create_all(bind=test_engine)

    yield test_engine

    # Dispose closes the single pooled connection, discarding the in-memory DB.
    test_engine.dispose()

    from backend.persistence.db import exit_test_mode

    exit_test_mode()


@pytest.fixture
def db_session(engine):
    """Create a test database session.

    The ``engine`` fixture already built the schema on a fresh per-test
    in-memory database, so this just opens a session -- no redundant
    drop/create (which doubled the schema work on every test) and no
    per-test debug output (slow on the Windows console).
    """
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


@pytest.fixture
def mock_config():
    """Mock the configuration system to use test config."""
    with patch("backend.config.config.get_config", return_value=TEST_CONFIG):
        yield TEST_CONFIG


@pytest.fixture
def session(db_session):
    """Alias for db_session to match test expectations."""
    return db_session


@pytest.fixture
def client(engine, db_session, mock_config):
    """Create a test client with test database and mocked config."""
    import hashlib
    from uuid import UUID

    from argon2 import PasswordHasher

    from backend.auth.auth_bearer import get_current_user
    from backend.persistence.models import (
        SecurityRole,
        SecurityRoleGroup,
        User,
        UserSecurityRole,
    )
    from backend.security.roles import SecurityRoles

    # Create security role groups and roles in test database
    groups = [
        {
            "id": UUID("00000000-0000-0000-0000-000000000001"),
            "name": "Host Management",
            "description": "Roles for managing hosts",
        },
        {
            "id": UUID("00000000-0000-0000-0000-000000000002"),
            "name": "Package Management",
            "description": "Roles for managing packages",
        },
        {
            "id": UUID("00000000-0000-0000-0000-000000000003"),
            "name": "Secrets Management",
            "description": "Roles for managing secrets",
        },
        {
            "id": UUID("00000000-0000-0000-0000-000000000004"),
            "name": "User Management",
            "description": "Roles for managing users",
        },
        {
            "id": UUID("00000000-0000-0000-0000-000000000005"),
            "name": "Script Management",
            "description": "Roles for managing scripts",
        },
        {
            "id": UUID("00000000-0000-0000-0000-000000000006"),
            "name": "Report Management",
            "description": "Roles for managing reports",
        },
        {
            "id": UUID("00000000-0000-0000-0000-000000000007"),
            "name": "Integration Management",
            "description": "Roles for managing integrations",
        },
        {
            "id": UUID("00000000-0000-0000-0000-000000000008"),
            "name": "Ubuntu Pro Management",
            "description": "Roles for Ubuntu Pro",
        },
        {
            "id": UUID("00000000-0000-0000-0000-000000000010"),
            "name": "Settings",
            "description": "Permissions related to system settings",
        },
    ]

    for group_data in groups:
        group = SecurityRoleGroup(**group_data)
        db_session.merge(group)

    role_to_group = {
        SecurityRoles.APPROVE_HOST_REGISTRATION: UUID(
            "00000000-0000-0000-0000-000000000001"
        ),
        SecurityRoles.DELETE_HOST: UUID("00000000-0000-0000-0000-000000000001"),
        SecurityRoles.VIEW_HOST_DETAILS: UUID("00000000-0000-0000-0000-000000000001"),
        SecurityRoles.REBOOT_HOST: UUID("00000000-0000-0000-0000-000000000001"),
        SecurityRoles.SHUTDOWN_HOST: UUID("00000000-0000-0000-0000-000000000001"),
        SecurityRoles.EDIT_TAGS: UUID("00000000-0000-0000-0000-000000000001"),
        SecurityRoles.STOP_HOST_SERVICE: UUID("00000000-0000-0000-0000-000000000001"),
        SecurityRoles.START_HOST_SERVICE: UUID("00000000-0000-0000-0000-000000000001"),
        SecurityRoles.RESTART_HOST_SERVICE: UUID(
            "00000000-0000-0000-0000-000000000001"
        ),
        SecurityRoles.ADD_PACKAGE: UUID("00000000-0000-0000-0000-000000000002"),
        SecurityRoles.APPLY_SOFTWARE_UPDATE: UUID(
            "00000000-0000-0000-0000-000000000002"
        ),
        SecurityRoles.APPLY_HOST_OS_UPGRADE: UUID(
            "00000000-0000-0000-0000-000000000002"
        ),
        SecurityRoles.DEPLOY_SSH_KEY: UUID("00000000-0000-0000-0000-000000000003"),
        SecurityRoles.DEPLOY_CERTIFICATE: UUID("00000000-0000-0000-0000-000000000003"),
        SecurityRoles.ADD_SECRET: UUID("00000000-0000-0000-0000-000000000003"),
        SecurityRoles.DELETE_SECRET: UUID("00000000-0000-0000-0000-000000000003"),
        SecurityRoles.EDIT_SECRET: UUID("00000000-0000-0000-0000-000000000003"),
        SecurityRoles.STOP_VAULT: UUID("00000000-0000-0000-0000-000000000003"),
        SecurityRoles.START_VAULT: UUID("00000000-0000-0000-0000-000000000003"),
        SecurityRoles.ADD_USER: UUID("00000000-0000-0000-0000-000000000004"),
        SecurityRoles.EDIT_USER: UUID("00000000-0000-0000-0000-000000000004"),
        SecurityRoles.LOCK_USER: UUID("00000000-0000-0000-0000-000000000004"),
        SecurityRoles.UNLOCK_USER: UUID("00000000-0000-0000-0000-000000000004"),
        SecurityRoles.DELETE_USER: UUID("00000000-0000-0000-0000-000000000004"),
        SecurityRoles.RESET_USER_PASSWORD: UUID("00000000-0000-0000-0000-000000000004"),
        SecurityRoles.ADD_SCRIPT: UUID("00000000-0000-0000-0000-000000000005"),
        SecurityRoles.EDIT_SCRIPT: UUID("00000000-0000-0000-0000-000000000005"),
        SecurityRoles.DELETE_SCRIPT: UUID("00000000-0000-0000-0000-000000000005"),
        SecurityRoles.RUN_SCRIPT: UUID("00000000-0000-0000-0000-000000000005"),
        SecurityRoles.DELETE_SCRIPT_EXECUTION: UUID(
            "00000000-0000-0000-0000-000000000005"
        ),
        SecurityRoles.VIEW_REPORT: UUID("00000000-0000-0000-0000-000000000006"),
        SecurityRoles.GENERATE_PDF_REPORT: UUID("00000000-0000-0000-0000-000000000006"),
        SecurityRoles.DELETE_QUEUE_MESSAGE: UUID(
            "00000000-0000-0000-0000-000000000007"
        ),
        SecurityRoles.ENABLE_GRAFANA_INTEGRATION: UUID(
            "00000000-0000-0000-0000-000000000007"
        ),
        SecurityRoles.ATTACH_UBUNTU_PRO: UUID("00000000-0000-0000-0000-000000000008"),
        SecurityRoles.DETACH_UBUNTU_PRO: UUID("00000000-0000-0000-0000-000000000008"),
        SecurityRoles.CHANGE_UBUNTU_PRO_MASTER_KEY: UUID(
            "00000000-0000-0000-0000-000000000008"
        ),
        # Settings group - Firewall Roles
        SecurityRoles.ADD_FIREWALL_ROLE: UUID("00000000-0000-0000-0000-000000000010"),
        SecurityRoles.EDIT_FIREWALL_ROLE: UUID("00000000-0000-0000-0000-000000000010"),
        SecurityRoles.DELETE_FIREWALL_ROLE: UUID(
            "00000000-0000-0000-0000-000000000010"
        ),
        SecurityRoles.VIEW_FIREWALL_ROLES: UUID("00000000-0000-0000-0000-000000000010"),
        # Secrets group - GPG Key Management (Slice 2)
        SecurityRoles.MANAGE_GPG_KEYS: UUID("00000000-0000-0000-0000-000000000003"),
        # Checked by the 28.5 shared-state routes (role_required)
        SecurityRoles.EDIT_HOST_HOSTNAME: UUID("00000000-0000-0000-0000-000000000001"),
        SecurityRoles.CREATE_CHILD_HOST: UUID("00000000-0000-0000-0000-000000000001"),
        SecurityRoles.CONNECT_HOST_TO_GRAYLOG: UUID(
            "00000000-0000-0000-0000-000000000007"
        ),
        SecurityRoles.EDIT_USER_SECURITY_ROLES: UUID(
            "00000000-0000-0000-0000-000000000004"
        ),
    }

    for role_enum, group_id in role_to_group.items():
        role_id = UUID(
            hashlib.blake2b(role_enum.value.encode(), digest_size=16).hexdigest()
        )
        role = SecurityRole(
            id=role_id,
            name=role_enum.value,
            description=f"Permission to {role_enum.value.lower()}",
            group_id=group_id,
        )
        db_session.merge(role)

    db_session.commit()

    # Create test user with all roles
    password_hasher = PasswordHasher()
    hashed_password = password_hasher.hash("testpassword")

    test_user = User(
        userid="test_user@example.com",
        hashed_password=hashed_password,
        first_name="Test",
        last_name="User",
        active=True,
        is_admin=False,
    )
    db_session.add(test_user)
    db_session.commit()
    db_session.refresh(test_user)

    # Assign all roles to test user
    all_roles = db_session.query(SecurityRole).all()
    for role in all_roles:
        user_role = UserSecurityRole(
            user_id=test_user.id,
            role_id=role.id,
            granted_by=test_user.id,
        )
        db_session.add(user_role)

    db_session.commit()
    test_user.load_role_cache(db_session)

    def override_get_db():
        try:
            yield db_session
        finally:
            pass

    def override_get_current_user():
        return "test_user@example.com"

    # Mock the FastAPI app lifespan to prevent service startup during tests
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def mock_lifespan(app):
        yield

    # Replace the lifespan manager
    original_lifespan = app.router.lifespan_context
    app.router.lifespan_context = mock_lifespan

    try:
        app.dependency_overrides[get_db] = override_get_db
        app.dependency_overrides[get_current_user] = override_get_current_user

        async def mock_jwt_call(self, request=None):
            return "test_token"

        with patch("backend.auth.auth_bearer.JWTBearer.__call__", new=mock_jwt_call):
            with TestClient(app) as test_client:
                yield test_client
    finally:
        # In ``finally``: a teardown that raises must never leave these on the
        # real app -- a leaked get_current_user override turns off auth for
        # every later test in the process.
        app.dependency_overrides.clear()
        app.router.lifespan_context = original_lifespan


@pytest.fixture
def authenticated_client(db_session, mock_config):
    """Create a test client with test database and mocked JWT auth."""
    import hashlib
    from unittest.mock import patch
    from uuid import UUID

    from argon2 import PasswordHasher

    from backend.persistence.models import (
        SecurityRole,
        SecurityRoleGroup,
        User,
        UserSecurityRole,
    )
    from backend.security.roles import SecurityRoles

    # Create security role groups and roles in test database
    groups = [
        {
            "id": UUID("00000000-0000-0000-0000-000000000001"),
            "name": "Host Management",
            "description": "Roles for managing hosts",
        },
        {
            "id": UUID("00000000-0000-0000-0000-000000000002"),
            "name": "Package Management",
            "description": "Roles for managing packages",
        },
        {
            "id": UUID("00000000-0000-0000-0000-000000000003"),
            "name": "Secrets Management",
            "description": "Roles for managing secrets",
        },
        {
            "id": UUID("00000000-0000-0000-0000-000000000004"),
            "name": "User Management",
            "description": "Roles for managing users",
        },
        {
            "id": UUID("00000000-0000-0000-0000-000000000005"),
            "name": "Script Management",
            "description": "Roles for managing scripts",
        },
        {
            "id": UUID("00000000-0000-0000-0000-000000000006"),
            "name": "Report Management",
            "description": "Roles for managing reports",
        },
        {
            "id": UUID("00000000-0000-0000-0000-000000000007"),
            "name": "Integration Management",
            "description": "Roles for managing integrations",
        },
        {
            "id": UUID("00000000-0000-0000-0000-000000000008"),
            "name": "Ubuntu Pro Management",
            "description": "Roles for Ubuntu Pro",
        },
        {
            "id": UUID("00000000-0000-0000-0000-000000000010"),
            "name": "Settings",
            "description": "Permissions related to system settings",
        },
    ]

    for group_data in groups:
        group = SecurityRoleGroup(**group_data)
        db_session.merge(group)

    role_to_group = {
        SecurityRoles.APPROVE_HOST_REGISTRATION: UUID(
            "00000000-0000-0000-0000-000000000001"
        ),
        SecurityRoles.DELETE_HOST: UUID("00000000-0000-0000-0000-000000000001"),
        SecurityRoles.VIEW_HOST_DETAILS: UUID("00000000-0000-0000-0000-000000000001"),
        SecurityRoles.REBOOT_HOST: UUID("00000000-0000-0000-0000-000000000001"),
        SecurityRoles.SHUTDOWN_HOST: UUID("00000000-0000-0000-0000-000000000001"),
        SecurityRoles.EDIT_TAGS: UUID("00000000-0000-0000-0000-000000000001"),
        SecurityRoles.STOP_HOST_SERVICE: UUID("00000000-0000-0000-0000-000000000001"),
        SecurityRoles.START_HOST_SERVICE: UUID("00000000-0000-0000-0000-000000000001"),
        SecurityRoles.RESTART_HOST_SERVICE: UUID(
            "00000000-0000-0000-0000-000000000001"
        ),
        SecurityRoles.ADD_PACKAGE: UUID("00000000-0000-0000-0000-000000000002"),
        SecurityRoles.APPLY_SOFTWARE_UPDATE: UUID(
            "00000000-0000-0000-0000-000000000002"
        ),
        SecurityRoles.APPLY_HOST_OS_UPGRADE: UUID(
            "00000000-0000-0000-0000-000000000002"
        ),
        SecurityRoles.DEPLOY_SSH_KEY: UUID("00000000-0000-0000-0000-000000000003"),
        SecurityRoles.DEPLOY_CERTIFICATE: UUID("00000000-0000-0000-0000-000000000003"),
        SecurityRoles.ADD_SECRET: UUID("00000000-0000-0000-0000-000000000003"),
        SecurityRoles.DELETE_SECRET: UUID("00000000-0000-0000-0000-000000000003"),
        SecurityRoles.EDIT_SECRET: UUID("00000000-0000-0000-0000-000000000003"),
        SecurityRoles.STOP_VAULT: UUID("00000000-0000-0000-0000-000000000003"),
        SecurityRoles.START_VAULT: UUID("00000000-0000-0000-0000-000000000003"),
        SecurityRoles.ADD_USER: UUID("00000000-0000-0000-0000-000000000004"),
        SecurityRoles.EDIT_USER: UUID("00000000-0000-0000-0000-000000000004"),
        SecurityRoles.LOCK_USER: UUID("00000000-0000-0000-0000-000000000004"),
        SecurityRoles.UNLOCK_USER: UUID("00000000-0000-0000-0000-000000000004"),
        SecurityRoles.DELETE_USER: UUID("00000000-0000-0000-0000-000000000004"),
        SecurityRoles.RESET_USER_PASSWORD: UUID("00000000-0000-0000-0000-000000000004"),
        SecurityRoles.ADD_SCRIPT: UUID("00000000-0000-0000-0000-000000000005"),
        SecurityRoles.EDIT_SCRIPT: UUID("00000000-0000-0000-0000-000000000005"),
        SecurityRoles.DELETE_SCRIPT: UUID("00000000-0000-0000-0000-000000000005"),
        SecurityRoles.RUN_SCRIPT: UUID("00000000-0000-0000-0000-000000000005"),
        SecurityRoles.DELETE_SCRIPT_EXECUTION: UUID(
            "00000000-0000-0000-0000-000000000005"
        ),
        SecurityRoles.VIEW_REPORT: UUID("00000000-0000-0000-0000-000000000006"),
        SecurityRoles.GENERATE_PDF_REPORT: UUID("00000000-0000-0000-0000-000000000006"),
        SecurityRoles.DELETE_QUEUE_MESSAGE: UUID(
            "00000000-0000-0000-0000-000000000007"
        ),
        SecurityRoles.ENABLE_GRAFANA_INTEGRATION: UUID(
            "00000000-0000-0000-0000-000000000007"
        ),
        SecurityRoles.ATTACH_UBUNTU_PRO: UUID("00000000-0000-0000-0000-000000000008"),
        SecurityRoles.DETACH_UBUNTU_PRO: UUID("00000000-0000-0000-0000-000000000008"),
        SecurityRoles.CHANGE_UBUNTU_PRO_MASTER_KEY: UUID(
            "00000000-0000-0000-0000-000000000008"
        ),
        # Settings group - Firewall Roles
        SecurityRoles.ADD_FIREWALL_ROLE: UUID("00000000-0000-0000-0000-000000000010"),
        SecurityRoles.EDIT_FIREWALL_ROLE: UUID("00000000-0000-0000-0000-000000000010"),
        SecurityRoles.DELETE_FIREWALL_ROLE: UUID(
            "00000000-0000-0000-0000-000000000010"
        ),
        SecurityRoles.VIEW_FIREWALL_ROLES: UUID("00000000-0000-0000-0000-000000000010"),
        # Secrets group - GPG Key Management (Slice 2)
        SecurityRoles.MANAGE_GPG_KEYS: UUID("00000000-0000-0000-0000-000000000003"),
        # Checked by the 28.5 shared-state routes (role_required)
        SecurityRoles.EDIT_HOST_HOSTNAME: UUID("00000000-0000-0000-0000-000000000001"),
        SecurityRoles.CREATE_CHILD_HOST: UUID("00000000-0000-0000-0000-000000000001"),
        SecurityRoles.CONNECT_HOST_TO_GRAYLOG: UUID(
            "00000000-0000-0000-0000-000000000007"
        ),
        SecurityRoles.EDIT_USER_SECURITY_ROLES: UUID(
            "00000000-0000-0000-0000-000000000004"
        ),
    }

    for role_enum, group_id in role_to_group.items():
        role_id = UUID(
            hashlib.blake2b(role_enum.value.encode(), digest_size=16).hexdigest()
        )
        role = SecurityRole(
            id=role_id,
            name=role_enum.value,
            description=f"Permission to {role_enum.value.lower()}",
            group_id=group_id,
        )
        db_session.merge(role)

    db_session.commit()

    # Create test user with all roles if it doesn't exist
    test_user = (
        db_session.query(User).filter(User.userid == "test_user@example.com").first()
    )

    if not test_user:
        password_hasher = PasswordHasher()
        test_user = User(
            userid="test_user@example.com",
            hashed_password=password_hasher.hash("testpassword"),
            first_name="Test",
            last_name="User",
            active=True,
            is_admin=False,
        )
        db_session.add(test_user)
        db_session.commit()
        db_session.refresh(test_user)

        # Assign all roles to test user
        all_roles = db_session.query(SecurityRole).all()
        for role in all_roles:
            user_role = UserSecurityRole(
                user_id=test_user.id,
                role_id=role.id,
                granted_by=test_user.id,
            )
            db_session.add(user_role)

        db_session.commit()

    # Load role cache for quick permission checking
    test_user.load_role_cache(db_session)

    def override_get_db():
        try:
            yield db_session
        finally:
            pass

    # Mock the FastAPI app lifespan to prevent service startup during tests
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def mock_lifespan(app):
        # Mock startup - do nothing
        yield
        # Mock shutdown - do nothing

    # Replace the lifespan manager
    original_lifespan = app.router.lifespan_context
    app.router.lifespan_context = mock_lifespan

    try:
        # Override database dependency
        app.dependency_overrides[get_db] = override_get_db

        # Override get_current_user dependency
        from backend.auth.auth_bearer import JWTBearer, get_current_user

        def override_get_current_user():
            return "test_user@example.com"

        app.dependency_overrides[get_current_user] = override_get_current_user

        # Override JWTBearer dependency to return a test token
        def override_jwt_bearer():
            return "test_token"

        # Create an instance to override
        jwt_bearer_instance = JWTBearer()
        app.dependency_overrides[jwt_bearer_instance] = override_jwt_bearer

        # Patch JWTBearer to always succeed
        async def mock_jwt_auth(self, request=None):
            return "test_token"

        with patch("backend.auth.auth_bearer.JWTBearer.__call__", new=mock_jwt_auth):
            with TestClient(app) as test_client:
                yield test_client
    finally:
        # In ``finally`` (see above): never leave an auth override behind.
        app.dependency_overrides.clear()
        # Restore original lifespan
        app.router.lifespan_context = original_lifespan


@pytest.fixture
def auth_headers(client, mock_config):
    """Provide authentication headers for test requests."""
    # The test user is already created in the client fixture
    # Create a valid JWT token for the test user
    import time

    import jwt

    payload = {
        "user_id": "test_user@example.com",
        "expires": time.time() + int(mock_config["security"]["jwt_auth_timeout"]),
        "typ": "access",
        "sid": "test-session",
        "iat": time.time(),
    }

    token = jwt.encode(
        payload,
        mock_config["security"]["jwt_secret"],
        algorithm=mock_config["security"]["jwt_algorithm"],
    )

    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def mock_login_security():
    """Mock the login security service."""
    mock_security = Mock()
    mock_security.unlock_user_account = Mock()
    mock_security.is_account_locked = Mock(return_value=False)
    mock_security.record_failed_login = Mock()
    mock_security.record_successful_login = Mock()

    with patch("backend.security.login_security.login_security", mock_security):
        yield mock_security


@pytest.fixture
def mock_websocket():
    """Create a mock WebSocket for testing."""
    mock_ws = AsyncMock()
    mock_ws.accept = AsyncMock()
    mock_ws.send_text = AsyncMock()
    mock_ws.receive_text = AsyncMock(return_value='{"test": "data"}')
    return mock_ws


@pytest.fixture
def connection_manager():
    """Create a fresh connection manager for testing."""
    return ConnectionManager()


# Async test helper
def log_scan_configure(config):
    """Under SYSMANAGE_LOG_SCAN=1: the backend logs at DEBUG and each xdist
    worker writes its own --log-file (scripts/scan_logs_for_secrets.py)."""
    if not os.environ.get("SYSMANAGE_LOG_SCAN"):
        return
    import gc  # noqa: PLC0415

    logging.getLogger("backend").setLevel(logging.DEBUG)
    for name in _QUIETED_LOGGERS:
        logging.getLogger(name).setLevel(logging.DEBUG)
    # FlexibleLogger gates each call on the configured levels: open every
    # level on the loggers made so far and on the ones made later.
    every_level = "DEBUG|INFO|WARNING|ERROR|CRITICAL"
    _verbosity_logger.get_log_levels = lambda: every_level
    for obj in gc.get_objects():
        if isinstance(obj, _verbosity_logger.FlexibleLogger):
            obj.enabled_levels = (
                obj._parse_enabled_levels()
            )  # pylint: disable=protected-access
    worker = os.environ.get("PYTEST_XDIST_WORKER")
    if worker and config.option.log_file:
        config.option.log_file = f"{config.option.log_file}.{worker}"


def pytest_configure(config):
    """Configure pytest for async testing."""
    import sys

    # Silence the chatty startup/route-registration narration during tests.
    # Operational INFO from `backend.startup.*` is useful only at first
    # boot of a real server; in pytest it just floods stderr with hundreds
    # of "Adding X router" lines per worker.  Bumping `backend` to WARNING
    # keeps real warnings/errors visible while suppressing the noise.
    # Crank back up locally with: `pytest -o log_cli=true --log-cli-level=DEBUG`
    logging.getLogger("backend").setLevel(logging.WARNING)
    # httpx logs every test request at INFO; same treatment.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    # `make scan-test-logs` (ROADMAP 28.5) wants every record, in one file
    # per xdist worker (workers sharing one --log-file overwrite each other).
    log_scan_configure(config)
    security_regression.register(config)  # mark its tests (ROADMAP 28.7)

    # Ensure auth_handler has a usable JWT secret BEFORE any test module is
    # collected.  Under the v3.0 minimal-config layout jwt_secret lives in
    # OpenBAO and is absent from the YAML, so auth_handler captures "" at
    # import time.  ``pytest_configure`` runs before collection, so setting it
    # here means even modules that do ``from ...auth_handler import JWT_SECRET``
    # at top level bind the correct value (a top-level import otherwise captures
    # the stale "").  Mirrors the OpenBAO overlay's runtime reassignment in
    # secrets_bootstrap.refresh_secrets_from_openbao.
    from backend.auth import auth_handler

    auth_handler.JWT_SECRET = TEST_CONFIG["security"]["jwt_secret"]
    auth_handler.JWT_ALGORITHM = TEST_CONFIG["security"]["jwt_algorithm"]

    if sys.version_info >= (3, 7):
        # For Python 3.7+, use the built-in asyncio support
        pass
    else:
        # For older versions, ensure asyncio mode works
        config.option.asyncio_mode = "auto"


# ---------------------------------------------------------------------------
# Pro+ relocation (Phase 2): a fixture that registers the REAL compiled
# multitenancy_engine into the seam, so behavioral tests of relocated logic run
# against the actual artifact.  Skips when the .so isn't importable (pure OSS
# CI), so the OSS suite never hard-depends on the Pro+ build.
# ---------------------------------------------------------------------------
@pytest.fixture
def real_engine():
    """Register the REAL compiled multitenancy_engine into the seam.

    Discovery/loading is centralized in :mod:`tests._engine_loader`.
    ``require_engine`` skips only on a genuine OSS-only run (no Pro+ checkout)
    and fails loudly if the engine is present but won't load for this
    platform/interpreter -- so this stops silently skipping.
    """
    from unittest.mock import MagicMock

    from backend.multitenancy import seam
    from tests._engine_loader import require_engine

    mod = require_engine("multitenancy_engine")
    seam.register_engine(MagicMock(), module=mod)
    yield mod
    seam.unregister_engine()


@pytest.fixture(autouse=True)
def _single_tenant_unless_a_test_says_otherwise():
    """Tests run single-tenant, as CI does, whatever the developer's own
    /etc/sysmanage.yaml says.

    Code that reads the global switch (AuditService's per-tenant routing,
    get_request_engine, ...) otherwise follows the machine's config: on a
    developer box with multi-tenancy on, a test outside test mode had its
    audit row routed through ``db.get_engine()`` -- the REAL dev database --
    which left 14 test rows there (2026-10-16).  A test that needs
    multi-tenancy patches it on itself, which overrides this.  The INPUTS are
    pinned (the yaml value, no env override), not the function, so tests of
    ``is_multitenancy_enabled`` itself still exercise it."""
    from backend.config import config as config_module  # noqa: PLC0415

    section = dict(config_module.config.get("multitenancy") or {})
    section["enabled"] = False
    with patch.dict(config_module.config, {"multitenancy": section}), patch.dict(
        os.environ, {}, clear=False
    ):
        os.environ.pop("SYSMANAGE_MULTITENANCY", None)
        yield


@pytest.fixture(autouse=True)
def _restore_dependency_overrides():
    """Put ``app.dependency_overrides`` back exactly as it was after EVERY test.

    About ten test files set a ``get_current_user`` override on the shared app
    and never removed it, so whichever test ran next on that worker was
    silently authenticated -- an "unauthenticated" test read 404 instead of
    401, and a role-escalation test's POST /user got far enough to send a
    real setup email (2026-10-16).  Snapshot and restore instead of trusting
    every file to clean up after itself."""
    saved = dict(app.dependency_overrides)
    yield
    app.dependency_overrides.clear()
    app.dependency_overrides.update(saved)


from tests._license_cache_guard import (  # noqa: E402,F401  pylint: disable=W0611
    _no_host_dev_module_trust,
    _no_real_license_key_cache,
)


@pytest.fixture(autouse=True)
def _no_real_email(monkeypatch):
    """Every test: SMTP goes to tests/smtp_guard.FakeSMTP, never the network
    (a security test once mailed the developer's Gmail -- see smtp_guard)."""
    from tests import smtp_guard  # noqa: PLC0415

    smtp_guard.install(monkeypatch)
    yield


@pytest.fixture(autouse=True)
def _no_heartbeat_outage_grace():
    """The heartbeat monitor's post-start grace (Phase 22.2) is process-wide:
    a test that starts the service must not put every later test inside it."""
    from backend.monitoring import heartbeat_monitor

    heartbeat_monitor._service_started_at = None  # pylint: disable=protected-access
    yield
    heartbeat_monitor._service_started_at = None  # pylint: disable=protected-access


@pytest.fixture(autouse=True)
def _generous_drain_budgets(monkeypatch):
    """The queue drains stop when their time budget (0.5-0.75 s) runs out.
    Tests check WHICH work a drain does, not how fast: on a loaded parallel
    run the real budget ran out mid-test and failed them at random."""
    from backend.websocket import (  # pylint: disable=import-outside-toplevel
        inbound_processor,
        outbound_processor,
    )

    monkeypatch.setattr(inbound_processor, "INBOUND_BUDGET_SECONDS", 30.0)
    # Expiry is throttled per process; every test starts with it due.
    monkeypatch.setattr(inbound_processor, "_last_expiry", float("-inf"))
    # The oldest-waiting-hosts window is cached per process; start empty.
    inbound_processor.forget_host_window()
    monkeypatch.setattr(outbound_processor, "OUTBOUND_BUDGET_SECONDS", 30.0)


@pytest.fixture(autouse=True)
def _fresh_geo_backoff():
    """The ipapi pause and the per-address miss cache are per process
    (Phase 22.3); one test's misses must not answer another's lookups."""
    from backend.services import (  # pylint: disable=import-outside-toplevel
        geolocation_service,
    )

    geolocation_service.reset_lookup_backoff()
    yield
    geolocation_service.reset_lookup_backoff()


@pytest.fixture(autouse=True)
def _fresh_plugin_negative_cache():
    """A 404 for a plugin bundle is remembered per process (Phase 22.4);
    one test's 404 must not answer another's download."""
    from backend.licensing import (  # pylint: disable=import-outside-toplevel
        plugin_bundle_loader,
    )

    plugin_bundle_loader._no_bundle_at.clear()  # pylint: disable=protected-access
    yield
    plugin_bundle_loader._no_bundle_at.clear()  # pylint: disable=protected-access


@pytest.fixture(autouse=True)
def _fresh_host_tenant_cache():
    """Host->tenant bindings are cached per process (Phase 22); one test's
    binding must not route another test's host."""
    from backend.services import (  # pylint: disable=import-outside-toplevel
        host_tenant_index,
    )

    host_tenant_index.clear_cache()
    yield
    host_tenant_index.clear_cache()


@pytest.fixture(autouse=True)
def _no_ntp_queries(request, monkeypatch):
    """Clock statuses (Phase 23.3) check the server's own clock against an NTP
    reference.  Tests never reach the network: the reference answers "in
    sync" -- except in the module that tests that query itself."""
    from backend.services import (  # pylint: disable=import-outside-toplevel
        server_clock,
    )

    server_clock._cache.clear()  # pylint: disable=protected-access
    if request.module.__name__.rsplit(".", 1)[-1] != "test_server_clock":
        monkeypatch.setattr(server_clock, "sntp_offset_ms", lambda _server: 0.0)
    yield
    server_clock._cache.clear()  # pylint: disable=protected-access


@pytest.fixture(autouse=True)
def _no_security_catalog_export(request, monkeypatch):
    """A collection run carrying CVE data exports the server's whole CVE and
    advisory catalog (services/airgap_catalog, 2026-11-23) through the shared
    database -- which the run-tick tests do not have, so each one waited out
    a connection timeout.  Stubbed except where a test asks for the real one
    (``@pytest.mark.real_catalog_export``)."""
    if request.node.get_closest_marker("real_catalog_export"):
        return
    from backend.services import airgap_run_tick  # noqa: PLC0415

    monkeypatch.setattr(
        airgap_run_tick,
        "_resolve_catalog",
        lambda run, staging: {"files": [], "commands": []},
    )


@pytest.fixture(autouse=True)
def _reset_auth_throttles_and_session_cache():
    """In-process auth state must not leak between tests (ROADMAP 28.5):
    link-token and API-key throttles, and the session liveness cache."""
    from backend.auth import api_key, session_state
    from backend.security import link_tokens

    link_tokens.reset_all()
    api_key.reset_failures()
    session_state.clear_cache()
    yield
