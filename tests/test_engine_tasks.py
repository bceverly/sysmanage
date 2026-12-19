# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Engine background loops follow a live swap (startup.engine_tasks): the
old build's loop is stopped and awaited before the new build's starts, and
the lifespan's task dict holds the running one."""

import asyncio

import pytest

from backend.startup import engine_tasks


@pytest.fixture(autouse=True)
def _fresh():
    engine_tasks.reset()
    yield
    engine_tasks.reset()


def test_restart_stops_the_old_loop_before_starting_the_new():
    events = []

    async def run():
        build = {"n": 1}

        def starter():
            number = build["n"]

            async def loop():
                events.append(f"start {number}")
                try:
                    await asyncio.sleep(3600)
                finally:
                    events.append(f"stop {number}")

            return asyncio.create_task(loop())

        tasks = {}
        first = engine_tasks.start("eng", "eng_loop", starter, tasks)
        await asyncio.sleep(0)
        build["n"] = 2
        assert await engine_tasks.restart("eng") == 1
        await asyncio.sleep(0)
        second = tasks["eng_loop"]
        assert first.cancelled() and second is not first and not second.done()
        second.cancel()
        await asyncio.gather(second, return_exceptions=True)

    asyncio.run(run())
    assert events[:3] == ["start 1", "stop 1", "start 2"]


def test_an_engine_without_the_task_starts_nothing():
    async def run():
        engine_tasks.start("eng", "k", lambda: None, {})
        return await engine_tasks.restart("eng")

    assert asyncio.run(run()) == 0


def test_a_failing_starter_does_not_stop_the_others():
    async def run():
        tasks = {}
        calls = {"n": 0}

        def bad():
            calls["n"] += 1
            if calls["n"] > 1:
                raise RuntimeError("new build broke")
            return None

        async def idle():
            await asyncio.sleep(3600)

        engine_tasks.start("eng", "bad", bad, tasks)
        engine_tasks.start("eng", "good", lambda: asyncio.create_task(idle()), tasks)
        started = await engine_tasks.restart("eng")
        tasks["good"].cancel()
        await asyncio.gather(tasks["good"], return_exceptions=True)
        return started

    assert asyncio.run(run()) == 1


def test_registered_and_on_swap():
    async def run():
        engine_tasks.start("eng", "a", lambda: None)
        await engine_tasks.on_swap("eng", None, None)
        return engine_tasks.registered("eng"), engine_tasks.registered("other")

    assert asyncio.run(run()) == (["a"], [])
