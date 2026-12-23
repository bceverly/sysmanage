# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Shared declarative base for the API-test ORM schema mirror.

The API test suite uses a hand-written, SQLite-compatible mirror of the
production ORM (see ``tests/api/conftest.py`` for the rationale).  The mirror
classes are split across ``_orm_mirror_a`` and ``_orm_mirror_b`` for file-size
reasons; they all register on the single ``TestBase`` defined here so that
string-based relationships resolve across both modules.
"""

from sqlalchemy.ext.declarative import declarative_base

TestBase = declarative_base()


# The roles migration q154sharedroles adds (role id suffix, name, group id
# suffix), seeded by conftest.py next to the other 28.5 roles so the test
# administrator holds them.
SHARED_STATE_ROLES = (
    ("b4", "Send Broadcast", "1"),
    ("b5", "Manage Agent Configuration", "1"),
    ("b6", "Manage Server Settings", "10"),
    ("b7", "Manage Repository Mirrors", "2"),
    ("b8", "Manage Package Profiles", "2"),
    ("b9", "Manage Report Templates", "6"),
    ("ba", "Manage Dynamic Secrets", "3"),
    # q158rolekeychain
    ("bb", "Manage Alerting", "7"),
    ("bc", "Manage Provisioning", "1"),
    # q164volowner
    ("bd", "Manage Volume Owner Passwords", "2"),
    # q178qbodies
    ("be", "View Queue Message Bodies", "7"),
)
