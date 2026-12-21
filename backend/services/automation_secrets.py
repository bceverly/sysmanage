# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Where the Pro+ automation engine keeps a ``secret`` parameter's value
(ROADMAP 28.5, Bryan's decision 2026-12-21).

The engine's scripts, runs and schedules are in the database now, shared by
every server worker; a secret never goes there in clear.  What holds one --
a script's secret defaults, a schedule's secret values, the rendered script
of a run waiting for a second person -- is written here, to OpenBAO in the
tenant's own mount (``tenant_key_vault``, as the Ubuntu Pro key of a held
enrollment is), and the row keeps only the path.  The engine deletes it when
it is no longer needed: a held run's when the run is sent, rejected or
expires; a script's or schedule's when it is replaced or deleted.  A delete
OpenBAO refuses (it is down) is kept by path and retried in the background
(``automation_secret_deletes``).

Handed to the engine as ``services.automation_secrets`` (``proplus_services``).
Values go in and come out as a JSON object; they are never logged.
"""

import json
import logging
import uuid
from typing import Any, Dict, Optional

from backend.services import (
    automation_secret_deletes,
    tenant_key_vault,
    tenant_secret_scope,
)

logger = logging.getLogger(__name__)

SECRET_TYPE = "automation"  # nosec B105  # the OpenBAO path segment, not a secret


class Unavailable(Exception):
    """OpenBAO could not keep or give back the values."""


def _tenant_scope() -> str:
    # pylint: disable=import-outside-toplevel
    from backend.persistence.tenant_context import get_active_tenant  # noqa: PLC0415

    tenant = get_active_tenant()
    return str(tenant) if tenant else "server"


def put(values: Dict[str, Any], vault=None) -> str:
    """Keep ``values`` in OpenBAO; their path.  ``Unavailable`` when OpenBAO
    cannot take them (the caller then stores nothing)."""
    try:
        client = vault or tenant_key_vault.vault_for_writes()
        stored = client.store_secret(
            secret_name=f"automation/{uuid.uuid4()}",
            secret_data=json.dumps(values),
            secret_type=SECRET_TYPE,
            secret_subtype=_tenant_scope(),
        )
    except Exception as error:  # pylint: disable=broad-exception-caught
        logger.warning(
            "Could not keep automation parameter values in OpenBAO: %s",
            type(error).__name__,
        )
        stored = None
    reference = stored.get("vault_path") if isinstance(stored, dict) else None
    if not reference:
        raise Unavailable("OpenBAO could not keep the values")
    return reference


def get(reference: str, vault=None) -> Dict[str, Any]:
    """The values kept at ``reference``.  ``Unavailable`` when they are gone,
    OpenBAO cannot be read, or the path is another tenant's."""
    if not reference or tenant_secret_scope.is_foreign(reference):
        raise Unavailable("not this tenant's")
    try:
        client = vault or tenant_key_vault.vault_for_reference(reference)
        stored = client.retrieve_secret(reference)
    except Exception as error:  # pylint: disable=broad-exception-caught
        logger.warning(
            "Could not read automation parameter values from OpenBAO: %s",
            type(error).__name__,
        )
        stored = None
    content = stored.get("content") if isinstance(stored, dict) else None
    try:
        values = json.loads(content) if isinstance(content, str) else None
    except ValueError:
        values = None
    if not isinstance(values, dict):
        raise Unavailable("OpenBAO no longer holds the values")
    return values


def try_delete(reference: str, vault=None) -> Optional[str]:
    """Delete the values at ``reference``: None when OpenBAO no longer holds
    them (deleted now, or already gone), else the error's class name.
    Never raises."""
    try:
        client = vault or tenant_key_vault.vault_for_reference(reference)
        client.delete_secret(reference)
    except Exception as error:  # pylint: disable=broad-exception-caught
        if getattr(error, "status_code", None) == 404:
            return None  # already gone
        return type(error).__name__
    return None


def delete(reference: Optional[str], vault=None) -> None:
    """Remove the values; never raised.  When OpenBAO cannot delete them now
    the path (never the values) is kept and retried in the background
    (``automation_secret_deletes``)."""
    if not reference or tenant_secret_scope.is_foreign(reference):
        return
    failure = try_delete(reference, vault=vault)
    if failure is None:
        return
    logger.warning(
        "Could not delete automation parameter values from OpenBAO (%s); "
        "kept to retry",
        failure,
    )
    automation_secret_deletes.record(reference)
