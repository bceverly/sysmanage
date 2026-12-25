# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Ingest and query agent capability advertisements -- ROADMAP Phase 19.

WHERE "LIMITED" COMES FROM
--------------------------
Not from a baseline list kept on the server.  The obvious design -- hold the
full capability set here and flag anything smaller -- needs a constant that
mirrors the agent's taxonomy across two repositories, and that drifts the
first time the agent gains a capability the server has not heard of: every
up-to-date host would be flagged limited by a stale server.

The agent already knows what it is missing.  It derives its report from its own
command-handler map against its own taxonomy, so ``unavailable`` and
``partial`` are exactly "what this build cannot do relative to a full one".
A host is limited when either is non-empty.  No server-side baseline, nothing
to keep in sync, and a newer agent advertising capabilities this server has
never seen is simply not limited -- which is correct.

WHY UNKNOWN IS NOT LIMITED
--------------------------
``agent_capabilities IS NULL`` means the host never told us: an older agent, or
one whose report could not be built.  That is a THIRD state, not a synonym for
limited.  Flagging it limited would light up every pre-upgrade host in the
fleet, and -- worse -- gating dispatch on it would break working hosts.  Unknown
hosts are therefore never flagged and never gated.
"""

import json
import logging
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from backend.i18n import _
from backend.utils.log_sanitize import scrub

logger = logging.getLogger(__name__)

# Bumping this is the server's opt-in to a NEW report shape.  A report claiming
# a shape we do not implement is rejected rather than half-read: a partially
# understood capability set is indistinguishable from a limited agent, and
# would silently gate commands the host can actually run.
MAX_SUPPORTED_SCHEMA_VERSION = 1


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _str_list(value):
    if not isinstance(value, list):
        return []
    return sorted({str(v) for v in value if isinstance(v, (str, int))})


def _str_map(value):
    if not isinstance(value, dict):
        return {}
    return {str(k): v for k, v in sorted(value.items())}


def _columns(value):
    if not isinstance(value, dict):
        return None
    return {
        str(table): sorted({str(c) for c in cols if isinstance(c, str)})
        for table, cols in sorted(value.items())
        if isinstance(cols, list)
    }


def _facts(value):
    """Phase 21.1 fact coverage, or ``None`` when the agent sent none.

    ``None`` rather than ``{}`` on purpose, and it is the same distinction
    this whole slice is about: an agent that never advertised coverage has
    not told us it serves nothing, it has told us NOTHING.  Collapsing the
    two would let a pre-21.1 agent read as "serves no fact tables", which
    a consumer would then render as an empty result -- and an empty result
    is indistinguishable from "measured, found none".
    """
    if not isinstance(value, dict):
        return None
    version = value.get("contract_version")
    if not isinstance(version, int) or version < 1:
        logger.warning("agent fact coverage has no usable contract_version")
        return None
    out = {
        "contract_version": version,
        "served": _str_map(value.get("served")),
        "unsupported": _str_map(value.get("unsupported")),
        "not_applicable": _str_map(value.get("not_applicable")),
    }
    # 21.2 S1: the columns each served table's provider FILLS. Kept only
    # when sent -- an absent key must stay absent, because
    # ``host_facts.advertised_columns`` reads "never advertised" as a gap.
    # It was dropped here until 2026-09-26, so every contract-v3 agent
    # read as ``columns_not_advertised`` and every fact rule was blind.
    columns = _columns(value.get("columns"))
    if columns is not None:
        out["columns"] = columns
    return out


def normalize_report(report: Any) -> Optional[Dict[str, Any]]:
    """Validate an advertisement and reduce it to the fields we store.

    Returns ``None`` when the report is unusable -- malformed, or a schema
    version this server does not implement.  Unknown KEYS inside a supported
    version are dropped rather than rejected, so a newer agent can add fields
    without breaking ingestion here (the same contract federation uses for a
    site's ``capabilities`` metadata).
    """
    if not isinstance(report, dict):
        return None

    version = report.get("schema_version")
    if not isinstance(version, int) or version < 1:
        logger.warning("agent capability report has no usable schema_version")
        return None
    if version > MAX_SUPPORTED_SCHEMA_VERSION:
        # Loud: this is a deployment problem (agent newer than server), and
        # silently ignoring it would present the host as unknown-capability
        # forever with no clue why.
        logger.warning(
            "agent advertises capability schema v%s but this server implements "
            "v%s -- ignoring the report; upgrade the server to consume it",
            # Scrubbed because it came out of the agent's report: the isinstance
            # guard above already proves it is an int, but the rule is "every
            # value off the wire goes through scrub" and an exception to that
            # rule is what makes the next one easy to miss.
            scrub(version),
            MAX_SUPPORTED_SCHEMA_VERSION,
        )
        return None

    commands = _str_list(report.get("commands"))
    if not commands:
        # A report with no routable commands is not a limited agent, it is a
        # broken report -- an agent that can run nothing could not have sent it.
        logger.warning("agent capability report lists no commands; ignoring")
        return None

    normalized = {
        "schema_version": version,
        "capabilities": _str_list(report.get("capabilities")),
        "commands": commands,
        "unavailable": _str_map(report.get("unavailable")),
        "partial": _str_map(report.get("partial")),
        # Groups this host's OS cannot host at all (bhyve on Linux, Ubuntu Pro
        # off Ubuntu).  Stored and displayed, but NOT part of the limited rule
        # below: an agent is not degraded for lacking a facility its operating
        # system does not have.  Absent from pre-Phase-19 agents, hence {}.
        "not_applicable": _str_map(report.get("not_applicable")),
        # Phase 21.1: which fact tables this host serves and by which provider.
        # NOT consulted by the limited rule -- an agent whose fact providers
        # have not shipped yet is not a degraded agent.
        "facts": _facts(report.get("facts")),
    }
    # ROADMAP 28.16: how the agent reaches root.  Additive like ``facts``:
    # kept only when sent, so an older agent stays "unknown" rather than
    # reading as unprivileged.  NOT part of the limited rule either -- the
    # commands an unprivileged agent cannot run are already in
    # ``unavailable`` / ``partial`` (reason ``not_privileged``).
    privilege = _privilege(report.get("privilege"))
    if privilege is not None:
        normalized["privilege"] = privilege
    # ROADMAP 28.16 (G24): the release upgrade the host runs, in the shared
    # vocabulary (services/release_upgrade_methods).  Additive, and outside
    # the limited rule like ``privilege``.
    # pylint: disable-next=import-outside-toplevel
    from backend.services.release_upgrade_methods import normalize_section

    release_upgrade = normalize_section(report.get("release_upgrade"))
    if release_upgrade is not None:
        normalized["release_upgrade"] = release_upgrade
    # ROADMAP 28.17: on a Mac, whether the agent's interpreter has Full Disk
    # Access (a read-only probe).  Additive and outside the limited rule.
    access = _full_disk_access(report.get("full_disk_access"))
    if access is not None:
        normalized["full_disk_access"] = access
    return normalized


# The states the agent's probe reports (core/full_disk_access.py).
FULL_DISK_ACCESS_STATES = frozenset({"granted", "denied", "unknown"})


def _full_disk_access(value) -> Optional[Dict[str, Any]]:
    """The agent's ``full_disk_access`` block, or ``None`` when absent or
    unreadable (never guessed: an older agent stays "not reported")."""
    if not isinstance(value, dict):
        return None
    state = value.get("state")
    if not isinstance(state, str) or state not in FULL_DISK_ACCESS_STATES:
        return None
    out: Dict[str, Any] = {"state": state}
    program = value.get("program")
    if (
        isinstance(program, str)
        and program.startswith("/")
        and len(program) <= 512
        and program.isprintable()
    ):
        out["program"] = program
    return out


# The modes the agent's privilege layer reports (core/agent_privileges.py).
PRIVILEGE_MODES = frozenset({"root", "sudo", "none"})


def _privilege(value) -> Optional[Dict[str, Any]]:
    """The agent's ``privilege`` block, reduced to what the UI shows, or
    ``None`` when absent or unreadable (never guessed)."""
    if not isinstance(value, dict):
        return None
    mode = value.get("mode")
    # isinstance first: a list or dict is unhashable and would raise here.
    if not isinstance(mode, str) or mode not in PRIVILEGE_MODES:
        return None
    out: Dict[str, Any] = {"mode": mode, "root": bool(value.get("root"))}
    escalation = value.get("escalation")
    if isinstance(escalation, str) and escalation:
        out["escalation"] = escalation[:32]
    return out


# Unavailable for a reason the operator closes by installing a tool on the
# host (ansible-core for config_management, ClamAV, libvirt...).  The agent
# has the capability; the host simply has not opted in.  Flagging every host
# without Ansible as "limited" (Bryan, 2026-10-19) made the flag meaningless --
# "limited" now means the AGENT lacks something (no handler, excluded from
# this build), which an operator cannot fix on the host.
# ``tool_outdated``: the tool is installed but older than this agent needs
# (restate without the 2.0 job interface, Phase 24) -- also the host's to fix.
# ``turned_off_on_host``: the host owner switched the feature off in the
# agent's own configuration file (config_management.enabled, ROADMAP 28.2).
OPTIONAL_REASONS = frozenset({"missing_tool", "tool_outdated", "turned_off_on_host"})


def is_limited(report: Dict[str, Any]) -> bool:
    """The "limited" rule, in one place: an unavailable group whose reason is
    not an optional tool, or any partially supported group."""
    unavailable = report.get("unavailable") or {}
    return bool(report.get("partial")) or any(
        reason not in OPTIONAL_REASONS for reason in unavailable.values()
    )


def limited_flag(host) -> Optional[bool]:
    """Three-valued 'is this agent limited?' for API responses.

    ``True`` limited, ``False`` full, ``None`` NEVER ADVERTISED.  The third is
    the one that needs saying out loud: ``bool(host.agent_capabilities_limited)``
    collapses a NULL column to ``False``, which presents every agent that has
    not upgraded as full-capability -- a claim the server cannot make.  That bug
    was written and caught during Phase 19; this exists so the conversion has
    ONE definition rather than a copy in each serializer.
    """
    if not getattr(host, "agent_capabilities", None):
        return None
    # Re-derived from the stored report, not read from the column, so a host
    # advertised before the rule changed is judged by today's rule.
    report = get_capability_report(host)
    if report is not None:
        return is_limited(report)
    return bool(getattr(host, "agent_capabilities_limited", False))


def capability_update_values(report: Any) -> Dict[str, Any]:
    """The ``Host`` column updates for an advertisement, as a plain dict.

    The SYSTEM_INFO handler builds an UPDATE payload rather than mutating an ORM
    object, so it needs the same decision in dict form.  Both shapes go through
    here so the "limited" rule has exactly one definition -- deriving it twice is
    how the two would drift.

    Returns ``{}`` when the report is unusable, which callers can ``update()``
    unconditionally: an empty dict leaves any previous advertisement intact.
    """
    normalized = normalize_report(report)
    if normalized is None:
        return {}
    return {
        "agent_capabilities": json.dumps(normalized, sort_keys=True),
        # "not_applicable" is deliberately NOT consulted (a Linux host is not
        # limited for lacking bhyve), nor is an optional tool the host has not
        # installed: see is_limited.
        "agent_capabilities_limited": is_limited(normalized),
        "agent_capabilities_updated_at": _utcnow_naive(),
    }


def apply_capability_report(host, report: Any) -> bool:
    """Persist a capability advertisement onto ``host``.

    Returns True when the host was updated.  An unusable report leaves any
    PREVIOUS advertisement in place: a bad message should not erase what we
    already knew, which would flip a host to unknown and silently un-gate it.
    """
    values = capability_update_values(report)
    if not values:
        return False
    for column, value in values.items():
        setattr(host, column, value)
    return True


def get_capability_report(host) -> Optional[Dict[str, Any]]:
    """The stored advertisement, or None when the host never sent a usable one."""
    raw = getattr(host, "agent_capabilities", None)
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        logger.warning("stored agent_capabilities for a host is not valid JSON")
        return None
    return parsed if isinstance(parsed, dict) else None


def command_name(command_type: Any) -> Optional[str]:
    """The wire name of a command, whether given as text or a ``CommandType``.

    ``str()`` of a ``(str, Enum)`` member is ``"CommandType.APPLY_CONFIG_PROFILE"``,
    not its value -- and ``queue_apply`` and the discovery reconciler put enum
    MEMBERS in their messages. Comparing ``str(member)`` against the agent's
    advertised names refused every such command to every upgraded agent the
    moment the gate started firing (found live 2026-09-29, 21.6 S3 test).
    """
    if command_type is None:
        return None
    return str(getattr(command_type, "value", command_type))


def command_type_of(message_data: Any) -> Optional[str]:
    """The command a queued message will make the agent RUN.

    Two shapes reach the queue: the flat ``{"command_type": ...}`` and the
    ``Message.to_dict()`` envelope with it under ``data`` -- which is what
    ``create_command_message`` and ``queue_apply`` produce, i.e. nearly every
    real caller. Reading only the flat key made the Phase 19 gate a no-op in
    production while its tests (which used the flat shape) stayed green; found
    2026-09-29 in 21.6 S2.

    ``generic_command`` is a wrapper the agent unwraps BEFORE its handler map,
    so it is never advertised; the command that will actually run is the
    nested one, and that is what gets checked.
    """
    if not isinstance(message_data, dict):
        return None
    command_type = message_data.get("command_type")
    parameters = message_data.get("parameters")
    if command_type is None and isinstance(message_data.get("data"), dict):
        command_type = message_data["data"].get("command_type")
        parameters = message_data["data"].get("parameters")
    if command_name(command_type) == "generic_command" and isinstance(parameters, dict):
        return command_name(parameters.get("command_type"))
    return command_name(command_type)


def host_supports(host, command_type: str) -> Optional[bool]:
    """Can this host run ``command_type``?

    Three-valued ON PURPOSE:

    * ``True``  -- advertised; dispatch it.
    * ``False`` -- the host told us it cannot route this; refuse with a clear
      message instead of letting it fail at runtime.
    * ``None``  -- unknown (older agent, or never advertised).  The caller MUST
      dispatch anyway.  Treating unknown as unsupported would break every host
      that has not yet upgraded, which is the opposite of the point.
    """
    report = get_capability_report(host)
    if not report:
        return None
    commands = report.get("commands")
    if not isinstance(commands, list) or not commands:
        return None
    return command_name(command_type) in commands


class UnsupportedCapabilityError(Exception):
    """A command was addressed to a host whose agent cannot route it.

    Raised at ENQUEUE time, not at delivery: the point of advertisement is to
    fail before the message is written to the host's queue, so the operator
    gets an immediate, accurate answer instead of a command that sits pending
    and then comes back "Unknown command type" minutes later.
    """

    def __init__(self, command_type: str, hostname: Optional[str] = None):
        self.command_type = command_type
        self.hostname = hostname
        target = hostname or _("this host")
        super().__init__(
            _(
                "The agent on {host} does not support '{command}'. It advertises "
                "a reduced capability set, so the command was not sent."
            ).format(host=target, command=command_type)
        )


def assert_host_supports(host, command_type: Optional[str]) -> None:
    """Refuse a command the host has told us it cannot run.

    Deliberately permissive in two cases, because a false refusal is worse
    than a late failure:

    * ``command_type`` missing -- not a routed command; nothing to check.
    * capability UNKNOWN (older agent) -- dispatch anyway.  Gating unknown
      hosts would break every agent that has not yet upgraded.

    Only an explicit "I cannot route this" is refused.
    """
    if not command_type:
        return
    if host_supports(host, command_type) is False:
        raise UnsupportedCapabilityError(
            command_name(command_type), getattr(host, "fqdn", None)
        )


# --- refreshing a host's report ------------------------------------------------
#
# An agent advertises its capabilities when it registers, which is the only
# time the server learned them: a tool installed afterwards (restate, for
# backups) left the host reading "not equipped" until its agent restarted
# (production, 2026-10-25).  The agent already answers ``get_capabilities``
# with the same report; these ask for it and keep the answer.


def request_refresh(db, host_id: Any) -> str:
    """Queue a ``get_capabilities`` command to the host; its command id.  The
    answer lands in :func:`record_refresh`.  The caller commits."""
    # pylint: disable=import-outside-toplevel
    from backend.services.config_mgmt_dispatch import queue_command  # noqa: PLC0415
    from backend.websocket.messages import CommandType  # noqa: PLC0415

    return queue_command(db, host_id, CommandType.GET_CAPABILITIES, {})


def record_refresh(db, host_id: Any, message_data: Dict[str, Any]) -> bool:
    """Keep the report from a ``get_capabilities`` result on its host.  False
    when the agent refused or sent nothing usable (the previous report stays,
    as at registration).  The caller commits.

    The agent wraps its handler's ``{"success", "result": report}`` as the
    command_result's ``result``, so the report is ``result["result"]``."""
    # pylint: disable=import-outside-toplevel
    from backend.persistence import models  # noqa: PLC0415

    if not message_data.get("success") or message_data.get("error"):
        return False
    result = message_data.get("result")
    report = result.get("result") if isinstance(result, dict) else None
    host = db.query(models.Host).filter(models.Host.id == host_id).first()
    if host is None:
        return False
    updated = apply_capability_report(host, report)
    if updated:
        logger.info("Capability report refreshed for host %s", host_id)
    return updated
