# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""One agent connection's read pacing (ROADMAP 28.5): a flood is slowed,
a normal burst is not, and nothing is dropped."""

import asyncio

from backend.websocket import inbound_throttle as it


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _throttle(clock, messages=10.0, burst=20.0, byte_rate=1000.0, byte_burst=5000.0):
    return it.InboundThrottle((messages, burst, byte_rate, byte_burst), clock=clock)


def test_a_burst_within_the_limits_never_waits():
    clock = Clock()
    throttle = _throttle(clock)
    assert all(throttle.delay_after(10) == 0 for _ in range(20))


def test_a_flood_of_small_messages_is_slowed_at_the_message_rate():
    clock = Clock()
    throttle = _throttle(clock)
    for _ in range(20):
        throttle.delay_after(1)
    assert abs(throttle.delay_after(1) - 0.1) < 1e-9  # one message at 10/s
    assert abs(throttle.delay_after(1) - 0.2) < 1e-9
    clock.now += 0.2  # the reader waited: the debt is paid
    assert throttle.delay_after(1) > 0  # still at the rate, not past it


def test_large_frames_are_slowed_at_the_byte_rate():
    clock = Clock()
    throttle = _throttle(clock)
    assert throttle.delay_after(5000) == 0  # the burst
    assert abs(throttle.delay_after(1000) - 1.0) < 1e-9  # 1000 bytes at 1000/s


def test_one_frame_bigger_than_the_burst_costs_at_most_the_burst():
    clock = Clock()
    throttle = _throttle(clock)
    throttle.delay_after(5000)  # bucket empty
    # A 1 GB frame is charged the burst (5000 bytes), not 10**9: 5 s at 1000/s.
    assert abs(throttle.delay_after(10**9) - 5.0) < 1e-9


def test_the_wait_is_capped():
    clock = Clock()
    throttle = _throttle(clock, messages=0.001, burst=1.0)
    throttle.delay_after(1)
    assert throttle.delay_after(1) == it.MAX_WAIT_SECONDS


def test_the_buckets_refill_with_time():
    clock = Clock()
    throttle = _throttle(clock)
    for _ in range(20):
        throttle.delay_after(1)
    clock.now += 2.0  # 20 messages' worth at 10/s
    assert all(throttle.delay_after(1) == 0 for _ in range(20))


def test_pace_sleeps_and_warns_once(monkeypatch, caplog):
    clock = Clock()
    throttle = _throttle(clock)
    slept = []

    async def fake_sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr(it.asyncio, "sleep", fake_sleep)
    for _ in range(20):
        asyncio.run(throttle.pace(1))
    asyncio.run(throttle.pace(1))
    asyncio.run(throttle.pace(1))
    assert len(slept) == 2 and throttle.waited_seconds > 0
    warnings = [r for r in caplog.records if "inbound limits" in r.getMessage()]
    assert len(warnings) <= 1


def test_limits_come_from_the_config_with_safe_defaults(monkeypatch):
    from backend.config import config

    monkeypatch.setattr(
        config,
        "get_config",
        lambda: {
            "security": {
                "agent_connection_limits": {
                    "inbound_messages_per_second": 5,
                    "inbound_message_burst": "not a number",
                    "inbound_bytes_per_second": -1,
                }
            }
        },
    )
    assert it.limits() == (
        5.0,
        it.DEFAULT_MESSAGE_BURST,
        it.DEFAULT_BYTES_PER_SECOND,
        it.DEFAULT_BYTES_BURST,
    )


def test_the_receive_loop_paces_each_frame():
    """The agent socket loop reads, handles, then paces before the next read."""
    from pathlib import Path

    source = Path("backend/api/agent.py").read_text(encoding="utf-8")
    loop = source[source.index("async def _agent_message_loop") :]
    loop = loop[: loop.index("@router.websocket")]
    assert "inbound_throttle.for_connection(" in loop
    assert "await throttle.pace(len(data))" in loop


def test_admit_takes_the_cost_or_nothing():
    """The poll transport cannot wait: a request over the limits is refused
    whole, costs nothing, and says when to come back."""
    clock = Clock()
    throttle = _throttle(clock, messages=10.0, burst=20.0)
    assert throttle.admit(15, 100) == 0
    wait = throttle.admit(10, 100)
    assert wait == 0.5  # 5 tokens left, 10 needed, 10 a second
    assert throttle.admit(5, 100) == 0  # the refusal took nothing
    clock.now += 1.0
    assert throttle.admit(10, 100) == 0


def test_one_throttle_per_polling_host_and_the_table_is_bounded(monkeypatch):
    monkeypatch.setattr(it, "MAX_POLLING_HOSTS", 3)
    monkeypatch.setattr(it, "_POLLING", it.OrderedDict())
    first = it.for_polling_host("a")
    assert it.for_polling_host("a") is first
    for name in ("b", "c", "d"):
        it.for_polling_host(name)
    assert list(it._POLLING) == ["b", "c", "d"]  # pylint: disable=protected-access
