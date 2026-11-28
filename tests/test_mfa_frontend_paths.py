# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The web UI's MFA calls reach real routes.

The MFA routes are deliberately unversioned (``/api/auth/mfa/*``,
``/api/settings/mfa``; see ``route_registration``).  The UI once called them
under ``/api/v1`` -- every call a 404, so nobody could enroll ("Could not
start enrollment") and an enrolled user could not finish signing in.
"""

import re
from pathlib import Path

from backend.main import app

ROOT = Path(__file__).resolve().parent.parent
FILES = ("frontend/src/Services/mfa.ts", "frontend/src/Pages/Login.tsx")
LITERAL = re.compile(r"""['"`](/api/[A-Za-z0-9/_-]*mfa[A-Za-z0-9/_-]*)['"`]""")


def _routes():
    return {getattr(r, "path", None) for r in app.routes}


def test_every_mfa_path_the_ui_calls_exists():
    routes = _routes()
    called = {m for f in FILES for m in LITERAL.findall((ROOT / f).read_text())}
    assert (
        len(called) >= 7
    ), called  # status, enroll x2, disable, codes, settings, verify
    missing = sorted(p for p in called if p not in routes)
    assert not missing, missing
