# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Pytest plugin (pytest.ini ``-p``): every test's engine version floor lives
in its own temporary directory.

Loader tests run the real ``ModuleLoader`` with the configured modules path;
without this the first run wrote ``.engine-floor.json`` into the developer's
real ``/var/lib/sysmanage/modules`` (2026-12-20), where it would refuse their
own engines.  Refusals' audit entries are captured, not written.  Loaded for both test trees (tests/ and backend/tests/) because
tests/conftest.py is at the file-length cap.
"""

import hashlib
import os

import pytest


@pytest.fixture(autouse=True)
def _engine_floor_in_tmp(tmp_path, monkeypatch):
    from backend.licensing import engine_floor  # noqa: PLC0415

    floors = tmp_path / "engine-floors"

    def _path(modules_path: str) -> str:
        name = hashlib.sha256(os.path.abspath(modules_path).encode()).hexdigest()
        return str(floors / f"{name[:16]}.json")

    monkeypatch.setattr(engine_floor, "_path", _path)
    monkeypatch.setattr(engine_floor, "_REPORTED", set())
    # Nor may a refusal's audit entry reach whatever database the developer's
    # config names: recorded here for the tests that check it.
    audits = []
    monkeypatch.setattr(engine_floor, "_audit", lambda *args: audits.append(args))
    monkeypatch.setattr(engine_floor, "TEST_AUDITS", audits, raising=False)
    yield
