# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Who offers post-quantum TLS certificates, and since when (28.29).

``data/pq_certificate_vendors.yaml`` ships with each release, so an
air-gapped server uses the copy it was installed with.  A weekly CI job
(scripts/check_pq_cert_vendors.py) watches every source listed there and
fails when one changes, an announced date passes, or an entry goes 90 days
unreviewed, so a person updates the file.  The server only reads it.
"""

import functools
import logging
import os
from typing import Dict, List, Optional

import yaml

logger = logging.getLogger(__name__)

VENDORS_FILE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "data", "pq_certificate_vendors.yaml"
)

AVAILABLE = "available"
ANNOUNCED = "announced"
PREVIEW = "preview"
NONE = "none"
UNKNOWN = "unknown"
STATUSES = (AVAILABLE, ANNOUNCED, PREVIEW, NONE, UNKNOWN)
TRUSTS = ("public", "private")
REQUIRED_FIELDS = ("id", "name", "status", "trust", "sources", "last_reviewed")


class VendorFileError(ValueError):
    """The vendor file is malformed."""


def _check_entry(where: str, entry, seen: set) -> None:
    """Raise VendorFileError when one vendor entry is malformed."""
    if not isinstance(entry, dict):
        raise VendorFileError(f"{where} is not a mapping")
    missing = [name for name in REQUIRED_FIELDS if not entry.get(name)]
    if missing:
        raise VendorFileError(f"{where} lacks {', '.join(missing)}")
    if entry["id"] in seen:
        raise VendorFileError(f"{where}: id {entry['id']!r} appears twice")
    seen.add(entry["id"])
    if entry["status"] not in STATUSES:
        raise VendorFileError(
            f"{where} ({entry['id']}): status must be one of {', '.join(STATUSES)}"
        )
    if entry["trust"] not in TRUSTS:
        raise VendorFileError(
            f"{where} ({entry['id']}): trust must be public or private"
        )
    if not all(_is_https_source(source) for source in entry["sources"]):
        raise VendorFileError(
            f"{where} ({entry['id']}): every source needs an https url"
        )


def _is_https_source(source) -> bool:
    """True when one ``sources`` item is a mapping with an https url."""
    return isinstance(source, dict) and str(source.get("url", "")).startswith(
        "https://"
    )


def validate(data) -> List[Dict]:
    """The vendor entries; raises VendorFileError naming what is wrong."""
    if not isinstance(data, dict) or not isinstance(data.get("vendors"), list):
        raise VendorFileError("the file must hold a top-level 'vendors' list")
    seen = set()
    for index, entry in enumerate(data["vendors"]):
        _check_entry(f"vendors[{index}]", entry, seen)
    return data["vendors"]


def load(path: Optional[str] = None) -> List[Dict]:
    """Parse and check the vendor file."""
    with open(path or VENDORS_FILE, encoding="utf-8") as handle:
        return validate(yaml.safe_load(handle))


@functools.lru_cache(maxsize=1)
def shipped() -> List[Dict]:
    """The copy this release shipped; empty (logged) when unreadable."""
    try:
        return load()
    except (OSError, yaml.YAMLError, VendorFileError) as error:
        logger.warning("Post-quantum certificate vendors not read: %s", error)
        return []


def _issuer_text(leaf: Dict) -> str:
    return (
        " ".join(
            str(leaf.get(name) or "") for name in ("issuer", "issuer_cn", "issuer_org")
        )
        .lower()
        .replace("\\", "")
    )


def issuer_vendor(leaf: Optional[Dict], vendors: List[Dict]) -> Optional[Dict]:
    """The vendor whose issuer patterns match the leaf's issuer, if any."""
    if not leaf or leaf.get("self_signed"):
        return None
    text = _issuer_text(leaf)
    for vendor in vendors:
        for pattern in vendor.get("issuer_patterns") or []:
            if str(pattern).lower() in text:
                return vendor
    return None


def available(vendors: List[Dict], public_only: bool = False) -> List[Dict]:
    """Vendors issuing post-quantum certificates in production today.

    ``public_only``: only public CAs' offers.  The server-certificate banner
    uses it for every server (Bryan 2026-12-14); private CA products still
    appear in the card's vendor list."""
    return [
        vendor
        for vendor in vendors
        if vendor["status"] == AVAILABLE
        and (vendor["trust"] == "public" or not public_only)
    ]


def public_entry(vendor: Dict) -> Dict:
    """What the API shows of one vendor."""
    return {
        "id": vendor["id"],
        "name": vendor["name"],
        "status": vendor["status"],
        "trust": vendor["trust"],
        "products": vendor.get("products") or "",
        "target_date": (
            str(vendor["target_date"]) if vendor.get("target_date") else None
        ),
        "target_note": vendor.get("target_note"),
        "url": (vendor.get("sources") or [{}])[0].get("url"),
        "last_reviewed": str(vendor.get("last_reviewed")),
    }
