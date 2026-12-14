# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A typed "this host's platform cannot do that" refusal -- ROADMAP 28.16.

Every plan-based feature (firewall, OpenTelemetry, Graylog, ...) rides
``apply_deployment_plan``, which every agent advertises, so the capability
report cannot say "no firewall roles on macOS".  The refusal has to come
from the plan builder.  Before this, a builder with nothing to emit
returned an empty plan, the endpoint queued it, and the operator saw
"success" for a change that never happened (G6), or a misleading
"engine not loaded" 503 (G8).

A builder raises :class:`PlatformRefusal`; the exception handler in
``backend/startup/exception_handlers.py`` answers 409 with::

    {"detail": "<translated sentence>", "reason": "<code>", "platform": "<OS>"}

``reason`` is a stable code the UI can key a label or a disabled-button
tooltip on; ``detail`` is already translated for the request language.
"""

from typing import Any, Dict, Optional

from fastapi import HTTPException

# Reason codes.  Stable: the frontend translates them.
REASON_UNSUPPORTED_PLATFORM = "unsupported_platform"
REASON_PER_APPLICATION_FIREWALL = "per_application_firewall"
REASON_MECHANISM_UNSUPPORTED = "mechanism_unsupported"
REASON_SIDECAR_REQUIRED = "sidecar_required"
REASON_EMPTY_PLAN = "empty_plan"


class PlatformRefusal(HTTPException):
    """The host's platform cannot carry out the requested change.

    An ``HTTPException`` (409) on purpose: every endpoint's existing
    ``except HTTPException: raise`` passes it through instead of turning it
    into a 500, and without the dedicated handler it is still a 409 with the
    translated detail.  The handler adds ``reason`` and ``platform``.
    """

    def __init__(self, reason: str, detail: str, platform: Optional[str] = None):
        super().__init__(status_code=409, detail=detail)
        self.reason = reason
        self.detail = detail
        self.platform = platform

    def to_dict(self) -> Dict[str, Any]:
        """The JSON body of the 409."""
        return {
            "detail": self.detail,
            "reason": self.reason,
            "platform": self.platform,
        }


def plan_is_empty(plan: Any) -> bool:
    """True when a deployment plan would do nothing on the host.

    A plan with no packages, files, commands, service actions or packages
    to remove is a no-op: queueing it and answering "success" is the G6 bug.
    """
    if not isinstance(plan, dict):
        return True
    return not any(
        plan.get(key)
        for key in (
            "packages",
            "files",
            "commands",
            "service_actions",
            "packages_to_remove",
        )
    )
