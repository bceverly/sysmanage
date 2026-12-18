# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
# pylint: skip-file
# Test cases for .semgrep/codebase.yml: a router that authenticates every
# route through its own dependencies needs nothing on each route.
from fastapi import APIRouter, Depends

from backend.auth.auth_bearer import JWTBearer

router = APIRouter(prefix="/api", dependencies=[Depends(JWTBearer())])


# ok: sysmanage-route-without-auth
@router.get("/hosts")
async def list_hosts():
    return []
