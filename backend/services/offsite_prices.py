# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""What S3 charges, in one table: every estimate the server shows for the
off-site cloud copy reads its prices from here (ROADMAP 27.3, 28.18).

US East list prices at the time of writing (2026-11), in US dollars; shown
as estimates, never billed by SysManage.  When AWS changes a price, change
it here and nowhere else.

* ``STORAGE_GB_MONTH`` -- storage per GB-month, per storage class.
* ``MINIMUM_DAYS``     -- the minimum storage duration S3 bills for: an
  object deleted (or overwritten) sooner is charged for the days left
  ("early deletion").
* ``PUT_PER_1000``     -- PUT requests (each uploaded part is one), per 1000.
* ``THAW``             -- restoring from an archive class, per tier:
  ``(per GB, per 1000 requests)``; ``THAW_HOURS`` how long it takes.
* ``TRANSFER_PER_GB``  -- data transferred out of AWS to the internet.

The Professional+ engine's Cloud copy card keeps its own copy of the
storage prices and minimum durations (it is built separately); keep the two
equal.
"""

from typing import Dict, Tuple

PRICED_AT = "2026-11"

STORAGE_GB_MONTH: Dict[str, float] = {
    "DEEP_ARCHIVE": 0.00099,
    "GLACIER": 0.0036,
    "GLACIER_IR": 0.004,
    "STANDARD_IA": 0.0125,
    "STANDARD": 0.023,
}
MINIMUM_DAYS: Dict[str, int] = {
    "DEEP_ARCHIVE": 180,
    "GLACIER": 90,
    "GLACIER_IR": 90,
    "STANDARD_IA": 30,
    "STANDARD": 0,
}
PUT_PER_1000: Dict[str, float] = {
    "DEEP_ARCHIVE": 0.05,
    "GLACIER": 0.03,
    "GLACIER_IR": 0.02,
    "STANDARD_IA": 0.01,
    "STANDARD": 0.005,
}
THAW: Dict[str, Dict[str, Tuple[float, float]]] = {
    "DEEP_ARCHIVE": {"Bulk": (0.0025, 0.025), "Standard": (0.02, 0.10)},
    "GLACIER": {"Bulk": (0.0, 0.0), "Standard": (0.01, 0.05)},
}
THAW_HOURS: Dict[str, Dict[str, int]] = {
    "DEEP_ARCHIVE": {"Bulk": 48, "Standard": 12},
    "GLACIER": {"Bulk": 12, "Standard": 5},
}
TRANSFER_PER_GB = 0.09
# A month, for prices quoted per GB-month.
MONTH_DAYS = 30


def storage_price(storage_class: str) -> float:
    """Per GB-month; an unknown class is priced as S3 Standard."""
    return STORAGE_GB_MONTH.get(storage_class, STORAGE_GB_MONTH["STANDARD"])


def minimum_days(storage_class: str) -> int:
    return MINIMUM_DAYS.get(storage_class, 0)


def stored_usd(storage_class: str, size: int, days: float) -> float:
    """Keeping ``size`` bytes for ``days`` days (unrounded)."""
    gigabytes = max(0, int(size or 0)) / 1e9
    return gigabytes * storage_price(storage_class) * max(0.0, days) / MONTH_DAYS


def puts_usd(storage_class: str, requests: int) -> float:
    """``requests`` PUTs (unrounded)."""
    price = PUT_PER_1000.get(storage_class, PUT_PER_1000["STANDARD"])
    return max(0, int(requests or 0)) / 1000 * price


def early_deletion_usd(storage_class: str, size: int, age_days: float) -> float:
    """What S3 bills for deleting ``size`` bytes stored ``age_days`` ago:
    the days left of the class's minimum duration (unrounded)."""
    left = minimum_days(storage_class) - max(0.0, age_days)
    return stored_usd(storage_class, size, left) if left > 0 else 0.0
