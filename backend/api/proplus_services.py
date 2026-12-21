# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Shared OSS services handed to the licensed engines (Phase 21.1 S6).

WHY A BUNDLE RATHER THAN ANOTHER PARAMETER
-------------------------------------------
Every engine router factory takes a fixed dependency list --
``db_dependency, auth_dependency, feature_gate, module_gate, models,
http_exception, status_codes, logger`` -- eight positional concerns already.
Adding a ninth for ``host_facts`` would work exactly once: the next shared
service means editing every engine signature again, version-bumping each one
and republishing every bundle.

So this is ONE parameter that can grow. An engine reads what it needs off it
by name and ignores the rest.

WHAT IT IS NOT
--------------
Not a grab-bag, and not a way for an engine to reach arbitrary server
internals. Each attribute is a deliberate, documented service with a stable
shape, and the call site stays explicit -- ``services.host_facts.answerable(
host, "mounts")`` still says plainly what the engine depends on. A bundle
whose contents nobody can enumerate is worse than the eight parameters it
replaced.

VERSIONING
----------
``version`` lets an engine state what it needs rather than discover a missing
attribute at request time. Bump it when an attribute is REMOVED or changes
shape; adding a new one is backward-compatible and does not.

COMPATIBILITY -- the part that matters operationally
-----------------------------------------------------
Engines are prebuilt binaries pulled from the license server, and the mount
sites call their factories with KEYWORD arguments. Passing ``services=`` to an
engine compiled before this existed raises ``TypeError: got an unexpected
keyword argument``, which would break every engine on an install that has not
republished -- the "stale runtime engine" failure that has bitten this project
before. ``proplus_routes_mounts`` therefore passes it only to factories whose
signature accepts it, and logs the ones that do not.
"""

from dataclasses import dataclass
from types import ModuleType
from typing import Optional

from backend.services import automation_records as _automation_records
from backend.services import automation_secrets as _automation_secrets
from backend.services import fleet_rate_hold as _fleet_hold
from backend.services import host_facts as _host_facts
from backend.services import openbao_health as _openbao_health
from backend.services import script_run_approvals as _script_approvals

# Bump on a REMOVAL or a shape change, never on an addition.
SERVICES_VERSION = 1


@dataclass(frozen=True)
class ProPlusServices:
    """Server-side services a licensed engine may use.

    Frozen: an engine must not be able to swap a service out from under the
    server, and a shared mutable object passed to twenty-two mount sites is a
    debugging problem waiting to happen.
    """

    version: int

    # Phase 21.1 S6. What a host CAN answer, four-valued -- served /
    # not_applicable / unsupported / unknown. The reason every consumer needs
    # it is the same: reporting a finding built on a table the host cannot
    # serve is a confident wrong answer, and reporting nothing is
    # indistinguishable from "measured, found none".
    #
    # UNKNOWN means PROCEED AS BEFORE: a pre-21.1 agent has not denied
    # anything, and an engine that treats unknown as uncovered switches itself
    # off for every host that has not upgraded yet.
    host_facts: ModuleType

    # ROADMAP 28.5, four-eyes for fleet-wide power.  An engine route about to
    # send something to many hosts calls ``fleet_hold.hold_whole_request(
    # hosts)`` BEFORE it commits anything: when the tenant's four-eyes setting
    # would hold a request aimed at that many hosts, it raises (a
    # BaseException, so a broad ``except Exception`` does not swallow it), the
    # request is stored for a second approver, and approving it replays the
    # same request as the approver.  An engine built before this member
    # existed simply does not hold (optional: getattr with a default).
    fleet_hold: Optional[ModuleType] = None

    # ROADMAP 28.5 (Bryan, 2026-12-18).  The automation engine's script-run
    # approvals, kept in the database (``script_run_approval``) rather than
    # in each worker's memory: every worker sees the same approvals, they
    # survive a restart, and ``decide`` locks the row so two approvers
    # cannot both decide one.  An engine built before this member existed
    # keeps them in memory (optional: getattr with a default).
    script_approvals: Optional[ModuleType] = None

    # ROADMAP 28.5 (Bryan, 2026-12-21).  The automation engine's scripts,
    # their versions, runs and schedules in the database (every worker sees
    # the same state; the schedule loop on the leader sees every schedule),
    # and where a secret parameter's value is kept instead: OpenBAO, never
    # the database in clear.  An engine built before these members existed
    # keeps everything in memory (optional: getattr with a default).
    automation_records: Optional[ModuleType] = None
    automation_secrets: Optional[ModuleType] = None

    # ROADMAP 28.5 (Bryan, 2026-12-21).  Whether OpenBAO, the secret store,
    # is usable: ``secret_store.status()`` -> {"configured", "reachable",
    # "sealed"}, probed at most twice a minute for the whole server.  The
    # alerting engine's "secret store unavailable" condition reads it.  An
    # engine built before this member existed simply has no such condition
    # (optional: getattr with a default).
    secret_store: Optional[ModuleType] = None


def build_services() -> ProPlusServices:
    """The bundle handed to every engine that accepts one."""
    return ProPlusServices(
        version=SERVICES_VERSION,
        host_facts=_host_facts,
        fleet_hold=_fleet_hold,
        script_approvals=_script_approvals,
        automation_records=_automation_records,
        automation_secrets=_automation_secrets,
        secret_store=_openbao_health,
    )
