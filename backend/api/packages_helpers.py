# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Helper functions for package management API.
Synchronous database operations to be run in thread pools.
"""

import logging
from typing import List, Optional

from fastapi import HTTPException
from sqlalchemy import case, distinct, func
from sqlalchemy.orm import sessionmaker
from sqlalchemy.sql.functions import count

from backend.i18n import _
from backend.persistence import db as db_module
from backend.persistence.models import AvailablePackage, Host
from backend.persistence.partitions import get_request_engine
from backend.services import os_family
from backend.utils.verbosity_logger import sanitize_log

logger = logging.getLogger(__name__)

# What makes two catalog rows "the same package" for an OS-level view.
#
# The table stores one row per HOST per package, so every OS-level query has to
# collapse them.  Defined once and shared by the count and the listing: if the
# two used different keys the reported total would not match the number of rows
# the listing can actually produce, and pagination would run off the end.
_PACKAGE_IDENTITY = (
    AvailablePackage.package_name,
    AvailablePackage.package_version,
    AvailablePackage.package_description,
    AvailablePackage.package_manager,
)


def get_packages_summary_sync(tenant_id=None) -> List[dict]:
    """
    Synchronous helper function to retrieve package summary.
    This runs in a thread pool to avoid blocking the event loop.
    """
    bind = (
        db_module.get_engine() if tenant_id is None else get_request_engine(tenant_id)
    )
    session_local = sessionmaker(autocommit=False, autoflush=False, bind=bind)

    with session_local() as session:
        try:
            # Query to get package counts grouped by OS, version, and package manager
            # count(DISTINCT package_name), not count(id): rows are per-host, so
            # counting them reports "89k packages" as "890k" on a ten-host fleet.
            results = (
                session.query(
                    AvailablePackage.os_name,
                    AvailablePackage.os_version,
                    AvailablePackage.package_manager,
                    count(distinct(AvailablePackage.package_name)).label(
                        "package_count"
                    ),
                )
                .group_by(
                    AvailablePackage.os_name,
                    AvailablePackage.os_version,
                    AvailablePackage.package_manager,
                )
                .all()
            )

            # Organize results by OS/version
            os_summary = {}
            for result in results:
                os_key = f"{result.os_name}:{result.os_version}"

                if os_key not in os_summary:
                    os_summary[os_key] = {
                        "os_name": result.os_name,
                        "os_version": result.os_version,
                        "package_managers": [],
                        "total_packages": 0,
                    }

                manager_summary = {
                    "package_manager": result.package_manager,
                    "package_count": result.package_count,
                }

                os_summary[os_key]["package_managers"].append(manager_summary)
                os_summary[os_key]["total_packages"] += result.package_count

            # Include OS versions from active hosts that have no packages yet
            _add_host_os_versions(session, os_summary)

            # Convert to list format
            summary_list = list(os_summary.values())

            # Sort by OS name, then version
            summary_list.sort(key=lambda x: (x["os_name"], x["os_version"]))

            return summary_list

        except Exception as e:
            logger.exception(
                "Failed to retrieve package summary (tenant_id=%s)",
                sanitize_log(tenant_id),
            )
            raise HTTPException(
                status_code=500,
                detail=_("Failed to retrieve package summary"),
            ) from e


def _parse_host_os(platform: str, platform_release: str, os_details=None):
    """Parse host platform fields into the (os_name, os_version) an agent uses.

    The agent keys its package catalog by the unstripped os-release NAME and
    VERSION_ID ("Rocky Linux" / "9.5"), which the host keeps in os_details;
    platform_release spells the same OS differently ("Rocky 9.5").  So the
    stored distribution wins, and the release is split by the shared OS
    resolver only for a host that never sent one (ROADMAP 28.16 G2).
    """
    if platform == "Linux" and platform_release:
        stored = os_family.details_of(os_details)
        version = os_family.resolve(
            {"platform": platform, "platform_release": platform_release}
        ).version
        if stored.get("distribution") and stored.get("distribution_version"):
            return stored["distribution"], stored["distribution_version"]
        if version and platform_release.endswith(" " + version):
            return platform_release[: -len(version)].strip(), version
        # Unknown distro: use full platform_release as os_name
        return platform_release, ""
    if platform and platform_release:
        return platform, platform_release
    return None, None


def _add_host_os_versions(session, os_summary: dict) -> None:
    """Add OS versions from active hosts that have no packages yet."""
    hosts = (
        session.query(Host.platform, Host.platform_release, Host.os_details)
        .filter(
            Host.active.is_(True),
            Host.approval_status == "approved",
            Host.platform.isnot(None),
            Host.platform_release.isnot(None),
        )
        .distinct()
        .all()
    )

    for host in hosts:
        os_name, os_version = _parse_host_os(
            host.platform, host.platform_release, host.os_details
        )
        if not os_name or not os_version:
            continue

        os_key = f"{os_name}:{os_version}"
        if os_key not in os_summary:
            os_summary[os_key] = {
                "os_name": os_name,
                "os_version": os_version,
                "package_managers": [],
                "total_packages": 0,
            }


def search_packages_count_sync(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    query: str,
    os_name: Optional[str],
    os_version: Optional[str],
    package_manager: Optional[str],
    tenant_id=None,
    host_id: Optional[str] = None,
) -> dict:
    """
    Synchronous helper function to count packages matching search criteria.
    This runs in a thread pool to avoid blocking the event loop.
    """
    bind = (
        db_module.get_engine() if tenant_id is None else get_request_engine(tenant_id)
    )
    session_local = sessionmaker(autocommit=False, autoflush=False, bind=bind)

    with session_local() as session:
        try:
            db_query = session.query(AvailablePackage).filter(
                AvailablePackage.package_name.icontains(query, autoescape=True)
            )

            if os_name:
                db_query = db_query.filter(AvailablePackage.os_name == os_name)

            if os_version:
                db_query = db_query.filter(AvailablePackage.os_version == os_version)

            if package_manager:
                db_query = db_query.filter(
                    AvailablePackage.package_manager == package_manager
                )

            # Scoping to ONE host answers the only question that is actually
            # actionable: "can I install this HERE?".  Without it the result is
            # a union across every host of the OS, and two machines running the
            # same release legitimately differ -- a PPA here, an internal
            # mirror there, universe disabled on a third.  A union offers
            # packages some hosts cannot install.
            if host_id:
                db_query = db_query.filter(AvailablePackage.host_id == str(host_id))

            # DISTINCT because the catalog is stored PER HOST: ten hosts running
            # the same OS each hold their own row for "curl 8.5.0", and the UI
            # asks an OS-level question ("what can I install on Ubuntu 26.04?"),
            # not a per-host one.  Counting rows here would multiply every count
            # by the number of hosts reporting that OS.  Uses the SAME key as
            # search_packages_sync so the count and the listed rows agree --
            # otherwise pagination runs off the end of the results.
            distinct_rows = (
                db_query.with_entities(*_PACKAGE_IDENTITY).distinct().subquery()
            )
            total_count = (
                session.query(func.count()).select_from(distinct_rows).scalar()
            )
            return {"total_count": total_count}

        except Exception as e:
            logger.exception(
                "Failed to count packages (os_name=%s, os_version=%s, tenant_id=%s, host_id=%s)",
                sanitize_log(os_name),
                sanitize_log(os_version),
                sanitize_log(tenant_id),
                sanitize_log(host_id),
            )
            raise HTTPException(
                status_code=500, detail=_("Failed to count packages")
            ) from e


def search_packages_sync(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    query: str,
    os_name: Optional[str],
    os_version: Optional[str],
    package_manager: Optional[str],
    limit: int,
    offset: int,
    tenant_id=None,
    host_id: Optional[str] = None,
) -> List[dict]:
    """
    Synchronous helper function to search for packages.
    This runs in a thread pool to avoid blocking the event loop.
    """
    bind = (
        db_module.get_engine() if tenant_id is None else get_request_engine(tenant_id)
    )
    session_local = sessionmaker(autocommit=False, autoflush=False, bind=bind)

    with session_local() as session:
        try:
            db_query = session.query(AvailablePackage).filter(
                AvailablePackage.package_name.icontains(query, autoescape=True)
            )

            if os_name:
                db_query = db_query.filter(AvailablePackage.os_name == os_name)

            if os_version:
                db_query = db_query.filter(AvailablePackage.os_version == os_version)

            if package_manager:
                db_query = db_query.filter(
                    AvailablePackage.package_manager == package_manager
                )

            # Scoping to ONE host answers the only question that is actually
            # actionable: "can I install this HERE?".  Without it the result is
            # a union across every host of the OS, and two machines running the
            # same release legitimately differ -- a PPA here, an internal
            # mirror there, universe disabled on a third.  A union offers
            # packages some hosts cannot install.
            if host_id:
                db_query = db_query.filter(AvailablePackage.host_id == str(host_id))

            # DISTINCT for the same reason as count_packages_sync: rows are
            # per-host, the question is per-OS.  Without it a fleet of ten
            # identical hosts shows every package ten times.
            # Best match first: the exact name, then names starting with the
            # query, then the rest -- alphabetical alone put "tree" behind
            # "FastTree", "altree" and every other name containing it, past
            # the 20 results a host's Install dialog shows.
            name = func.lower(AvailablePackage.package_name)
            needle = query.lower()
            rank = case(
                (name == needle, 0),
                (name.startswith(needle, autoescape=True), 1),
                else_=2,
            )
            packages = (
                db_query.with_entities(*_PACKAGE_IDENTITY, rank.label("rank"))
                .distinct()
                .order_by(
                    "rank",
                    AvailablePackage.package_name,
                    AvailablePackage.package_manager,
                )
                .offset(offset)
                .limit(limit)
                .all()
            )

            return [
                {
                    "name": pkg.package_name,
                    "version": pkg.package_version,
                    "description": pkg.package_description,
                    "package_manager": pkg.package_manager,
                }
                for pkg in packages
            ]

        except Exception as e:
            logger.exception(
                "Failed to search packages (os_name=%s, os_version=%s, tenant_id=%s, host_id=%s)",
                sanitize_log(os_name),
                sanitize_log(os_version),
                sanitize_log(tenant_id),
                sanitize_log(host_id),
            )
            raise HTTPException(
                status_code=500, detail=_("Failed to search packages")
            ) from e
