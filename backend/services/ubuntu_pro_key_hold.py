# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""An Ubuntu Pro key waiting with a held enrollment (ROADMAP 28.5, Bryan
2026-12-18).

An enrollment with a custom key aimed at more hosts than the tenant's
four-eyes threshold waits for a second approver.  The key never goes into
the database: it is written to OpenBAO in the tenant's own mount
(``tenant_key_vault``, 27.4), the stored request keeps only the path, and the
secret is deleted when the request is carried out, rejected, withdrawn or
expires (``backup_four_eyes.close``).
"""

import logging
import uuid
from typing import Optional

from fastapi import HTTPException

from backend.i18n import _
from backend.services import openbao_health, tenant_key_vault, tenant_secret_scope

logger = logging.getLogger(__name__)

SECRET_TYPE = "ubuntu_pro"


def _tenant_scope() -> str:
    # pylint: disable=import-outside-toplevel
    from backend.persistence.tenant_context import get_active_tenant  # noqa: PLC0415

    tenant = get_active_tenant()
    return str(tenant) if tenant else "server"


def store(key: str, vault=None) -> str:
    """Put the key in OpenBAO; its path.  503 when OpenBAO cannot take it:
    the request is then not held, and nothing is sent."""
    try:
        client = vault or tenant_key_vault.vault_for_writes()
        stored = client.store_secret(
            secret_name=f"ubuntu-pro-hold/{uuid.uuid4()}",
            secret_data=key,
            secret_type=SECRET_TYPE,
            secret_subtype=_tenant_scope(),
        )
    except Exception as error:  # pylint: disable=broad-exception-caught
        logger.warning("Could not keep an Ubuntu Pro key in OpenBAO: %s", error)
        stored = None
    reference = stored.get("vault_path") if isinstance(stored, dict) else None
    if not reference:
        raise HTTPException(
            status_code=503,
            detail=openbao_health.explain(
                _(
                    "The key could not be kept in OpenBAO while the enrollment "
                    "waits for a second approver"
                )
            ),
        )
    return reference


def read(reference: str, vault=None) -> str:
    """The key the held request refers to (409 when it is gone)."""
    if tenant_secret_scope.is_foreign(reference):
        raise HTTPException(
            status_code=403, detail=_("This key belongs to another tenant")
        )
    try:
        client = vault or tenant_key_vault.vault_for_reference(reference)
        stored = client.retrieve_secret(reference)
    except Exception as error:  # pylint: disable=broad-exception-caught
        logger.warning("Could not read a held Ubuntu Pro key: %s", error)
        stored = None
    content = stored.get("content") if isinstance(stored, dict) else None
    if not isinstance(content, str) or not content:
        # Down is not "gone": say so, and 503 (try again later), not 409.
        down = openbao_health.outage_detail() if stored is None else None
        raise HTTPException(
            status_code=503 if down else 409,
            detail=down or _("OpenBAO no longer holds the key of this enrollment"),
        )
    return content


def delete(reference: Optional[str], vault=None) -> None:
    """Remove the key; logged, never raised."""
    if not reference:
        return
    try:
        client = vault or tenant_key_vault.vault_for_reference(reference)
        client.delete_secret(reference)
    except Exception as error:  # pylint: disable=broad-exception-caught
        logger.warning("Could not delete a held Ubuntu Pro key: %s", error)
