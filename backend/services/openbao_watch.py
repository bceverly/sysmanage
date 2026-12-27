# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""An OpenBAO outage is written to the server log (ROADMAP 28.5, Bryan
2026-12-21: "an OpenBAO outage is seen everywhere").

The banner shows an outage to the people who manage OpenBAO while they have
the console open, and the Pro+ alert raises one after a few minutes.  Neither
leaves a line in the server log, and on a Community server with nobody
logged in nothing at all noticed.  This tick asks ``openbao_health.status()``
once a minute on the leader (one worker logs, not every worker) and writes:

* WARNING when OpenBAO becomes unreachable or sealed, naming what cannot be
  used until it is back;
* WARNING again every ``REPEAT_MINUTES`` while it stays down, with how long;
* WARNING when it changes from one problem to the other (sealed after a
  restart, say);
* INFO when it serves secrets again, with how long it was down.

It also looks at whether the unseal material is escrowed
(``openbao_escrow``, Bryan 2026-12-22): WARNING when it becomes unconfirmed
or changed (init.json rewritten since the operator confirmed saving it),
again once a day while it stays so, INFO when it is confirmed.  Looking also
asks the root helper for a fresh fingerprint when the one here is old, so a
rewrite is noticed within minutes even when nobody opens the OpenBAO card.

