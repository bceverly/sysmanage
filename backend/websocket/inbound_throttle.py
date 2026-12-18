# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""How fast one agent's connection is read (ROADMAP 28.5).

WHY
---
Every frame an agent sends is parsed and handled with its own database
session.  Nothing bounded how many: a compromised agent could send small
messages as fast as its link allowed, or 100 MB ones back to back (the
WebSocket's size cap), and keep the server busy for every other host.

HOW
---
Two token buckets per connection, one counting messages and one counting
bytes.  When either is empty the server waits before reading the NEXT frame.
Nothing is dropped and nothing is refused: a legitimate burst (the initial
report after a connect, a reconnect replaying queued messages) is far below
the burst sizes, and an agent past them simply finds its socket read more
slowly -- TCP backpressure slows that one sender and no one else.

The HTTP poll transport cannot hold a request open to slow a sender, so a
poll over the limits is answered 429 with Retry-After instead; the agent
keeps its messages (it marks them delivered only on a 200) and sends them
again after its backoff.

Configured in ``security.agent_connection_limits``:
``inbound_messages_per_second``, ``inbound_message_burst``,
``inbound_bytes_per_second``, ``inbound_bytes_burst``.
"""

import asyncio
import threading
import time
from collections import OrderedDict

from backend.utils.verbosity_logger import get_logger

logger = get_logger(__name__)

DEFAULT_MESSAGES_PER_SECOND = 50.0
DEFAULT_MESSAGE_BURST = 2000.0
DEFAULT_BYTES_PER_SECOND = 10.0 * 1024 * 1024
# Above the WebSocket's 100 MB message cap, so one full software inventory
# never waits.
DEFAULT_BYTES_BURST = 256.0 * 1024 * 1024
MAX_WAIT_SECONDS = 60.0
WARN_EVERY_SECONDS = 300.0


class _Bucket:
    """A token bucket: ``rate`` tokens a second, holding at most ``burst``."""

    def __init__(self, rate: float, burst: float, now: float):
        self.rate = max(0.001, float(rate))
        self.burst = max(1.0, float(burst))
        self.tokens = self.burst
        self.at = now

    def take(self, amount: float, now: float) -> float:
        """Take ``amount``; return how long until the bucket is back to zero
        debt (0 = no wait).  A cost above the burst is capped at the burst,
        so one frame can never wait longer than an empty bucket takes."""
        self.tokens = min(self.burst, self.tokens + (now - self.at) * self.rate)
        self.at = now
        self.tokens -= min(float(amount), self.burst)
        if self.tokens >= 0:
            return 0.0
        return -self.tokens / self.rate

    def shortfall(self, amount: float, now: float) -> float:
        """Seconds until ``amount`` is available, taking nothing (0 = now)."""
        tokens = min(self.burst, self.tokens + (now - self.at) * self.rate)
        missing = min(float(amount), self.burst) - tokens
        return missing / self.rate if missing > 0 else 0.0


class InboundThrottle:
    """One connection's read pacing."""

    def __init__(self, limits: tuple, clock=time.monotonic, label: str = ""):
        messages, message_burst, byte_rate, byte_burst = limits
        self._clock = clock
        now = clock()
        self._messages = _Bucket(messages, message_burst, now)
        self._bytes = _Bucket(byte_rate, byte_burst, now)
        self._label = label
        self._warned_at = None
        self.waited_seconds = 0.0  # observability

    def delay_after(self, frame_bytes: int) -> float:
        """Account one received frame; return the seconds to wait before
        reading the next one."""
        now = self._clock()
        wait = max(
            self._messages.take(1, now), self._bytes.take(max(0, frame_bytes), now)
        )
        return min(wait, MAX_WAIT_SECONDS)

    def admit(self, messages: int, request_bytes: int) -> float:
        """For a transport that cannot wait (the HTTP poll): take the cost
        of one request and return 0, or take nothing and return the seconds
        to wait before asking again."""
        now = self._clock()
        wait = max(
            self._messages.shortfall(messages, now),
            self._bytes.shortfall(max(0, request_bytes), now),
        )
        if wait > 0:
            self._warn(wait)
            return min(wait, MAX_WAIT_SECONDS)
        self._messages.take(messages, now)
        self._bytes.take(max(0, request_bytes), now)
        return 0.0

    async def pace(self, frame_bytes: int) -> float:
        """Wait as long as this frame's cost requires; returns the wait."""
        wait = self.delay_after(frame_bytes)
        if wait > 0:
            self.waited_seconds += wait
            self._warn(wait)
            await asyncio.sleep(wait)
        return wait

    def _warn(self, wait: float) -> None:
        now = self._clock()
        if self._warned_at is not None and now - self._warned_at < WARN_EVERY_SECONDS:
            return
        self._warned_at = now
        logger.warning(
            "Agent connection %s is sending faster than its inbound limits; "
            "pacing it by %.2f s (no message is dropped)",
            self._label or "?",
            wait,
        )


def _number(raw: dict, key: str, default: float) -> float:
    try:
        value = float(raw.get(key, default))
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def limits() -> tuple:
    """(messages/s, message burst, bytes/s, byte burst) from sysmanage.yaml."""
    from backend.config import config  # pylint: disable=import-outside-toplevel

    raw = (config.get_config().get("security") or {}).get("agent_connection_limits")
    raw = raw if isinstance(raw, dict) else {}
    return (
        _number(raw, "inbound_messages_per_second", DEFAULT_MESSAGES_PER_SECOND),
        _number(raw, "inbound_message_burst", DEFAULT_MESSAGE_BURST),
        _number(raw, "inbound_bytes_per_second", DEFAULT_BYTES_PER_SECOND),
        _number(raw, "inbound_bytes_burst", DEFAULT_BYTES_BURST),
    )


def for_connection(label: str = "") -> InboundThrottle:
    """A fresh throttle for one agent connection."""
    return InboundThrottle(limits(), label=label)


# Polling hosts have no connection to hang a throttle on: theirs lives here,
# per host, for as long as the host keeps polling.  Bounded so a stream of
# host ids cannot grow it without end (the oldest is forgotten first).
MAX_POLLING_HOSTS = 100_000
_POLLING: "OrderedDict[str, InboundThrottle]" = OrderedDict()
_POLLING_LOCK = threading.Lock()


def for_polling_host(host_id: str) -> InboundThrottle:
    """The throttle shared by every poll of one host (this worker)."""
    with _POLLING_LOCK:
        throttle = _POLLING.pop(host_id, None)
        if throttle is None:
            throttle = InboundThrottle(limits(), label=f"poll:{host_id}")
        _POLLING[host_id] = throttle
        while len(_POLLING) > MAX_POLLING_HOSTS:
            _POLLING.popitem(last=False)
        return throttle
