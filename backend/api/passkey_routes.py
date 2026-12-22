# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Every passkey (WebAuthn / FIDO2) route, as one router to register.

/api/auth/passkeys* (the Profile page), /api/auth/mfa/passkey/* (the second
factor), /api/auth/passkey/login/* (passwordless sign-in),
/api/settings/passkeys and /api/settings/sign-in-factors* (administrators).
"""

from fastapi import APIRouter

from backend.api import passkey_admin, passkey_login, passkeys

router = APIRouter()
router.include_router(passkey_login.router)
router.include_router(passkeys.router)
router.include_router(passkey_admin.router)
