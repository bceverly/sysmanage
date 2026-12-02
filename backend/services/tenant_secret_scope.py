# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Keys per tenant (ROADMAP 27.4): never release another tenant's secret.

Backup keys, the off-site copy's credentials and keys, and cloud backup
passwords are stored in OpenBAO under the tenant's own path,
``<mount>/data/secrets/<type>/<tenant id>/<id>`` (``server`` outside a
tenant).  The database row only holds that reference.  A reference that names
ANOTHER tenant can only come from a mistake or a tampered row, and releasing
it would let one tenant's job open another tenant's repository, so it is
refused before OpenBAO is asked.  The server's own scope (``server``, from
before multi-tenancy) is not another tenant's and stays readable: a tenant
moved in from a single-tenant install keeps its backups.
"""

import uuid
from typing import Optional


class ForeignSecret(Exception):
    """The reference belongs to another tenant."""


def reference_scope(reference: Optional[str]) -> Optional[str]:
    """The scope segment of ``.../data/secrets/<type>/<scope>/<id>``, or None
    when the reference is not laid out that way."""
    parts = [part for part in str(reference or "").split("/") if part]
    for index in range(len(parts) - 4):
        if parts[index] == "data" and parts[index + 1] == "secrets":
            return parts[index + 3]
    return None


def _tenant_id(value: Optional[str]) -> Optional[str]:
    try:
        return str(uuid.UUID(str(value)))
    except (TypeError, ValueError):
        return None


def is_foreign(reference: Optional[str], tenant: Optional[str] = None) -> bool:
    """The reference sits under another tenant's path.  ``tenant`` defaults
    to the active tenant; with none (single-tenant, server scope) nothing is
    foreign."""
    if tenant is None:
        # pylint: disable=import-outside-toplevel
        from backend.persistence.tenant_context import (
            get_active_tenant,
        )  # noqa: PLC0415

        tenant = get_active_tenant()
    if not tenant:
        return False
    owner = _tenant_id(reference_scope(reference))
    return owner is not None and owner != _tenant_id(tenant)


def refuse_foreign(reference: Optional[str], tenant: Optional[str] = None) -> None:
    if is_foreign(reference, tenant):
        raise ForeignSecret(reference_scope(reference))
