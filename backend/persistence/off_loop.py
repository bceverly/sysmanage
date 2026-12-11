# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Wait for a database connection off the event loop (ROADMAP 28.20).

Production, 2026-12-05: a minute after a restart the tenant's pool (5 + 10)
was in use by slow requests -- four manual vulnerability scans among them --
and an agent's heartbeat, handled on the event loop, asked that pool for a
connection.  A pooled checkout blocks its thread for up to
``database_pool.timeout`` (30 s), so the whole loop stopped: 63 s, then 22 s,
then 13 s with nothing running (backend/startup/loop_watchdog.py).  Requests
whose work was done could not even give their connections back, since that
runs on the loop too, so the pool stayed full and a scan got a 500.

The messages handled at once on the WebSocket (heartbeat, system_info, command
acks) still run their few short queries on the loop, but first take their
connection here, on a worker thread: when the pool is busy, only that agent's
message waits.
"""

import asyncio


async def take_connection(session) -> None:
    """Make ``session`` hold a connection, waiting for it on a worker thread.

    The session keeps the connection until its transaction ends (commit,
    rollback or close), so the handler's queries that follow do not touch the
    pool.  A pool that stays busy past its timeout raises here, as the query
    itself would have."""
    await asyncio.to_thread(session.connection)
