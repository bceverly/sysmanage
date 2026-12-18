# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Pydantic models for package update management."""

from typing import List, Optional

from pydantic import BaseModel, Field, validator


class PackageUpdateInfo(BaseModel):
    """Represents package update information from agent."""

    package_name: str
    current_version: Optional[str] = None
    available_version: str
    package_manager: str
    source: Optional[str] = None
    is_security_update: bool = False
    is_system_update: bool = False
    requires_reboot: bool = False
    update_size_bytes: Optional[int] = None
    bundle_id: Optional[str] = None
    repository: Optional[str] = None
    channel: Optional[str] = None


class UpdatesReport(BaseModel):
    """Complete update report from agent."""

    available_updates: List[PackageUpdateInfo]
    total_updates: int
    security_updates: int
    system_updates: int
    application_updates: int
    platform: str
    requires_reboot: bool = False


class UpdateTarget(BaseModel):
    """One host of a request and the packages chosen on it (28.5)."""

    host_id: str
    package_names: List[str] = []
    package_managers: Optional[List[str]] = None


class UpdateExecutionRequest(BaseModel):
    """Request to execute package updates.

    Either ``host_ids`` with the packages for every one of them, or
    ``targets``: one entry per host, each with its own packages, so a
    selection across the fleet is ONE request (four-eyes counts its hosts;
    28.5).  ``package_names`` may be left out for an OS upgrade (it upgrades
    whatever the package managers offer)."""

    host_ids: List[str] = []
    package_names: List[str] = []
    package_managers: Optional[List[str]] = None
    targets: Optional[List[UpdateTarget]] = Field(default=None, max_length=10000)

    def names_a_host(self) -> bool:
        """Whether the request names any host.  Checked by the routes after
        the role check, so a user without the role is refused (403) rather
        than told about the body first."""
        return bool(self.host_ids or self.targets)

    def all_host_ids(self) -> List[str]:
        """Every host the request names, in order, once each."""
        ids = list(self.host_ids) + [t.host_id for t in self.targets or []]
        return list(dict.fromkeys(str(i) for i in ids))

    def groups(self) -> List["UpdateExecutionRequest"]:
        """The request as plain ``host_ids`` requests: one for ``host_ids``,
        then one per distinct package choice among ``targets``."""
        choices = []
        if self.host_ids:
            choices.append(
                (self.host_ids, self.package_names, self.package_managers or [])
            )
        by_choice: dict = {}
        seen = set(str(i) for i in self.host_ids)
        for target in self.targets or []:
            if str(target.host_id) in seen:
                continue  # a host is sent its updates once
            seen.add(str(target.host_id))
            key = (tuple(target.package_names), tuple(target.package_managers or ()))
            by_choice.setdefault(key, []).append(target.host_id)
        choices += [(ids, list(n), list(m)) for (n, m), ids in by_choice.items()]
        # An empty list is left out, not passed: an OS upgrade names no
        # packages, and the validators refuse an explicit empty list.
        return [
            UpdateExecutionRequest(
                host_ids=ids,
                package_managers=managers or None,
                **({"package_names": names} if names else {}),
            )
            for ids, names, managers in choices
        ]

    @validator("host_ids")
    def validate_host_ids(cls, host_ids):  # pylint: disable=no-self-argument
        if not host_ids:
            raise ValueError("host_ids cannot be empty")
        return host_ids

    @validator("package_names")
    def validate_package_names(cls, package_names):  # pylint: disable=no-self-argument
        if not package_names:
            raise ValueError("package_names cannot be empty")
        return package_names

    @validator("package_managers", pre=True)
    def validate_package_managers(
        cls, package_managers
    ):  # pylint: disable=no-self-argument
        if package_managers == []:
            return None
        return package_managers


class UpdateStatsSummary(BaseModel):
    """Summary statistics for updates across hosts."""

    total_hosts: int
    hosts_with_updates: int
    total_updates: int
    security_updates: int
    system_updates: int
    application_updates: int
