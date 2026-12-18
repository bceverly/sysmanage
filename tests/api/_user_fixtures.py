# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""User fixtures for the tests/api suite, kept out of conftest.py for file
length.  conftest.py imports them, which registers them as fixtures."""

import pytest
from argon2 import PasswordHasher

from backend.main import app
from backend.persistence import models


@pytest.fixture
def mock_current_user(session):
    """Mock the current user dependency for authenticated tests."""
    from backend.auth.auth_bearer import get_current_user

    # Return a string userid instead of a Mock object to avoid database binding issues
    test_userid = "test@example.com"

    # Create test user with all roles if it doesn't exist
    existing_user = (
        session.query(models.User).filter(models.User.userid == test_userid).first()
    )

    if not existing_user:
        # Create test user
        password_hasher = PasswordHasher()
        test_user = models.User(
            userid=test_userid,
            hashed_password=password_hasher.hash("testpassword"),
            first_name="Test",
            last_name="User",
            active=True,
            is_admin=False,
        )
        session.add(test_user)
        session.commit()
        session.refresh(test_user)

        # Assign all roles to test user
        all_roles = session.query(models.SecurityRole).all()
        for role in all_roles:
            user_role = models.UserSecurityRole(
                user_id=test_user.id,
                role_id=role.id,
                granted_by=test_user.id,
            )
            session.add(user_role)
        session.commit()

        # Load role cache for quick permission checking
        test_user.load_role_cache(session)
    else:
        # Load role cache if user already exists
        existing_user.load_role_cache(session)

    def override_get_current_user():
        return test_userid

    app.dependency_overrides[get_current_user] = override_get_current_user
    yield test_userid
    # Clean up the override
    if get_current_user in app.dependency_overrides:
        del app.dependency_overrides[get_current_user]


@pytest.fixture
def create_admin_user_with_roles(session):
    """
    Create an admin user with all security roles.

    This fixture should be used by tests that require a fully-privileged admin user
    for testing RBAC-protected endpoints. The user created has the email
    'admin@sysmanage.org' and all 35 security roles assigned.

    Returns:
        User: The created admin user object with role cache loaded
    """
    # Check if admin user already exists (some tests create it themselves)
    existing_admin = (
        session.query(models.User)
        .filter(models.User.userid == "admin@sysmanage.org")
        .first()
    )

    if existing_admin:
        # Load role cache and return existing user
        existing_admin.load_role_cache(session)
        return existing_admin

    # Create admin user
    password_hasher = PasswordHasher()
    admin_user = models.User(
        userid="admin@sysmanage.org",
        hashed_password=password_hasher.hash("admin_pass"),
        first_name="Admin",
        last_name="User",
        active=True,
        is_admin=True,
    )
    session.add(admin_user)
    session.commit()
    session.refresh(admin_user)

    # Get all security roles and assign them to admin
    all_roles = session.query(models.SecurityRole).all()
    for role in all_roles:
        user_role = models.UserSecurityRole(
            user_id=admin_user.id,
            role_id=role.id,
            granted_by=admin_user.id,
        )
        session.add(user_role)
    session.commit()

    # Load role cache for quick permission checking
    admin_user.load_role_cache(session)

    return admin_user
