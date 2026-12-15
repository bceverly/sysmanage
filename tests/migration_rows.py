# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Rows for migration tests that build a database at an OLD revision.

``session.add(models.User(...))`` names every column the model has today,
so it fails on a database migrated only to a revision before a later
column (q149userlang's ``preferred_language``) existed.  A Core insert names
only the values given plus the model's Python-side defaults, which every
revision since the table was created has.
"""

import uuid
from types import SimpleNamespace

from backend.persistence import models


def add_user(session, **values) -> SimpleNamespace:
    """Insert one ``user`` row with only ``values`` (and the model's
    defaults); returns the values, ``id`` included, for later references."""
    values.setdefault("id", uuid.uuid4())
    session.execute(models.User.__table__.insert().values(**values))
    return SimpleNamespace(**values)
