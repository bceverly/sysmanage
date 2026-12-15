# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""An engine's own error classes, for an ``except`` clause.

A Pro+ engine refuses bad input with an error class of its own
(``ComplianceError``, ``LifecycleServiceError``, ``MirrorConfigError``...)
whose message is written for the operator: that message may go into the
response.  Anything else an engine call raises (a library, the database, the
operating system) must not: the route logs it and answers with a fixed
message.  ``engine_errors`` gives the classes to pass through, or ``()`` --
which catches nothing -- when the engine has no such class.
"""

from typing import Any, Tuple


def engine_errors(engine: Any, *names: str) -> Tuple[type, ...]:
    """The named exception classes the engine module defines."""
    found = []
    for name in names:
        error_class = getattr(engine, name, None)
        if isinstance(error_class, type) and issubclass(error_class, Exception):
            found.append(error_class)
    return tuple(found)
