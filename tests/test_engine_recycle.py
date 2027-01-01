# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""When a worker asks to be replaced to free old engine builds
(engine_recycle), and the critical sections it never interrupts."""

import asyncio
import contextlib
import os
import threading
import time
from unittest.mock import patch

import pytest

from backend.licensing import engine_recycle, engine_settings, engine_swap
from backend.licensing.engine_swap import RetiredBuild
from backend.startup import critical_section


def _retired(rss_kb=1024, age=0.0):
    return RetiredBuild(
        code="eng",
        version="1",
        path="/x.so",
        rss_kb=rss_kb,
        retired_at=time.time() - age,
    )


@contextlib.contextmanager
def _config(**license_config):
    """sysmanage.yaml's ``license:`` section, with no value in the Settings
    database (the YAML is the fallback since 2026-12-26: engine_settings)."""
    with patch.object(
        engine_settings, "get_config", return_value={"license": license_config}
    ), patch.object(
        engine_settings.settings_service, "_get_cached_settings_bag", return_value=None
    ):
        yield


class TestRecycleDue:
    def test_nothing_retired(self):
        with patch.object(engine_swap, "retired_builds", return_value=[]):
            assert engine_recycle.recycle_due() == (False, "")

    def test_memory_limit(self):
        with patch.object(
            engine_swap, "retired_builds", return_value=[_retired(40 * 1024)] * 2
        ), _config():
            due, why = engine_recycle.recycle_due()
        assert due and "80 MiB" in why

    def test_under_the_limits(self):
        with patch.object(
            engine_swap, "retired_builds", return_value=[_retired(2048, age=60)]
        ), _config():
            assert engine_recycle.recycle_due()[0] is False

    def test_age_limit(self):
        with patch.object(
            engine_swap, "retired_builds", return_value=[_retired(10, age=7200)]
        ), _config(engine_recycle_hours=1):
            due, why = engine_recycle.recycle_due()
        assert due and "h old" in why

    def test_bad_setting_uses_the_default(self):
        with _config(engine_recycle_mb="lots"):
            assert (
                engine_recycle._setting(  # pylint: disable=protected-access
                    "engine_recycle_mb", 64.0
                )
                == 64.0
            )


class TestQuietMoment:
    def test_returns_after_quiet_samples(self):
        with patch.object(engine_recycle, "_quiet", return_value=True):
            asyncio.run(engine_recycle.wait_for_quiet_moment(max_wait=60, sample=0))

    def test_busy_requests_wait_until_the_deadline(self):
        with patch.object(engine_recycle, "_quiet", return_value=False):
            start = time.monotonic()
            asyncio.run(
                engine_recycle.wait_for_quiet_moment(max_wait=0.05, sample=0.01)
            )
        assert time.monotonic() - start >= 0.05

    def test_a_critical_section_holds_past_the_deadline(self):
        released = threading.Event()

        def hold():
            with critical_section.critical():
                released.wait(5)

        worker = threading.Thread(target=hold)
        worker.start()
        try:
            time.sleep(0.02)

            async def run():
                waiter = asyncio.create_task(
                    engine_recycle.wait_for_quiet_moment(max_wait=0, sample=0.01)
                )
                await asyncio.sleep(0.1)
                still_waiting = not waiter.done()
                released.set()
                await asyncio.wait_for(waiter, 5)
                return still_waiting

            with patch.object(engine_recycle, "_quiet", return_value=False):
                assert asyncio.run(run()) is True
        finally:
            released.set()
            worker.join()

    def test_quiet_wait_setting(self):
        with _config(engine_recycle_quiet_minutes=2):
            assert engine_recycle.quiet_wait_seconds() == 120


class TestRequestFiles:
    def test_request_and_ready_files(self, tmp_path, monkeypatch):
        path = engine_recycle.request_recycle(str(tmp_path), "why")
        assert os.path.basename(path) == f"{os.getpid()}.recycle"
        with open(path, encoding="utf-8") as fh:
            assert fh.read() == "why"
        monkeypatch.setenv(engine_recycle.ENV_DIR, str(tmp_path))
        ready = engine_recycle.mark_ready()
        assert os.path.basename(ready) == f"{os.getpid()}.ready"

    def test_not_supervised(self, monkeypatch):
        monkeypatch.delenv(engine_recycle.ENV_DIR, raising=False)
        assert engine_recycle.mark_ready() is None

    def test_watch_asks_once_and_stops(self, tmp_path, monkeypatch):
        monkeypatch.setenv(engine_recycle.ENV_DIR, str(tmp_path))
        monkeypatch.setattr(engine_recycle, "CHECK_SECONDS", 0)

        async def quiet():
            return None

        with patch.object(
            engine_recycle, "recycle_due", return_value=(True, "test")
        ), patch.object(engine_recycle, "wait_for_quiet_moment", side_effect=quiet):
            asyncio.run(asyncio.wait_for(engine_recycle.watch(), 5))
        assert os.path.exists(tmp_path / f"{os.getpid()}.recycle")

    def test_watch_without_a_supervisor_only_warns(self, monkeypatch):
        monkeypatch.delenv(engine_recycle.ENV_DIR, raising=False)
        monkeypatch.setattr(engine_recycle, "CHECK_SECONDS", 0)
        checks = {"n": 0}

        def due():
            checks["n"] += 1
            if checks["n"] > 3:
                raise asyncio.CancelledError
            return True, "test"

        with patch.object(engine_recycle, "recycle_due", side_effect=due):
            with pytest.raises(asyncio.CancelledError):
                asyncio.run(engine_recycle.watch())
        assert checks["n"] == 4


class TestCriticalSection:
    def test_nesting_counts(self):
        assert not critical_section.busy()
        with critical_section.critical():
            with critical_section.critical():
                assert critical_section.busy()
            assert critical_section.busy()
        assert not critical_section.busy()

    def test_released_on_error(self):
        with pytest.raises(ValueError):
            with critical_section.critical():
                raise ValueError
        assert not critical_section.busy()

    def test_a_tick_pass_runs_inside_a_critical_section(self):
        from backend.startup import (
            tick_runner,
        )  # pylint: disable=import-outside-toplevel

        seen = []

        async def run():
            async def tick():
                seen.append(critical_section.busy())
                raise asyncio.CancelledError

            await tick_runner.run_periodic("test tick", tick, 0, 0)

        # The tick runner is cancelled on purpose to end the test.
        with contextlib.suppress(asyncio.CancelledError):
            asyncio.run(run())
        assert seen == [True]
