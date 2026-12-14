# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Send a Pro+ fleet_engine scheduled bulk operation to its hosts.

Moved out of ``proplus_dispatch`` (which re-exports these names).  The queue
helpers (``_enqueue_apply_plan``, ``_register_correlation``) are read from
``proplus_dispatch`` at call time, so tests that patch them there keep working.

A ``run_script`` operation is planned per host with that host's facts
(platform, release, os_details), so the interpreter path is the one that host
keeps (bash in /usr/local/bin on FreeBSD/OpenBSD, /usr/pkg/bin on NetBSD, pwsh
off Windows) -- 28.16 G13.
"""

import logging
from typing import Any, Callable, Dict, Iterable, List

from backend.persistence import models
from backend.utils.verbosity_logger import sanitize_log

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Fleet engine dispatch
# ---------------------------------------------------------------------------


# Operation types that translate into a deployment plan we can queue.
# Anything not in this set is logged-and-skipped from the scheduler path
# (real-time API callers can still use those op types via the explicit
# /v1/fleet/bulk endpoint).
_QUEUEABLE_OPS = {
    "run_script",
    "deploy_file",
    "service_control",
    "install_package",
    "remove_package",
    "reboot",
    "shutdown",
}


def build_host_provider(db_maker: Callable) -> Callable[[], List[Any]]:
    """
    Build the synchronous host_provider callable the fleet scheduler needs.

    Returns a 0-arg callable that opens a fresh DB session each time and
    returns the live list of Hosts.  The fleet engine resolves selectors
    against this list to pick which hosts a scheduled op fires on.
    """

    def _provider():
        # EVERY database, not just the bootstrap one. A tenant's hosts live in
        # that tenant's database, so a provider reading only ``db_maker()``
        # returns an empty fleet for every tenant -- and a scheduled fleet
        # operation then "fires" against nothing, reporting success while
        # touching no host. Fixed 2026-08-29 alongside the other Pro+
        # background workers.
        #
        # Collapses to the single application database when multi-tenancy is
        # off, so single-tenant behavior is unchanged.
        try:
            from backend.persistence.partitions import (
                iter_host_databases,
            )  # noqa: PLC0415
        except Exception:  # noqa: BLE001 - fall back rather than lose the fleet
            iter_host_databases = None

        if iter_host_databases is None:
            gen = db_maker()
            try:
                session = next(gen)
            except (StopIteration, TypeError):
                return []
            try:
                return session.query(models.Host).all()
            finally:
                try:
                    next(gen)
                except StopIteration:
                    pass

        hosts: List[Any] = []
        for label, _tenant, session in iter_host_databases():
            try:
                hosts.extend(session.query(models.Host).all())
            except Exception:  # noqa: BLE001
                # One unreachable tenant must not empty the whole fleet.
                logger.exception(
                    "fleet host provider: could not read hosts from %s",
                    sanitize_log(label),
                )
            finally:
                session.close()
        return hosts

    return _provider


def _pd():
    """``proplus_dispatch``, imported late (it re-exports this module)."""
    from backend.services import proplus_dispatch  # noqa: PLC0415

    return proplus_dispatch


def _host_info(host: Any) -> Dict[str, Any]:
    """The facts a plan builder resolves the OS from."""
    return {
        "platform": getattr(host, "platform", None),
        "platform_release": getattr(host, "platform_release", None),
        "os_details": getattr(host, "os_details", None),
    }


def _fleet_host_infos(
    operation_type: str, host_ids: Iterable[str]
) -> Dict[str, Dict[str, Any]]:
    """``{host_id: facts}`` for the hosts a script runs on, each read from the
    database that holds it.  Only ``run_script`` needs them.  A host that
    cannot be read is left out (its plan keeps the historical paths) and
    logged, so the rest of the fleet still runs."""
    if operation_type != "run_script":
        return {}
    from sqlalchemy.orm import sessionmaker  # noqa: PLC0415

    from backend.persistence.partitions import (  # noqa: PLC0415
        get_request_engine,
        tenant_engine_for_host,
    )

    infos: Dict[str, Dict[str, Any]] = {}
    for host_id in host_ids:
        try:
            engine = tenant_engine_for_host(host_id) or get_request_engine()
            with sessionmaker(bind=engine)() as session:
                host = (
                    session.query(models.Host).filter(models.Host.id == host_id).first()
                )
                if host is not None:
                    infos[host_id] = _host_info(host)
        except Exception as exc:  # noqa: BLE001 - one host must not stop the op
            logger.warning(
                "fleet script op: could not read facts for host %s (%s); "
                "its plan uses the default interpreter paths",
                sanitize_log(host_id),
                sanitize_log(exc),
            )
    return infos


def queue_fleet_bulk_op(operation, schedule) -> None:
    """
    Dispatch a scheduler-triggered BulkOperation to its target hosts.

    Called by ``fleet_engine.start_schedule_dispatcher`` for each scheduled
    fleet op that fires.  Routes to the OSS ``bulk_op_planner`` to expand
    the op into per-host plans, then queues each plan as APPLY_DEPLOYMENT_PLAN.
    """
    if operation.operation_type not in _QUEUEABLE_OPS:
        logger.info(
            "Scheduled fleet op '%s' uses op_type '%s' which the queueing "
            "dispatcher doesn't currently handle; skipping",
            schedule.name,
            operation.operation_type,
        )
        return

    from backend.services.bulk_op_planner import expand_bulk_operation

    try:
        per_host = expand_bulk_operation(
            operation.operation_type,
            list(operation.target_host_ids),
            dict(operation.parameters),
            host_infos=_fleet_host_infos(
                operation.operation_type, operation.target_host_ids
            ),
        )
    except Exception as exc:
        logger.warning(
            "Failed to expand scheduled fleet op '%s': %s",
            schedule.name,
            exc,
        )
        return

    queued = 0
    for host_id, plan in per_host:
        try:
            msg_id = _pd()._enqueue_apply_plan(host_id, plan)
            _pd()._register_correlation(msg_id, "fleet_engine", operation.id, host_id)
            queued += 1
        except Exception as exc:
            logger.warning(
                "Failed to queue scheduled fleet op %s for host %s: %s",
                operation.id,
                host_id,
                exc,
            )
    logger.info(
        "Scheduled fleet op %s (%s, schedule=%s) queued on %d host(s)",
        operation.id,
        operation.operation_type,
        schedule.name,
        queued,
    )
