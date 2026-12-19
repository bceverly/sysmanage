# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Work a worker must not be retired in the middle of.

``engine_recycle`` replaces a worker that maps old engine builds.  The
replacement stops the old worker gracefully, which cancels its background
tasks -- and on the leader that includes every server-wide tick.  A tick's
pass (``tick_runner.run_periodic``) runs inside ``critical()``, and the
recycler waits until ``busy()`` is False, so a pass is never cut short by a
recycle.  A thread-safe counter: passes run on worker threads.
"""

import threading
from contextlib import contextmanager

_lock = threading.Lock()
_count = [0]


@contextmanager
def critical():
    """Mark the enclosed work as not to be interrupted by a recycle."""
    with _lock:
        _count[0] += 1
    try:
        yield
    finally:
        with _lock:
            _count[0] -= 1


def busy() -> bool:
    """Whether any critical work is running in this process now."""
    with _lock:
        return _count[0] > 0
