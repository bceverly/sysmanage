# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Periodic orchestrator for ``AirgapIngestionRun`` lifecycle (repository side).

This is the repository-half mirror of ``airgap_run_tick`` (the
collector orchestrator).  The Pro+ ``airgap_repository_engine``'s
``POST /airgap/repository/ingest`` route inserts a row at
``status=QUEUED`` and walks away -- historically nothing drove it
forward, so a freshly-transferred ISO sat at QUEUED forever (the exact
gap the collector had before its orchestrator was built).

This module is that worker.  Pattern mirrors ``airgap_run_tick``: a
30-second async loop, one tick per iteration, never lets a single
failure poison the loop.

Lifecycle the tick + result handler drive:

    QUEUED        → dispatch a mount plan (loop-mount the ISO read-only
                    + cat the embedded ``/manifest.json``) to the
                    repository host's agent.  Status → VERIFYING_SIG.
    VERIFYING_SIG → (no tick action; waiting on the mount agent result)
    VERIFIED      → dispatch a copy plan (rsync the mounted payload into
                    the local mirror tree + unmount).  Status → COPYING.
    COPYING       → (no tick action; waiting on the copy agent result)
    COMPLETE / FAILED → terminal.

The agent-result transitions live in
``proplus_dispatch._apply_airgap_ingest_result``, which calls
``process_mount_result`` / ``process_copy_result`` below:

  * mount result  → verify the embedded signed manifest against the
                    trusted-collector keyring (``verify_signed_envelope``
                    by signer fingerprint).  On success record the
                    provenance + set VERIFIED; on failure set FAILED.
                    Verification happens here (not in the tick) because
                    the mount outcome is where the manifest bytes land.
  * copy result   → set COMPLETE, capture rsync file/byte counts, and
                    register per-distro ``AirgapLocalRepository`` rows
                    from the verified manifest's ``targets``.