Not configured (``vault.enabled`` false): nothing is probed, nothing logged.
There is one OpenBAO per server (tenants have their own mounts and tokens in
it), so one tick covers every tenant.  The probe is the same cached
unauthenticated ``sys/health`` the banner uses, so the tick also keeps that
answer fresh.  Log lines carry the address from sysmanage.yaml and feature
codes, never a token or a secret.
"""

import logging
import time
from typing import Any, Dict, Optional
from urllib.parse import urlsplit, urlunsplit

from backend.services import openbao_health
from backend.startup.tick_runner import run_periodic

logger = logging.getLogger(__name__)

TICK_INTERVAL_SECONDS = 60
ERROR_BACKOFF_SECONDS = 120
REPEAT_MINUTES = 15

ESCROW_REPEAT_HOURS = 24

_STATE: Dict[str, Any] = {"problem": None, "since": None, "logged": None}
_ESCROW: Dict[str, Any] = {"state": None, "logged": None}
_TASK = None


def _address() -> str:
    """The configured address, without any user:password@ part."""
    # pylint: disable-next=protected-access
    cfg = openbao_health._vault_config()
    url = str(cfg.get("url") or "http://localhost:8200")
    try:
        parts = urlsplit(url)
        host = parts.netloc.rsplit("@", 1)[-1]
        return urlunsplit((parts.scheme, host, parts.path, "", ""))
    except ValueError:
        return "(unparsable vault.url)"


def _features() -> str:
    try:
        return ", ".join(openbao_health.affected_features()) or "-"
    except Exception:  # pylint: disable=broad-exception-caught
        return "-"


def _minutes(seconds: float) -> int:
    return max(0, int(seconds // 60))


def _since(key: str, now: float) -> float:
    """Seconds since the moment kept under ``key`` (0 when none)."""
    at = _STATE[key]
    return 0.0 if at is None else now - at


def _log_down(problem: str, previous: Optional[str]) -> None:
    if previous:
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure -- logs the configured address, a state word and feature codes; never a token or secret
        logger.warning(
            "OpenBAO (the secret store) at %s changed from %s to %s; still "
            "unusable: %s",
            _address(),
            previous,
            problem,
            _features(),
        )
        return
    # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure -- logs the configured address, a state word and feature codes; never a token or secret
    logger.warning(
        "OpenBAO (the secret store) at %s is %s: these cannot be used until "
        "it is back: %s. Start or unseal OpenBAO (Settings > Integrations > "
        "OpenBAO).",
        _address(),
        problem,
        _features(),
    )


def observe(now: Optional[float] = None) -> Optional[str]:
    """One look: log a change (or a reminder) and return the current problem
    (``unreachable``, ``sealed``) or None.  Never raises."""
    now = time.monotonic() if now is None else now
    problem = openbao_health.outage(fresh=False)
    previous = _STATE["problem"]
    if problem and problem != previous:
        _log_down(problem, previous)
        if previous is None:
            _STATE["since"] = now
        _STATE.update({"problem": problem, "logged": now})
    elif problem:
        if _since("logged", now) >= REPEAT_MINUTES * 60:
            # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure -- logs the configured address, a state word and feature codes; never a token or secret
            logger.warning(
                "OpenBAO (the secret store) at %s is still %s, for %d minutes "
                "now; unusable: %s",
                _address(),
                problem,
                _minutes(_since("since", now)),
                _features(),
            )
            _STATE["logged"] = now
    elif previous:
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure -- logs the configured address, a state word and feature codes; never a token or secret
        logger.info(
            "OpenBAO (the secret store) at %s serves secrets again (it was %s "
            "for %d minutes)",
            _address(),
            previous,
            _minutes(_since("since", now)),
        )
        # Only the outage is over: what was seen of the escrow stays.
        _STATE.update({"problem": None, "since": None, "logged": None})
    return problem


def reset() -> None:
    """Forget everything observed (tests)."""
    _STATE.update({"problem": None, "since": None, "logged": None})
    _ESCROW.update({"state": None, "logged": None})


def _escrow_state() -> Optional[str]:
    """``openbao_escrow`` state from the bootstrap database (one OpenBAO
    per server), or None when it cannot be read."""
    # pylint: disable=import-outside-toplevel
    from sqlalchemy.orm import sessionmaker  # noqa: PLC0415

    from backend.persistence import db as db_module  # noqa: PLC0415
    from backend.services import openbao_escrow  # noqa: PLC0415

    session = sessionmaker(bind=db_module.get_engine())()
    try:
        return openbao_escrow.status(session).get("state")
    finally:
        session.close()


def observe_escrow(now: Optional[float] = None) -> Optional[str]:
    """Log when the unseal material stops (or starts) being escrowed; the
    state.  Never raises."""
    now = time.monotonic() if now is None else now
    try:
        state = _escrow_state()
    except Exception as exc:  # pylint: disable=broad-exception-caught
        logger.debug("OpenBAO escrow state unavailable: %s", type(exc).__name__)
        return None
    previous = _ESCROW["state"]
    warn = state in ("unconfirmed", "changed")
    last = _ESCROW["logged"]
    due = last is None or now - last >= ESCROW_REPEAT_HOURS * 3600
    if warn and (state != previous or due):
        logger.warning(
            "OpenBAO's unseal material (init.json) is %s: the saved copy needed "
            "to restore after a total loss may be missing or stale. Save the "
            "current one somewhere safe, then confirm on Settings > "
            "Integrations > OpenBAO.",
            "not confirmed saved" if state == "unconfirmed" else "changed",
        )
        _ESCROW["logged"] = now
    elif state == "ok" and previous in ("unconfirmed", "changed"):
        logger.info("OpenBAO's unseal material is confirmed saved")
        _ESCROW["logged"] = None
    _ESCROW["state"] = state
    return state


def run_one_tick() -> Dict[str, Optional[str]]:
    """One pass: the outage, then the escrow.  Never raises."""
    return {"problem": observe(), "escrow": observe_escrow()}


async def openbao_watch_service() -> None:
    await run_periodic(
        "OpenBAO outage watch",
        run_one_tick,
        TICK_INTERVAL_SECONDS,
        ERROR_BACKOFF_SECONDS,
        logger=logger,
    )


def start():
    """Start the watch on the leader when OpenBAO is configured; the task,
    or None.  Never fatal."""
    # pylint: disable-next=global-statement
    global _TASK
    if not openbao_health.configured():
        return None
    if _TASK is not None and not _TASK.done():
        return _TASK
    # pylint: disable-next=import-outside-toplevel
    from backend.startup.leadership import singleton_task

    coro = openbao_watch_service()
    try:
        _TASK = singleton_task(coro)
        return _TASK
    except Exception as exc:  # pylint: disable=broad-exception-caught
        coro.close()  # never scheduled: no "coroutine was never awaited"
        logger.warning("OpenBAO outage watch did not start: %s", exc)
        return None
