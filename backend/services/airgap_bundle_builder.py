# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Air-gap install bundle build runner.

Runs ``scripts/buildAirGapBundle.sh server|agent`` as a background
subprocess and reports progress through the ``airgap_bundle`` table.
Designed to be invoked from the bundle API endpoint as a fire-and-
forget thread so the API call returns immediately with a job id.

The actual build is slow -- Docker container per Linux distro, pip
wheel compilation, ISO generation.  Expect 5-30 minutes depending on
how many platforms are enabled.  The caller polls the row's
``status`` (or watches the build log) for progress.
"""

import logging
import os
import shutil
import subprocess  # nosec B404  # intentional: we exec the bundled build script (path + arg fully controlled below)
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from sqlalchemy.orm import sessionmaker

from backend.i18n import N_
from backend.persistence import db, models

logger = logging.getLogger(__name__)

# Stored in the bundle's error_message and translated when it is read
# (backend.i18n.stored_message); the detail goes to the server log.
_NO_SCRIPT = N_(
    "The air-gap build script is not installed on this server. The server log has the details."
)
_NOT_STARTED = N_(
    "The air-gap build script could not be started. The server log has the details."
)
_NO_ISO = N_(
    "The air-gap build finished without producing its disc image. The server log has the details."
)

# Where built ISOs live on the sysmanage server.  Owned by the
# sysmanage system user; the postinst should chown -R sysmanage:sysmanage
# this directory.
BUNDLE_DIR = Path("/var/lib/sysmanage/airgap-bundles")

# Serialize bundle builds across the whole process.  Each build spins up
# a Docker container per platform, downloads full dependency closures,
# and assembles a multi-GB ISO; running several at once (e.g. an operator
# kicking off server + agent + proplus together) multiplies peak memory
# and disk and OOM-kills the backend that launched them.  A plain
# module-level lock makes concurrent build requests queue and run one at
# a time -- the extra daemon threads just block until their turn.
_BUILD_LOCK = threading.Lock()

# Where the build script lives relative to the repo root / install root.
# In a /opt/sysmanage install the script is at /opt/sysmanage/scripts/...;
# in a dev tree it's relative to the cwd.  Resolve dynamically.
_SCRIPT_NAMES = (
    "/opt/sysmanage/scripts/buildAirGapBundle.sh",
    "scripts/buildAirGapBundle.sh",
)


def _resolve_script() -> Optional[Path]:
    for candidate in _SCRIPT_NAMES:
        p = Path(candidate)
        if p.is_file() and os.access(p, os.X_OK):
            return p
    return None


def _now_naive_utc() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _make_session():
    return sessionmaker(autocommit=False, autoflush=False, bind=db.get_engine())


def _update_bundle(bundle_id: uuid.UUID, **fields) -> None:
    """Update an airgap_bundle row in its own short-lived session.

    Spawned threads can't safely share the request-scoped session, so
    every state transition opens a new session.
    """
    session_local = _make_session()
    with session_local() as session:
        row = (
            session.query(models.AirGapBundle)
            .filter(models.AirGapBundle.id == bundle_id)
            .first()
        )
        if row is None:
            logger.warning("airgap_bundle %s vanished mid-build", bundle_id)
            return
        for key, value in fields.items():
            setattr(row, key, value)
        session.commit()


def _run_build(bundle_id: uuid.UUID, product: str) -> None:
    """Subprocess runner.  Runs in a background thread."""
    script = _resolve_script()
    if script is None:
        logger.error(
            "air-gap bundle %s: no build script in %s",
            bundle_id,
            ", ".join(_SCRIPT_NAMES),
        )
        _update_bundle(
            bundle_id,
            status=models.BUNDLE_STATUS_FAILED,
            completed_at=_now_naive_utc(),
            error_message=_NO_SCRIPT,
        )
        return

    # Only one build at a time -- see _BUILD_LOCK.  Extra concurrent
    # build requests (their own daemon threads) block here until the
    # in-flight build finishes, instead of all running at once and
    # exhausting memory/disk.
    with _BUILD_LOCK:
        _execute_build(bundle_id, product, script)


def _cleanup_staging(staging: Path) -> None:
    """Remove a build's staging tree.  Docker writes into it as root, so a
    plain rmtree fails on those files -- fall back to a throwaway container
    that chowns the tree back to us, then remove it.  Best-effort."""
    if not staging.exists():
        return
    try:
        shutil.rmtree(staging)
        return
    except OSError:
        pass
    try:
        subprocess.run(  # nosec B603 B607  # fixed docker argv for staging cleanup
            [
                "docker",
                "run",
                "--rm",
                "-v",
                f"{staging}:/work",
                "alpine:3.22",
                "sh",
                "-c",
                f"chown -R {os.getuid()}:{os.getgid()} /work",
            ],
            check=False,
            timeout=120,
        )
    except (OSError, subprocess.SubprocessError):
        # Best-effort ownership fix-up: a failure here must not abort teardown --
        # the staging dir is removed unconditionally just below regardless.
        pass
    shutil.rmtree(staging, ignore_errors=True)


def _execute_build(bundle_id: uuid.UUID, product: str, script: Path) -> None:
    """Run the build script + record the result.  Holds ``_BUILD_LOCK``."""
    BUNDLE_DIR.mkdir(parents=True, exist_ok=True)
    log_path = BUNDLE_DIR / f"{bundle_id}.log"
    iso_path = BUNDLE_DIR / f"sysmanage-{product}-bundle-{bundle_id}.iso"
    # The build script writes the upstream release version (e.g.
    # "2.4.0.2") to this file once it has resolved the package
    # source.  We read it back after the run to stamp the bundle row.
    version_path = BUNDLE_DIR / f"{bundle_id}.version"

    _update_bundle(
        bundle_id,
        status=models.BUNDLE_STATUS_BUILDING,
        started_at=_now_naive_utc(),
        log_path=str(log_path),
    )

    # Stage UNDER /var/lib/sysmanage (BUNDLE_DIR), NOT the script's default
    # /var/tmp.  The backend runs as a systemd service with PrivateTmp=yes,
    # so its /tmp and /var/tmp are a private namespace -- but the docker
    # daemon bind-mounts the HOST's /var/tmp.  A staging path under /var/tmp
    # therefore resolves to two different directories: the per-distro
    # containers write their wheels/deps into the host view, while the
    # backend reads its private view and finds nothing ("0 deps + 0 wheels"
    # -> hollow ISO).  BUNDLE_DIR is a normal shared path, so the bind mount
    # and the backend see the same files.
    staging_dir = BUNDLE_DIR / f".staging-{bundle_id}"
    staging_dir.mkdir(parents=True, exist_ok=True)

    env = os.environ.copy()
    env["DEST_DIR"] = str(BUNDLE_DIR)
    env["STAGING_DIR"] = str(staging_dir)
    env["BUNDLE_VERSION_FILE"] = str(version_path)
    # Override the script's hardcoded output filename so concurrent
    # builds don't collide.  The script's default is
    # sysmanage-<product>-bundle.iso; we rename after the run.
    try:
        with open(log_path, "wb") as log_f:
            proc = subprocess.run(  # nosec B603  # args are fully controlled
                [str(script), product],
                stdout=log_f,
                stderr=subprocess.STDOUT,
                env=env,
                check=False,
            )
    except OSError:
        logger.exception("air-gap bundle %s: the build script did not start", bundle_id)
        _cleanup_staging(staging_dir)
        _update_bundle(
            bundle_id,
            status=models.BUNDLE_STATUS_FAILED,
            completed_at=_now_naive_utc(),
            error_message=_NOT_STARTED,
        )
        return

    # The ISO is written to DEST_DIR (BUNDLE_DIR), not the staging tree, so
    # the staging tree is safe to remove now regardless of the outcome.
    _cleanup_staging(staging_dir)

    if proc.returncode != 0:
        # Pull the last 200 chars of the log as the error preview.
        try:
            tail = log_path.read_bytes()[-1024:].decode("utf-8", errors="replace")
        except OSError:
            tail = ""
        _update_bundle(
            bundle_id,
            status=models.BUNDLE_STATUS_FAILED,
            completed_at=_now_naive_utc(),
            error_message=f"buildAirGapBundle.sh exited {proc.returncode}.\n{tail}",
        )
        return

    # Script writes to DEST_DIR/sysmanage-<product>-bundle.iso (its
    # default name).  Rename to a per-bundle id so multiple bundles
    # can coexist on disk.
    default_iso = BUNDLE_DIR / f"sysmanage-{product}-bundle.iso"
    if default_iso.is_file():
        default_iso.replace(iso_path)
    if not iso_path.is_file():
        logger.error(
            "air-gap bundle %s: the build passed but %s is missing", bundle_id, iso_path
        )
        _update_bundle(
            bundle_id,
            status=models.BUNDLE_STATUS_FAILED,
            completed_at=_now_naive_utc(),
            error_message=_NO_ISO,
        )
        return

    version: Optional[str] = None
    if version_path.is_file():
        try:
            version = version_path.read_text(encoding="utf-8").strip() or None
        except OSError:
            version = None
        # Tidy up -- the per-bundle version marker file is consumed.
        try:
            version_path.unlink()
        except OSError:
            # Already gone / not writable -- harmless; the marker is transient.
            pass

    _update_bundle(
        bundle_id,
        status=models.BUNDLE_STATUS_READY,
        completed_at=_now_naive_utc(),
        file_path=str(iso_path),
        size_bytes=iso_path.stat().st_size,
        version=version,
    )
    logger.info(
        "airgap_bundle %s ready at %s (version=%s)", bundle_id, iso_path, version
    )


def start_build(bundle_id: uuid.UUID, product: str) -> None:
    """Kick off a build in a background thread and return immediately."""
    thread = threading.Thread(
        target=_run_build,
        args=(bundle_id, product),
        name=f"airgap-bundle-{bundle_id}",
        daemon=True,
    )
    thread.start()