Trust model (v1): the signed manifest proves the media came from a
trusted collector (the only key on the repository's keyring is the one
embedded into the bundle at build time).  Per-package integrity is
provided by the mirror's own upstream-signed ``Release`` / ``repodata``
metadata, which apt/dnf verify at client ``update`` time -- so we do not
re-hash every payload file here.  Per-file hash re-verification (using
the manifest's ``files`` list) and disc-aware multi-disc merge are
documented hardening follow-ups.

Single-box assumption: the mount/copy plans run on the Host registered
with this server's own hostname (``_find_repository_host``).  The
canonical repository deployment is a single air-gapped box that both
runs sysmanage and holds the transferred media.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import posixpath
import re
import socket
import threading
from datetime import datetime, timezone

from backend.config import config as config_module
from backend.licensing.module_loader import module_loader
from backend.persistence import models
from backend.persistence.db import get_db
from backend.services import airgap_paths
from backend.startup.tick_runner import run_periodic

logger = logging.getLogger(__name__)

TICK_INTERVAL_SECONDS = 30
ERROR_BACKOFF_SECONDS = 30

# Lifecycle constants -- single source of truth shared with the result
# handler so both agree on the legal status strings.
STATUS_QUEUED = "QUEUED"
STATUS_VERIFYING_SIG = "VERIFYING_SIG"
STATUS_VERIFIED = "VERIFIED"
STATUS_COPYING = "COPYING"
STATUS_COMPLETE = "COMPLETE"
STATUS_FAILED = "FAILED"

# Where the ISO is loop-mounted and where the verified payload is
# rsynced.  Match the constants the engine's ``build_ingestion_plan``
# baked in so a repository configured by either path lines up.
MOUNT_POINT = "/mnt/sysmanage-airgap-ingest"
MANIFEST_NAME = "/manifest.json"
UMOUNT_ISO_KEY = "engine.airgap_repository.cmd.umount_iso"
# Per platform, the tree that platform's nginx serves at /airgap-repo/.
REPO_ROOT = airgap_paths.repo_root()

# rsync --stats parse (same two reliably-parseable lines the mirror
# snapshot path keys off; commas stripped before int()).
_RSYNC_FILES_RE = re.compile(r"Number of files:\s*([\d,]+)")
_RSYNC_BYTES_RE = re.compile(r"Total file size:\s*([\d,]+)\s+bytes")


def _now_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ---------------------------------------------------------------------------
# Host resolution
# ---------------------------------------------------------------------------
def _find_repository_host(db) -> "models.Host | None":
    """Return the Host row this repository's ingest plans dispatch to.

    Same FQDN-then-hostname match the collector orchestrator uses: the
    repository server is the box holding the media, so we dispatch to
    the Host registered with this server's own hostname.  Returns None
    when neither matches -- the caller marks the run FAILED with a clear
    message rather than dispatching into the void.
    """
    fqdn = socket.getfqdn()
    bare = socket.gethostname()
    host = db.query(models.Host).filter(models.Host.fqdn == fqdn).first()
    if host is not None:
        return host
    return db.query(models.Host).filter(models.Host.fqdn == bare).first()


# ---------------------------------------------------------------------------
# Plan builders
# ---------------------------------------------------------------------------
def _cmd(argv, timeout, ignore_errors, description, desc_key):
    return {
        "argv": argv,
        "timeout": timeout,
        "ignore_errors": ignore_errors,
        "description": description,
        "description_key": desc_key,
        "description_params": {},
    }


def _is_block_device_path(iso_path: str) -> bool:
    """True when the ingest source is a block device node (optical /
    USB media) rather than an ISO *file*.  Device-based import (insert /
    burn the disc, pick the drive in the UI) passes ``/dev/sr0`` etc.;
    file-based import passes a path under the repo's incoming dir.
    """
    return bool(iso_path) and iso_path.startswith("/dev/")


def _manifest_copy_dir(run_id) -> str:
    """Where the mount plan leaves this ingest's manifest for the server."""
    return posixpath.join(posixpath.dirname(REPO_ROOT), "airgap-ingest", str(run_id))


def _build_mount_plan(iso_path: str, run_id=None) -> dict:
    """Mount the ingest media read-only and read its embedded manifest.

    Handles both sources:
      * an ISO *file*  → ``mount -o loop,ro`` (loop-back the file).
      * a block device → ``mount -o ro`` (mount the optical/USB node
        directly; a loop device would be wrong/refused for a real block
        device).

    A leading best-effort ``umount`` clears any stale mount left by a
    prior failed ingest (so the fresh ``mount`` to the same point never
    fails with "busy").  The final ``cat`` returns ``/manifest.json``'s
    bytes in the command result's stdout -- that's what the mount result
    handler verifies against the keyring.  ``cat`` runs WITHOUT sudo:
    the manifest is world-readable, so no privileged read is needed (and
    none is granted in sudoers).

    Before it, the manifest is also copied off the disc into a folder of
    this ingest's own (``_manifest_copy_dir``), because the agent returns
    only the last 2,000 characters of output and a manifest listing the
    SysManage tools for two targets is already longer.  The server cannot
    read the disc itself: the agent's unit has a private mount namespace
    (PrivateTmp), so its mount is invisible outside it, while
    ``/var/lib/sysmanage`` is the same directory everywhere (2026-11-13).
    """
    mount_opts = "ro" if _is_block_device_path(iso_path) else "loop,ro"
    return {
        "commands": [
            _cmd(
                # Air-gap ingest plan for the agent on this repository server's own host.
                # nosemgrep: sysmanage-direct-sudo -- fixed argv; MOUNT_POINT constant
                ["sudo", "umount", MOUNT_POINT],
                60,
                True,
                "unmount any stale ingest media",
                UMOUNT_ISO_KEY,
            ),
            _cmd(
                # nosemgrep: sysmanage-direct-sudo -- fixed argv; MOUNT_POINT constant
                ["sudo", "mkdir", "-p", MOUNT_POINT],
                60,
                False,
                "create ISO mount point",
                "engine.airgap_repository.cmd.create_mount_point",
            ),
            _cmd(
                # iso_path is a drive node from list_block_devices (set_import_device).
                # nosemgrep: sysmanage-direct-sudo -- iso_path checked by set_import_device
                ["sudo", "mount", "-o", mount_opts, iso_path, MOUNT_POINT],
                120,
                False,
                "mount ingest media read-only",
                "engine.airgap_repository.cmd.mount_iso",
            ),
            *_manifest_copy_commands(run_id),
            _cmd(
                ["cat", MOUNT_POINT + MANIFEST_NAME],
                60,
                False,
                "read embedded manifest",
                "engine.airgap_repository.cmd.read_manifest",
            ),
        ]
    }


def _manifest_copy_commands(run_id) -> list:
    """Copy the disc's manifest where the server can read it (best-effort:
    the agent's output still carries a short one)."""
    if run_id is None:
        return []
    folder = _manifest_copy_dir(run_id)
    return [
        _cmd(
            # Air-gap ingest plan for the agent on this repository server's own host.
            # nosemgrep: sysmanage-direct-sudo -- path from the run's uuid only
            ["sudo", "mkdir", "-p", folder],
            60,
            True,
            "create the manifest folder",
            "engine.airgap_repository.cmd.create_mount_point",
        ),
        _cmd(
            # nosemgrep: sysmanage-direct-sudo -- constant source, run-uuid folder
            ["sudo", "rsync", MOUNT_POINT + MANIFEST_NAME, folder + "/"],
            60,
            True,
            "copy the embedded manifest",
            "engine.airgap_repository.cmd.read_manifest",
        ),
    ]


def _disc_number(envelope, key: str):
    """``disc_index`` / ``disc_count`` from the manifest envelope, or None."""
    value = envelope.get(key) if isinstance(envelope, dict) else None
    return value if isinstance(value, int) and value > 0 else None


# A disc of a set carries whole ``<distro>/<version>`` trees (the collector
# packs targets whole), so its copy protects every tree of those two levels
# from deletion: what it carries is still mirrored exactly, inside, and what
# the set's other discs brought stays.
_SET_PROTECT = ["--filter=P /*", "--filter=P /*/*"]


def _build_copy_plan(disc_count=None, run_id=None) -> dict:
    """rsync the verified payload into the local mirror tree, then unmount.

    ``--delete-after`` makes the local tree a faithful mirror of the
    media (stale packages removed).  A disc of a set of two or more
    (``disc_count`` > 1) is merged instead: deletion stays inside the
    ``<distro>/<version>`` trees it carries, so ingesting disc 2 never
    removes disc 1's mirrors.  ``--stats`` lets the copy-result
    handler record file/byte counts.  The trailing ``umount`` is
    ignore-errors so a transient busy-unmount doesn't fail an otherwise
    successful ingest (the next mount's leading umount cleans up).
    """
    return {
        "commands": [
            _cmd(
                # Air-gap ingest plan for the agent on this repository server's own host.
                # nosemgrep: sysmanage-direct-sudo -- fixed argv; REPO_ROOT constant
                ["sudo", "mkdir", "-p", REPO_ROOT],
                60,
                False,
                "ensure repo root exists",
                "engine.airgap_repository.cmd.ensure_repo_root",
            ),
            _cmd(
                # nosemgrep: sysmanage-direct-sudo -- constant options and paths
                [
                    "sudo",
                    "rsync",
                    "-a",
                    "--delete-after",
                    *(_SET_PROTECT if (disc_count or 1) > 1 else []),
                    "--stats",
                    MOUNT_POINT + "/",
                    REPO_ROOT + "/",
                ],
                7200,
                False,
                "rsync verified payload to repo root",
                "engine.airgap_repository.cmd.rsync_payload",
            ),
            _cmd(
                # nosemgrep: sysmanage-direct-sudo -- fixed argv; MOUNT_POINT constant
                ["sudo", "umount", MOUNT_POINT],
                60,
                True,
                "umount ingest ISO",
                UMOUNT_ISO_KEY,
            ),
            *(
                [
                    _cmd(
                        # nosemgrep: sysmanage-direct-sudo -- path from the run's uuid only
                        ["sudo", "rm", "-rf", _manifest_copy_dir(run_id)],
                        60,
                        True,
                        "remove the manifest copy",
                        UMOUNT_ISO_KEY,
                    )
                ]
                if run_id is not None
                else []
            ),
        ]
    }


# ---------------------------------------------------------------------------
# Keyring + manifest verification (called from the mount result handler)
# ---------------------------------------------------------------------------
def load_trusted_keyring(keyring_dir: str) -> list:
    """Load every trusted-collector public key in ``keyring_dir``.

    Returns ``[(path, pem_str), ...]`` for files that look like PEM
    public keys (contain a ``PUBLIC KEY`` header).  Missing directory or
    unreadable files degrade to an empty/partial list rather than
    raising -- the caller turns "no keys" into a clear ingest failure.
    """
    keys: list = []
    try:
        names = sorted(os.listdir(keyring_dir))
    except OSError:
        return keys
    for name in names:
        if not name.endswith((".pem", ".pub", ".key", ".crt")):
            continue
        path = os.path.join(keyring_dir, name)
        try:
            with open(path, "r", encoding="utf-8") as fh:
                pem = fh.read()
        except OSError:
            continue
        if "PUBLIC KEY" in pem:
            keys.append((path, pem))
    return keys


def _pem_fingerprint(pem: str) -> str:
    """sha256 over the *canonical* SubjectPublicKeyInfo PEM bytes.

    Re-serializes the key through cryptography so the hash is byte-for-
    byte what the collector's ``sign_manifest`` computed
    (``sha256(public_bytes(PEM, SubjectPublicKeyInfo))``), regardless of
    trailing-whitespace differences in how the keyring file was stored.
    Used only to *order* keys for the verify loop; the signature check
    is the source of truth, so a "" return (unparseable) just deprioritises.
    """
    try:
        from cryptography.hazmat.primitives import (  # pylint: disable=import-outside-toplevel
            serialization,
        )

        pub = serialization.load_pem_public_key(
            pem.encode("utf-8") if isinstance(pem, str) else pem
        )
        canon = pub.public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        return hashlib.sha256(canon).hexdigest()
    except Exception:  # pylint: disable=broad-exception-caught
        return ""


def verify_envelope_against_keyring(engine, envelope, keyring_dir, strict) -> dict:
    """Verify a signed manifest envelope against the trusted keyring.

    Tries the fingerprint-matched key first (cheap optimization), then
    falls back to every other key -- the signature verification in
    ``engine.verify_signed_envelope`` is the real gate.  Returns the
    inner manifest dict on success.

    Raises the engine's ``MediaVerificationError`` when no trusted key
    validates the signature (or the keyring is empty), and re-raises
    ``StaleManifestError`` immediately (a too-new format is terminal --
    no other key would help; the operator must upgrade the repository).
    """
    mv_err = getattr(engine, "MediaVerificationError", ValueError)
    stale_err = getattr(engine, "StaleManifestError", None)

    keys = load_trusted_keyring(keyring_dir)
    if not keys:
        raise mv_err(
            f"no trusted collector public keys found in keyring '{keyring_dir}'; "
            "embed the collector's public key on the repository before ingesting media"
        )

    fp = envelope.get("signer_fingerprint") if isinstance(envelope, dict) else None
    ordered = sorted(
        keys, key=lambda kp: 0 if fp and _pem_fingerprint(kp[1]) == fp else 1
    )

    last_err = None
    for _path, pem in ordered:
        try:
            manifest = engine.verify_signed_envelope(envelope, pem, strict)
        except Exception as exc:  # pylint: disable=broad-exception-caught
            if stale_err is not None and isinstance(exc, stale_err):
                raise
            last_err = exc
            continue
        # This key's Ed25519 half verified: its ML-DSA-87 half (28.18) judges
        # the post-quantum signature.  A bad one refuses the media outright;
        # no other key may outvote it.
        _check_pq_or_refuse(envelope, pem, mv_err)
        return manifest
    raise mv_err(
        "no trusted collector key verified the manifest signature "
        f"(tried {len(ordered)} key(s)): {last_err}"
    )


def _check_pq_or_refuse(envelope, pem, mv_err) -> None:
    """Raise ``mv_err`` when the envelope's ML-DSA-87 signature is bad."""
    from backend.security.pq_cosign import (  # pylint: disable=import-outside-toplevel
        PQSignatureError,
    )
    from backend.services.airgap_signing_service import (  # pylint: disable=import-outside-toplevel
        check_pq_signature,
    )

    try:
        check_pq_signature(envelope, pem)
    except PQSignatureError as exc:
        raise mv_err(str(exc)) from exc


def _manifest_from_mount_outcome(outcome: dict, run_id=None):
    """Pull the embedded manifest envelope out of the mount plan result.

    Finds the ``cat .../manifest.json`` command in the per-command
    results and JSON-parses its stdout.  Returns the parsed envelope
    dict, or None when the command/stdout is missing or unparseable
    (caller turns that into a clear "is this a sysmanage air-gap ISO?"
    failure).
    """
    for cmd in outcome.get("commands") or []:
        argv = cmd.get("argv") or []
        if argv and str(argv[-1]).endswith("/manifest.json"):
            raw = (cmd.get("stdout") or "").strip()
            try:
                return json.loads(raw) if raw else _manifest_copy(run_id)
            except (ValueError, TypeError):
                return _manifest_copy(run_id)
    return None


# Larger than any real manifest (one per target, a few hundred bytes per
# tool file), small enough that a hostile disc cannot balloon the server.
_MANIFEST_MAX_BYTES = 16 * 1024 * 1024


def _manifest_copy(run_id):
    """The manifest the mount plan copied off the disc, or None.

    The agent returns only the last 2,000 characters of a command's
    output, and a manifest listing the SysManage tools for two targets is
    already longer (found 2026-11-13 ingesting a two-disc set: "could not
    read /manifest.json").  The ingest is single-box by design -- its plans
    run on this server's own host (``_find_repository_host``) -- so the
    copy is on this machine.  The signature is verified on what this
    returns exactly as on the agent's output.
    """
    if run_id is None:
        return None
    # The plan's path is POSIX (it runs on the agent); this read is on the
    # server, so the same folder is built with the server's own path rules.
    path = os.path.join(
        os.path.dirname(REPO_ROOT), "airgap-ingest", str(run_id), "manifest.json"
    )
    try:
        if os.path.getsize(path) > _MANIFEST_MAX_BYTES:
            logger.error("manifest copied off the ingest media is too large: %s", path)
            return None
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def _parse_rsync_int(stdout, pattern):
    """First capture group of ``pattern`` in ``stdout`` as an int, or None."""
    match = pattern.search(stdout)
    if not match:
        return None
    try:
        return int(match.group(1).replace(",", ""))
    except ValueError:
        return None


def _ingest_rsync_stats(outcome: dict) -> dict:
    """Parse file/byte counts from the copy plan's rsync ``--stats``."""
    result = {"files": None, "bytes": None}
    for cmd in outcome.get("commands") or []:
        argv = cmd.get("argv") or []
        if "rsync" not in " ".join(str(a) for a in argv):
            continue
        stdout = cmd.get("stdout") or ""
        files = _parse_rsync_int(stdout, _RSYNC_FILES_RE)
        if files is not None:
            result["files"] = files
        size = _parse_rsync_int(stdout, _RSYNC_BYTES_RE)
        if size is not None:
            result["bytes"] = size
    return result


# ---------------------------------------------------------------------------
# Result-side processors (invoked by proplus_dispatch with an open session)
# ---------------------------------------------------------------------------
def process_mount_result(_session, run, outcome) -> None:
    """Verify the mounted media's manifest; set VERIFIED or FAILED.

    Caller has already confirmed the mount plan *succeeded* and cleared
    ``worker_message_id``; this only handles the verify decision.  The
    caller commits.
    """
    engine = module_loader.get_module("airgap_repository_engine")
    if engine is None:
        _fail(run, "airgap_repository_engine not loaded; cannot verify ingest media")
        return

    envelope = _manifest_from_mount_outcome(outcome, run.id)
    if envelope is None:
        _fail(
            run,
            "could not read /manifest.json from the mounted media -- is this a "
            "sysmanage air-gap ISO?",
        )
        return

    keyring_dir = config_module.get_airgap_collector_public_key_dir()
    strict = config_module.is_airgap_verify_strict()
    try:
        manifest = verify_envelope_against_keyring(
            engine, envelope, keyring_dir, strict
        )
    except Exception as exc:  # pylint: disable=broad-exception-caught
        _fail(run, f"manifest verification failed: {exc}")
        return

    run.signer_fingerprint = (
        envelope.get("signer_fingerprint") if isinstance(envelope, dict) else None
    )
    run.manifest_format_version = manifest.get("format_version") or (
        envelope.get("format_version") if isinstance(envelope, dict) else None
    )
    run.collector_iso_label = manifest.get("iso_label")
    run.disc_index = _disc_number(envelope, "disc_index")
    run.disc_count = _disc_number(envelope, "disc_count")
    run.manifest_json = json.dumps(manifest, separators=(",", ":"))
    run.status = STATUS_VERIFIED
    run.error_message = None


def process_copy_result(session, run, outcome) -> None:
    """Finalize a successful copy: COMPLETE + counts + repo registration."""
    stats = _ingest_rsync_stats(outcome)
    if stats.get("files") is not None:
        run.file_count = stats["files"]
    if stats.get("bytes") is not None:
        run.byte_count = stats["bytes"]
    run.status = STATUS_COMPLETE
    run.completed_at = _now_naive()
    run.error_message = None
    _register_local_repositories(session, run)
    _build_tools_repositories(run)
    # A full catalog takes minutes to load (~650,000 rows): never in the
    # agent-result handler that finishes the ingest.
    threading.Thread(
        target=_load_security_catalog,
        args=(run.id, run.manifest_json),
        name=f"airgap-catalog-{run.id}",
        daemon=True,
    ).start()


def add_notice(run, code: str, params: dict) -> None:
    """One more thing this ingest found, for the Import panel (2026-11-24)."""
    try:
        found = json.loads(run.notices or "[]")
    except (TypeError, ValueError):
        found = []
    found.append({"code": code, "params": params})
    run.notices = json.dumps(found[-20:])


def _notice_later(run_id, code: str, params: dict) -> None:
    """A notice from the catalog thread, in a session of its own."""
    db = next(get_db())
    try:
        run = (
            db.query(models.AirgapIngestionRun)
            .filter(models.AirgapIngestionRun.id == run_id)
            .first()
        )
        if run is not None:
            add_notice(run, code, params)
            db.commit()
    except Exception:  # pylint: disable=broad-except
        db.rollback()
        logger.exception("could not record a notice on ingest %s", run_id)
    finally:
        db.close()


def _load_security_catalog(run_id, manifest_json) -> None:
    """The CVE and advisory catalog on the media, checked against the signed
    manifest and loaded into the shared tables; then every host's
    advisories recomputed (2026-11-23).  Never fails the ingest."""
    # pylint: disable=import-outside-toplevel
    from backend.persistence.partitions import shared_sessionmaker
    from backend.services import advisory_tick, airgap_catalog

    try:
        manifest = json.loads(manifest_json or "{}")
        path = airgap_catalog.find(REPO_ROOT, manifest)
    except Exception:  # pylint: disable=broad-except
        logger.exception("security catalog not checked for ingest %s", run_id)
        return
    if path is None:
        named = isinstance(manifest, dict) and isinstance(
            manifest.get("security_catalog"), dict
        )
        if named and os.path.exists(
            os.path.join(REPO_ROOT, airgap_catalog.CATALOG_DIR)
        ):
            _notice_later(run_id, "catalog_refused", {})
        return
    db = shared_sessionmaker()()
    try:
        loaded = airgap_catalog.ingest(db, path)
        db.commit()
        logger.info("air-gap ingest %s loaded the security catalog: %s", run_id, loaded)
    except Exception:  # pylint: disable=broad-except
        db.rollback()
        logger.exception("security catalog not loaded for ingest %s", run_id)
        _notice_later(run_id, "catalog_failed", {})
        return
    finally:
        db.close()
    _notice_later(run_id, "catalog_loaded", loaded)
    advisory_tick.recompute_now()


def _build_tools_repositories(run) -> None:
    """The SysManage tools on the media, checked against the signed manifest
    and served as signed repositories beside the mirrors (25.9).  Never fails
    the ingest: hosts keep their operating-system mirror either way."""
    # pylint: disable-next=import-outside-toplevel
    from backend.services import airgap_tools  # noqa: PLC0415

    try:
        manifest = json.loads(run.manifest_json or "{}")
        built = airgap_tools.build(
            REPO_ROOT, manifest if isinstance(manifest, dict) else {}
        )
        for result in built or []:
            if result.get("error"):
                add_notice(run, "tools_not_built", {
                    "distro": result.get("distro"), "version": result.get("version"),
                    "error": str(result.get("error"))[:300]})  # fmt: skip
    except Exception:  # pylint: disable=broad-exception-caught
        logger.exception(
            "SysManage tools repositories could not be built for ingest %s", run.id
        )


def _mirror_base_url() -> str:
    """Base URL air-gapped agents use to reach this repository's mirror.

    Host is this server's own name (single-box air-gap deploy serves the
    mirror from the same host that runs sysmanage); NOT ``localhost`` --
    other air-gapped agents have to resolve it.  Port 80: nginx is the only
    public listener and serves ``/airgap-repo/`` (and ``/airgap-tools/``)
    over plain HTTP there, the one thing its port-80 server does besides
    redirecting to TLS.  ``webui.port`` is the backend's own port behind
    nginx (3000 by default) and was used here until 2026-11-13: every
    repository's URL pointed at a port nothing outside could reach.
    """
    host = socket.getfqdn() or socket.gethostname()
    return f"http://{host}/airgap-repo"  # NOSONAR S5332 - air-gap LAN repo, no PKI in the enclave; agents fetch over http intentionally


# The package files each family's repository holds (apt is counted under
# its pool/).  Counting only .deb showed an Alpine mirror of 6.5 GB as 0
# packages (2026-11-25).
_PACKAGE_SUFFIXES = (
    ".deb",
    ".apk",
    ".rpm",
    ".pkg.tar.zst",
    ".pkg.tar.xz",
    ".pkg",
    ".tgz",
)


def _count_packages(top: str, suffixes=_PACKAGE_SUFFIXES) -> int:
    count = 0
    for _root, _dirs, files in os.walk(top):
        count += sum(1 for f in files if f.endswith(suffixes))
    return count


def _discover_apt_root(distro: str, version: str):
    """Locate the real apt repo root for a copied target and count its
    packages.

    The collector mirrors with ``apt-mirror``, whose on-disk layout
    nests the serveable tree under ``mirror/<upstream-host>/<path>`` (a
    metadata-only ``skel/`` sits alongside it).  Rather than assume a
    flat tree, find the directory that holds BOTH ``dists/`` and
    ``pool/`` -- that's the apt root.  Returns
    ``(relpath_from_REPO_ROOT, deb_count)``; a tree with no apt root (an
    apk, rpm or BSD mirror) is ``(None, package_count)`` and the caller
    serves it from ``<distro>/<version>``; no tree at all is
    ``(None, None)``.
    """
    base = os.path.join(REPO_ROOT, distro, version)
    if not os.path.isdir(base):
        return None, None
    apt_root = None
    for root, dirs, _files in os.walk(base):
        if "dists" in dirs and "pool" in dirs:
            apt_root = root
            break
    if apt_root is None:
        return None, _count_packages(base)
    # a URL path: forward slashes even on Windows
    rel = os.path.relpath(apt_root, REPO_ROOT).replace(os.sep, "/")
    return rel, _count_packages(os.path.join(apt_root, "pool"), (".deb",))


def _register_local_repositories(session, run) -> None:
    """Upsert one ``AirgapLocalRepository`` per verified manifest target.

    Drives the repository UI's repo list + compliance staleness.  Keyed
    on (distro, version); re-ingest of the same distro just refreshes
    ``last_ingest_*``.  Best-effort: a malformed/absent manifest skips
    registration without failing the ingest (freshness still works off
    ``AirgapIngestionRun.completed_at``).
    """
    if not run.manifest_json:
        return
    try:
        manifest = json.loads(run.manifest_json)
    except (ValueError, TypeError):
        return
    targets = manifest.get("targets") or []
    now = _now_naive()
    base_url = _mirror_base_url()
    for target in targets:
        if not isinstance(target, dict):
            continue
        distro = target.get("distro")
        version = target.get("version")
        if not distro or not version:
            continue
        rel, pkg_count = _discover_apt_root(distro, version)
        repo_url = f"{base_url}/{rel}" if rel else f"{base_url}/{distro}/{version}"
        row = (
            session.query(models.AirgapLocalRepository)
            .filter(
                models.AirgapLocalRepository.distro == distro,
                models.AirgapLocalRepository.version == version,
            )
            .first()
        )
        if row is None:
            row = models.AirgapLocalRepository(
                distro=distro,
                version=version,
                repo_url=repo_url,
            )
            session.add(row)
        else:
            row.repo_url = repo_url
        row.last_ingest_run_id = run.id
        row.last_ingest_at = now
        row.package_count = pkg_count


# ---------------------------------------------------------------------------
# Tick-side advancement
# ---------------------------------------------------------------------------
def _fail(run, reason: str) -> None:
    """Mark a run FAILED with a captured reason; clear in-flight marker."""
    if run.status == STATUS_FAILED:
        return
    run.status = STATUS_FAILED
    run.error_message = reason[:8000]
    run.worker_message_id = None
    run.completed_at = _now_naive()


def _advance_queued(db, run) -> None:
    """QUEUED → dispatch the mount/read-manifest plan → VERIFYING_SIG."""
    if not run.iso_path:
        _fail(run, "ingestion run has no iso_path to mount")
        return
    host = _find_repository_host(db)
    if host is None:
        _fail(
            run,
            "no registered Host matches this repository server's hostname; the "
            "repository box must run a sysmanage agent registered to this server",
        )
        return
    plan = _build_mount_plan(run.iso_path, run.id)
    try:
        from backend.services.proplus_dispatch import (  # pylint: disable=import-outside-toplevel
            enqueue_apply_plan,
            register_airgap_ingest_correlation,
        )

        msg_id = enqueue_apply_plan(host_id=str(host.id), plan=plan, timeout=300)
        register_airgap_ingest_correlation(msg_id, "mount", str(run.id), str(host.id))
    except Exception as exc:  # pylint: disable=broad-exception-caught
        _fail(run, f"mount plan dispatch failed: {exc}")
        return
    run.status = STATUS_VERIFYING_SIG
    run.started_at = _now_naive()
    run.worker_message_id = msg_id
    run.error_message = None


def _advance_verified(db, run) -> None:
    """VERIFIED → dispatch the rsync copy plan → COPYING."""
    host = _find_repository_host(db)
    if host is None:
        _fail(run, "repository host no longer registered between mount and copy")
        return
    plan = _build_copy_plan(run.disc_count, run.id)
    try:
        from backend.services.proplus_dispatch import (  # pylint: disable=import-outside-toplevel
            enqueue_apply_plan,
            register_airgap_ingest_correlation,
        )

        msg_id = enqueue_apply_plan(host_id=str(host.id), plan=plan, timeout=7200)
        register_airgap_ingest_correlation(msg_id, "copy", str(run.id), str(host.id))
    except Exception as exc:  # pylint: disable=broad-exception-caught
        _fail(run, f"copy plan dispatch failed: {exc}")
        return
    run.status = STATUS_COPYING
    run.worker_message_id = msg_id
    run.error_message = None


def _run_one_tick() -> dict:
    """Advance every AirgapIngestionRun that's ready to progress."""
    summary = {"advanced": 0, "failed": 0, "skipped_inflight": 0}
    if module_loader.get_module("airgap_repository_engine") is None:
        return summary

    db = next(get_db())
    try:
        rows = (
            db.query(models.AirgapIngestionRun)
            .filter(
                models.AirgapIngestionRun.status.in_([STATUS_QUEUED, STATUS_VERIFIED])
            )
            .all()
        )
        for run in rows:
            # Defense-in-depth: a ready-to-advance row should never still
            # carry an in-flight marker, but if a result handler crashed
            # mid-update, don't re-dispatch on top of a running plan.
            if run.worker_message_id is not None:
                summary["skipped_inflight"] += 1
                continue
            try:
                if run.status == STATUS_QUEUED:
                    _advance_queued(db, run)
                elif run.status == STATUS_VERIFIED:
                    _advance_verified(db, run)
                if run.status == STATUS_FAILED:
                    summary["failed"] += 1
                else:
                    summary["advanced"] += 1
            except Exception as exc:  # pylint: disable=broad-exception-caught
                logger.exception(
                    "airgap ingest tick failed for run %s: %s", run.id, exc
                )
                _fail(run, f"tick exception: {exc}")
                summary["failed"] += 1
        if rows:
            db.commit()
    except Exception:  # pylint: disable=broad-except
        logger.exception("airgap ingest tick batch failed")
        db.rollback()
    finally:
        db.close()
    return summary


async def airgap_ingest_tick_service() -> None:
    """Background service: advance every ingestion run every tick.

    Started from ``backend/startup/lifecycle.py`` only when the
    ``airgap_repository_engine`` Pro+ module is loaded -- same gating
    convention as the collector's run tick.
    """

    def _report(summary):
        if summary["advanced"] or summary["failed"]:
            logger.info(
                "Air-gap ingest tick: advanced=%d failed=%d skipped_inflight=%d",
                summary["advanced"],
                summary["failed"],
                summary["skipped_inflight"],
            )

    await run_periodic(
        "Air-gap ingest tick",
        _run_one_tick,
        TICK_INTERVAL_SECONDS,
        ERROR_BACKOFF_SECONDS,
        on_result=_report,
        logger=logger,
    )
