# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The agent's commercial antivirus report: one row per product.

SEVERAL PRODUCTS (2026-12-02)
-----------------------------
A host can run more than one commercial product -- Microsoft Defender in
passive mode beside CrowdStrike Falcon, say -- and the agent now detects
CrowdStrike Falcon, SentinelOne, Sophos, Trellix / McAfee and Symantec as
well as Defender.  A current agent sends them all in ``products`` (the one
protecting the host first) and repeats the first in the message's own
fields; an older agent sends only those fields, for one product.  Either
way the host's rows are replaced by what the message says: a product no
longer reported is gone.
"""

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import delete
from sqlalchemy.orm import Session

from backend.api.error_constants import error_host_not_registered
from backend.i18n import _
from backend.persistence.models import CommercialAntivirusStatus

debug_logger = logging.getLogger("debug_logger")

VENDORS = ("defender", "crowdstrike", "sentinelone", "sophos", "trellix", "symantec")
MODES = ("normal", "passive", "edr_block", "reduced_functionality")
MAX_PRODUCTS = 8
_BOOLEANS = ("service_enabled", "antispyware_enabled", "antivirus_enabled",
             "realtime_protection_enabled", "tamper_protection_enabled",
             "on_demand_scan")  # fmt: skip
_TIMES = ("full_scan_end_time", "quick_scan_end_time", "signature_last_updated")
_AGES = ("full_scan_age", "quick_scan_age")


def _text(value: Any, limit: int) -> Optional[str]:
    if value is None or isinstance(value, (dict, list)):
        return None
    text = str(value).strip()
    return text[:limit] or None


def _when(value: Any) -> Optional[datetime]:
    """An ISO time from the agent, naive UTC; None when it is not one."""
    if not value or not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    # A current agent sends UTC with its offset (Defender, 2026-12-20).
    if moment.tzinfo is not None:
        moment = moment.astimezone(timezone.utc)
    return moment.replace(tzinfo=None)


def _age(value: Any) -> Optional[int]:
    # Defender says 4294967295 (2^32-1) for "never scanned": BigInteger.
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 0 <= value < 2**63 else None


def clean_product(raw: Any) -> Optional[Dict[str, Any]]:
    """One product's columns from whatever the agent sent, or None when it
    names no product."""
    if not isinstance(raw, dict):
        return None
    name = _text(raw.get("product_name"), 255)
    if not name:
        return None
    row: Dict[str, Any] = {
        "product_name": name,
        "product_version": _text(raw.get("product_version"), 100),
        "signature_version": _text(raw.get("signature_version"), 100),
        "engine_version": _text(raw.get("engine_version"), 100),
        "vendor": raw.get("vendor") if raw.get("vendor") in VENDORS else None,
        "mode": raw.get("mode") if raw.get("mode") in MODES else None,
    }
    for key in _BOOLEANS:
        value = raw.get(key)
        row[key] = value if isinstance(value, bool) else None
    for key in _TIMES:
        row[key] = _when(raw.get(key))
    for key in _AGES:
        row[key] = _age(raw.get(key))
    return row


def products_of(message_data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Every product in the message, in its order, at most MAX_PRODUCTS and
    each product name once: ``products`` from a current agent, else the
    message's own fields (an older agent's one product)."""
    listed = message_data.get("products")
    raw = listed if isinstance(listed, list) else [message_data]
    rows, names = [], set()
    for item in raw:
        row = clean_product(item)
        if row is None or row["product_name"] in names:
            continue
        names.add(row["product_name"])
        rows.append(row)
    return rows[:MAX_PRODUCTS]


def _not_registered() -> Dict[str, Any]:
    return {
        "message_type": "error",
        "error_type": "host_not_registered",
        "message": error_host_not_registered(),
        "data": {},
    }


async def handle_commercial_antivirus_status_update(
    db: Session, connection, message_data: dict
):
    """Handle commercial antivirus status update message from agent."""
    from backend.utils.host_validation import (  # pylint: disable=import-outside-toplevel
        validate_host_id,
    )

    agent_host_id = message_data.get("host_id")
    if agent_host_id and not await validate_host_id(db, connection, agent_host_id):
        return _not_registered()
    if not getattr(connection, "host_id", None):
        return _not_registered()

    try:
        rows = products_of(message_data)
        debug_logger.info(
            "Processing commercial antivirus status update from %s: products=%s",
            getattr(connection, "hostname", "unknown"),
            [row["product_name"] for row in rows],
        )
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        db.execute(
            delete(CommercialAntivirusStatus).where(
                CommercialAntivirusStatus.host_id == connection.host_id
            )
        )
        for position, row in enumerate(rows):
            db.add(
                CommercialAntivirusStatus(
                    host_id=connection.host_id,
                    position=position,
                    created_at=now,
                    last_updated=now,
                    **row,
                )
            )
        db.commit()
        return {
            "message_type": "commercial_antivirus_status_update_ack",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "status": "processed",
        }
    except Exception as e:  # pylint: disable=broad-exception-caught
        debug_logger.exception(
            "Error processing commercial antivirus status update from %s: %s",
            getattr(connection, "hostname", "unknown"),
            e,
        )
        db.rollback()
        return {
            "message_type": "error",
            "error_type": "operation_failed",
            "message": _("Failed to process commercial antivirus status update"),
            "data": {},
        }
