# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Point an Alpine host's ``apk`` at a SysManage mirror, and back -- 28.16 G15.

Alpine known versions are seeded and ``apk`` mirrors sync, but the default
mirror was never applied: the dispatch tables had no ``apk`` entry and the
engine has no apk default-mirror builders.  The engine's builders are used
when it provides them (``build_apk_apply_default_mirror_plan`` /
``build_apk_revert_default_mirror_plan``); otherwise these plans are used.

One SysManage mirror is one Alpine repository (``main`` or ``community`` of a
release), served at ``<url>/<arch>/APKINDEX.tar.gz`` -- the layout ``apk``
reads from a repositories line.  So the apply plan keeps the host's
``/etc/apk/repositories`` (a copy is saved once), comments out the upstream
line(s) for that same repository and adds the mirror's URL; the other
repositories (community, testing, local ones) stay as they are.  Revert puts
the saved copy back.

The agent on Alpine runs as root; steps carry ``sudo: True`` (the plan
executor prefixes ``sudo -n`` only for an unprivileged agent) rather than a
literal ``sudo`` Alpine does not ship.
"""

import re
from typing import Any, Dict

REPOSITORIES = "/etc/apk/repositories"
SAVED_COPY = "/etc/apk/repositories.sysmanage-orig"
_MARK = "#sysmanage-mirror# "
_REPO_NAME = re.compile(r"^[A-Za-z0-9._-]+\Z")


def _repo_of(upstream_url: str) -> str:
    """The repository a mirror carries: the last path part of its upstream
    URL (``.../alpine/v3.22/main`` -> ``main``); ``main`` when unknown."""
    name = (upstream_url or "").rstrip("/").rsplit("/", 1)[-1]
    return name if _REPO_NAME.match(name) else "main"


def _step(argv, description: str, ignore_errors: bool = False, timeout: int = 30):
    return {
        "argv": argv,
        "sudo": True,
        "timeout": timeout,
        "ignore_errors": ignore_errors,
        "description": description,
    }


def build_apk_apply_default_mirror_plan(
    mirror_url: str, upstream_url: str
) -> Dict[str, Any]:
    """The plan that re-points the host's ``apk`` repository at the mirror."""
    if not mirror_url:
        raise ValueError("apk apply requires mirror_url")
    repo = _repo_of(upstream_url)
    url = mirror_url.rstrip("/")
    escaped = re.escape(url).replace("|", r"\|")
    return {
        "action": "default_apply",
        "package_manager": "apk",
        "files": [],
        "commands": [
            # cp -n: the FIRST apply saves the host's own file; a later
            # re-point must not overwrite it with an already-edited copy.
            _step(["cp", "-n", REPOSITORIES, SAVED_COPY], "save apk repositories"),
            # Drop an earlier copy of this mirror's line (re-apply is a no-op).
            _step(
                ["sed", "-i", "-e", rf"\|^{escaped}/*$|d", REPOSITORIES],
                "remove a previous mirror line",
            ),
            # Comment out the upstream lines for the same repository.
            _step(
                [
                    "sed",
                    "-i",
                    "-E",
                    "-e",
                    rf"s|^([^#].*/{re.escape(repo)}/*)$|{_MARK}\1|",
                    REPOSITORIES,
                ],
                f"disable the upstream {repo} repository",
            ),
            _step(["sed", "-i", "-e", f"$a {url}", REPOSITORIES], "add the mirror"),
            _step(
                ["apk", "update"],
                "refresh apk metadata from the mirror",
                ignore_errors=True,
                timeout=120,
            ),
        ],
    }


def build_apk_revert_default_mirror_plan() -> Dict[str, Any]:
    """The plan that restores the host's own ``/etc/apk/repositories``."""
    return {
        "action": "default_revert",
        "package_manager": "apk",
        "files": [],
        "commands": [
            _step(
                ["cp", "-f", SAVED_COPY, REPOSITORIES],
                "restore apk repositories",
                ignore_errors=True,
            ),
            _step(["rm", "-f", SAVED_COPY], "remove the saved copy", True),
            _step(
                ["apk", "update"],
                "refresh apk metadata from upstream",
                ignore_errors=True,
                timeout=120,
            ),
        ],
    }


def apply_plan(engine: Any, mirror_url: str, upstream_url: str) -> Dict[str, Any]:
    """The engine's apk apply builder when it has one, else this module's."""
    builder = getattr(engine, "build_apk_apply_default_mirror_plan", None)
    if callable(builder):
        return builder(mirror_url)
    return build_apk_apply_default_mirror_plan(mirror_url, upstream_url)


def revert_plan(engine: Any) -> Dict[str, Any]:
    """The engine's apk revert builder when it has one, else this module's."""
    builder = getattr(engine, "build_apk_revert_default_mirror_plan", None)
    if callable(builder):
        return builder()
    return build_apk_revert_default_mirror_plan()
