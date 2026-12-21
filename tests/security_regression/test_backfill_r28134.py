# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Backfilled regression tests for ROADMAP 28.1 / 28.3 / 28.4 findings that
had no test failing on the old code (security regression suite, 28.7)."""

# pylint: disable=redefined-outer-name

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, update
from sqlalchemy.orm import sessionmaker

from backend.api import host_registration
from backend.persistence import models
from backend.persistence.db import Base
from backend.security import enrollment_guard

RAW_KEY = "golden-image-key-0123456789abcdef"  # nosec B105  # a test value


@pytest.fixture
def engine(tmp_path):
    """A file database, so two sessions use two real connections."""
    db_engine = create_engine(f"sqlite:///{tmp_path / 'keys.db'}")
    Base.metadata.create_all(bind=db_engine)
    enrollment_guard.reset_for_tests()
    yield db_engine
    enrollment_guard.reset_for_tests()
    db_engine.dispose()


def _make_key(engine, max_uses):
    with sessionmaker(bind=engine)() as session:
        session.add(
            models.RegistrationKey(name="golden", key=RAW_KEY, max_uses=max_uses)
        )
        session.commit()


def _use_count(engine):
    with sessionmaker(bind=engine)() as session:
        return session.query(models.RegistrationKey).one().use_count


def test_a_single_use_key_read_before_a_concurrent_use_is_refused(engine):
    """r284-registration-key-use-race: a registration that read the key
    (use_count 0 of 1) while another registration took its last use must
    not take the use again.  The old read-then-write accepted the stale row
    and enrolled a second host on a single-use key."""
    _make_key(engine, max_uses=1)
    first = sessionmaker(bind=engine)()
    try:
        stale = first.query(models.RegistrationKey).one()
        assert stale.use_count == 0  # what this registration saw
        with sessionmaker(bind=engine)() as second:
            second.execute(
                update(models.RegistrationKey).values(
                    use_count=models.RegistrationKey.use_count + 1
                )
            )
            second.commit()  # the concurrent registration took the last use
        with pytest.raises(HTTPException) as refused:
            host_registration._validate_registration_key(  # pylint: disable=protected-access
                first, RAW_KEY
            )
        assert refused.value.status_code == 403
        first.commit()
    finally:
        first.close()
    assert _use_count(engine) == 1


def test_a_key_with_its_use_left_is_taken_once(engine):
    """r284-registration-key-use-race: the positive control."""
    _make_key(engine, max_uses=1)
    with sessionmaker(bind=engine)() as session:
        key = host_registration._validate_registration_key(  # pylint: disable=protected-access
            session, RAW_KEY
        )
        assert key is not None
        session.commit()
    assert _use_count(engine) == 1
