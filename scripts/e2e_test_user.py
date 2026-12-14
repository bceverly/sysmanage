#!/usr/bin/env python3
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
E2E Test User Management Script

Creates and removes a test user for Playwright E2E tests.
Usage:
    python scripts/e2e_test_user.py create
    python scripts/e2e_test_user.py delete

SYSMANAGE_E2E_DB_URL (a SQLAlchemy URL), when set, names the database to use;
`make test-e2e` sets it to its throwaway stack's (tests/ui/e2e_run.py).  Unset,
the database is resolved the way the server resolves its own.
"""

import os
import re
import sys
import uuid
from datetime import datetime, timezone

from argon2 import PasswordHasher
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

# Run as ``python scripts/e2e_test_user.py`` puts ``scripts/`` on sys.path[0],
# not the repo root -- add the repo root so the server's ``backend`` package
# (used for canonical DB-URL resolution in get_database_url) is importable.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Test user credentials - must match auth.setup.ts defaults
TEST_USER_EMAIL = "e2e-test@sysmanage.org"
TEST_USER_PASSWORD = "E2ETestPassword123!"
TEST_USER_ID = "e2e-test-user-id-00000000"  # Fixed ID for easy cleanup


def get_database_url():
    """Resolve the database URL the same way the running server does.

    Prefer the app's canonical resolver (``backend.persistence.db``): it loads
    the config through the server's loader, which overlays the DB password from
    OpenBAO when secrets have been moved out of YAML (the config-classification
    direction).  Reading the raw YAML directly (the fallback below) misses that
    overlay and yields an empty password -- which is why this script previously
    failed with ``fe_sendauth: no password supplied`` even though the server
    connects fine.
    """
    try:
        from backend.persistence.db import get_database_url as _app_db_url

        url = _app_db_url()
        if url:
            # The app's resolver returns a bare ``postgresql://`` URL and applies
            # the psycopg3-dialect rewrite separately (right before create_engine).
            # Do the same here, or SQLAlchemy defaults a bare ``postgresql://`` to
            # the psycopg2 dialect -- which this project does NOT install (it uses
            # psycopg3) → ModuleNotFoundError: No module named 'psycopg2'.
            try:
                from backend.persistence.db import _psycopg_url

                url = _psycopg_url(url)
            except Exception:  # noqa: BLE001 - helper absent; do the minimal rewrite
                if url.startswith("postgresql://"):
                    url = "postgresql+psycopg://" + url[len("postgresql://") :]
            # Mirror the app's masking-free log, but don't print the URL (it
            # carries the password).  The fallback below prints host/db only.
            print("Using server-resolved database URL")
            return url
    except Exception as exc:  # noqa: BLE001 - fall back to the YAML reader below
        print(f"Note: could not use the server DB resolver ({exc}); reading YAML.")

    import yaml

    config_paths = ["/etc/sysmanage.yaml", "sysmanage-dev.yaml"]

    for path in config_paths:
        try:
            with open(path, "r", encoding="utf-8") as f:
                config = yaml.safe_load(f)
                db_config = config.get("database", {})

                # Check if it has PostgreSQL-style config (host, port, etc.)
                if "host" in db_config:
                    host = db_config.get("host", "localhost")
                    port = db_config.get("port", 5432)
                    name = db_config.get("name", "sysmanage")
                    user = db_config.get("user", "sysmanage")
                    password = db_config.get("password", "")
                    url = f"postgresql+psycopg://{user}:{password}@{host}:{port}/{name}"
                    print(f"Using PostgreSQL database: {host}:{port}/{name}")
                    return url
                elif "path" in db_config:
                    db_path = db_config.get("path", "sysmanage.db")
                    print(f"Using SQLite database: {db_path}")
                    return f"sqlite:///{db_path}"
                else:
                    # Default to PostgreSQL with the config values
                    host = db_config.get("host", "localhost")
                    port = db_config.get("port", 5432)
                    name = db_config.get("name", "sysmanage")
                    user = db_config.get("user", "sysmanage")
                    password = db_config.get("password", "")
                    url = f"postgresql+psycopg://{user}:{password}@{host}:{port}/{name}"
                    print(f"Using PostgreSQL database: {host}:{port}/{name}")
                    return url
        except FileNotFoundError:
            continue
        except Exception as e:
            print(f"Warning: Error reading {path}: {e}")
            continue

    # Default to SQLite
    print("No config found, using default SQLite database")
    return "sqlite:///sysmanage.db"


def create_test_user(db_url=None):
    """Create a test user for E2E tests with all security roles.

    ``db_url`` (a SQLAlchemy URL) targets a specific database -- the Selenium
    suite passes its throwaway stack's; unset, the server's own resolution.
    """
    db_url = db_url or get_database_url()
    print("Connecting to database...")

    engine = create_engine(db_url)
    Session = sessionmaker(bind=engine)
    session = Session()

    try:
        # Check if user already exists
        result = session.execute(
            text('SELECT id FROM "user" WHERE userid = :email'),
            {"email": TEST_USER_EMAIL},
        )
        existing = result.fetchone()

        if existing:
            user_id = existing[0]
            print(
                f"Test user {TEST_USER_EMAIL} already exists, ensuring roles are assigned..."
            )
            # Ensure all security roles are assigned
            assign_all_security_roles(session, user_id)
            return True

        # Hash the password using argon2
        hasher = PasswordHasher()
        hashed_password = hasher.hash(TEST_USER_PASSWORD)

        # Generate a UUID for the user
        user_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc).replace(tzinfo=None)

        # Insert the test user
        session.execute(
            text("""
                INSERT INTO "user" (
                    id, active, userid, hashed_password,
                    is_locked, failed_login_attempts, is_admin,
                    first_name, last_name, created_at, updated_at
                ) VALUES (
                    :id, :active, :userid, :hashed_password,
                    :is_locked, :failed_login_attempts, :is_admin,
                    :first_name, :last_name, :created_at, :updated_at
                )
            """),
            {
                "id": user_id,
                "active": True,
                "userid": TEST_USER_EMAIL,
                "hashed_password": hashed_password,
                "is_locked": False,
                "failed_login_attempts": 0,
                "is_admin": True,  # Admin so they can access all features
                "first_name": "E2E",
                "last_name": "Test",
                "created_at": now,
                "updated_at": now,
            },
        )
        session.commit()
        print(f"Created test user: {TEST_USER_EMAIL}")
        print(
            "Password: (see TEST_USER_PASSWORD constant)"
        )  # nosec  # don't log actual password

        # Assign all security roles to the test user
        assign_all_security_roles(session, user_id)

        return True

    except Exception as e:
        session.rollback()
        print(f"Error creating test user: {e}")
        return False
    finally:
        session.close()
        engine.dispose()


def assign_all_security_roles(session, user_id):
    """Assign all security roles to the test user for full permissions."""
    try:
        # Get all security role IDs
        result = session.execute(text("SELECT id, name FROM security_roles"))
        roles = result.fetchall()

        if not roles:
            print("Warning: No security roles found in database")
            return

        roles_assigned = 0
        for role_id in (row[0] for row in roles):
            # Check if user already has this role
            existing = session.execute(
                text(
                    "SELECT id FROM user_security_roles WHERE user_id = :user_id AND role_id = :role_id"
                ),
                {"user_id": user_id, "role_id": role_id},
            ).fetchone()

            if not existing:
                # Assign the role
                session.execute(
                    text("""
                        INSERT INTO user_security_roles (id, user_id, role_id)
                        VALUES (:id, :user_id, :role_id)
                    """),
                    {
                        "id": str(uuid.uuid4()),
                        "user_id": user_id,
                        "role_id": role_id,
                    },
                )
                roles_assigned += 1

        session.commit()
        print(
            f"Assigned {roles_assigned} security roles to test user (total roles: {len(roles)})"
        )

    except Exception as e:
        session.rollback()
        print(f"Error assigning security roles: {e}")


def _delete_user_by_id(session, user_id, email):
    """Delete a single user and their related records by user ID."""
    related_tables = [
        "user_security_roles",
        "user_dashboard_card_preference",
        "user_data_grid_column_preference",
    ]

    # Allowlist of acceptable identifier characters for table names.
    # We validate every entry from ``related_tables`` against this
    # regex before interpolating into the DELETE statement so even a
    # future code change that adds an attacker-influenced table name
    # cannot inject SQL.  Belt-and-suspenders on top of the
    # hardcoded-list constraint above.
    _TABLE_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
    for table in related_tables:
        if not _TABLE_IDENT_RE.match(table):
            # Should never happen given the hardcoded list, but
            # defensive -- keeps the validation visible to semgrep.
            continue
        try:
            # Use a savepoint (context manager) so that a failure here
            # does not abort the outer transaction. PostgreSQL aborts
            # the whole transaction on error unless you use savepoints.
            # Table names validated by ``_TABLE_IDENT_RE`` above;
            # user_id is a bound parameter.  nosemgrep placed inline
            # on the flagged line so Semgrep Pro's line-precision
            # matcher picks it up.
            with session.begin_nested():
                session.execute(
                    text(  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text
                        f'DELETE FROM "{table}" WHERE user_id = :user_id'
                    ),  # nosec B608
                    {"user_id": user_id},
                )
        except Exception:
            # Table might not exist or have different name, ignore
            pass

    session.execute(
        text('DELETE FROM "user" WHERE id = :user_id'),
        {"user_id": user_id},
    )
    print(f"  Deleted: {email}")


def delete_test_user(db_url=None):
    """Delete the test user and any dynamically created e2e test users.

    ``db_url`` as for create_test_user().
    """
    db_url = db_url or get_database_url()
    print("Connecting to database...")

    engine = create_engine(db_url)
    Session = sessionmaker(bind=engine)
    session = Session()

    try:
        # Find the primary test user, e2e-test-*@example.com, and uitest_* users
        result = session.execute(
            text(
                'SELECT id, userid FROM "user" '
                "WHERE userid = :email OR userid LIKE :pattern1 "
                "OR userid LIKE :pattern2"
            ),
            {
                "email": TEST_USER_EMAIL,
                "pattern1": "e2e-test-%@example.com",
                "pattern2": "uitest_%@example.com",
            },
        )
        rows = result.fetchall()

        if not rows:
            print("No e2e test users found (already deleted?)")
            return True

        print(f"Found {len(rows)} e2e test user(s) to delete:")
        for user_id, email in rows:
            _delete_user_by_id(session, user_id, email)

        session.commit()
        print(f"Deleted {len(rows)} e2e test user(s)")
        return True

    except Exception as e:
        session.rollback()
        print(f"Error deleting test users: {e}")
        return False
    finally:
        session.close()
        engine.dispose()


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in ["create", "delete"]:
        print("Usage: python scripts/e2e_test_user.py [create|delete]")
        sys.exit(1)

    action = sys.argv[1]
    db_url = os.environ.get("SYSMANAGE_E2E_DB_URL") or None

    if action == "create":
        success = create_test_user(db_url)
    else:
        success = delete_test_user(db_url)

    sys.exit(0 if success else 1)


if __name__ == "__main__":
    main()
