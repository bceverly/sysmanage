# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The macOS Full Disk Access profile, for an MDM (ROADMAP 28.17).

``GET /api/v1/macos/full-disk-access-profile`` downloads the
``.mobileconfig`` (services/macos_fda_profile.py): the release's signed copy
when installed on this server, else the same profile unsigned.
``GET /api/v1/macos/full-disk-access-profile/info`` says which, and what it
grants.  Downloadable from a Mac's host page and the Backups page.  Nothing
secret is in it (paths, identifiers and the public Team ID), so any signed-in
user may fetch it.  Mounted through backups_equip.router (its JWTBearer
dependency applies).
"""

from typing import Any, Dict

from fastapi import APIRouter, Depends, Response

from backend.auth.auth_bearer import require_authenticated_user
from backend.services import macos_fda_profile as fda

router = APIRouter()

PATH = "/macos/full-disk-access-profile"


@router.get(PATH)
def download_profile(_current_user=Depends(require_authenticated_user)) -> Response:
    """The profile file, as an attachment."""
    answer = fda.profile()
    return Response(
        content=answer["content"],
        media_type=fda.MEDIA_TYPE,
        headers={
            "Content-Disposition": f'attachment; filename="{fda.FILENAME}"',
            "X-SysManage-Profile-Signed": "true" if answer["signed"] else "false",
            "Cache-Control": "no-store",
        },
    )


@router.get(PATH + "/info")
def profile_info(
    _current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    """Whether the served profile is signed, the Team ID and the programs."""
    return {
        "signed": fda.signed_profile() is not None,
        "team_id": fda.TEAM_ID,
        "filename": fda.FILENAME,
        "signed_path": fda.SIGNED_PROFILE,
        "programs": [
            {key: program[key] for key in ("name", "path", "identifier", "requirement")}
            for program in fda.programs()
        ],
    }
