# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Per-build runtime copies of Pro+ engines, so a newer build can load while
the server runs.

WHY
---
An engine update swaps the files in ``<modules>/<code>_<pyver>/``.  Importing
``<code>.so`` again from that SAME path runs the OLD code: the dynamic loader
matches an already-mapped library by its path and hands it back, and
CPython's extension cache (keyed by file name and module name) does the same.
Loading from a DIFFERENT file maps the new code, under the same module name
(``PyInit_<code>`` comes from the spec name, not the file name).  Proven
2026-12-19 on Python 3.11 and 3.14 with two tiny Cython builds: the same-path
re-import answered "build 1", the distinct-path import "build 2", while the
old module object kept answering "build 1".

HOW
---
The server never loads from the live directory.  Each load copies the
directory (manifest, signature, ``.so``, locales) to
``<modules>/.runtime/<code>/<version>-<fingerprint>/`` and imports from the
copy, after verifying the COPY's signature (what is verified is what is
mapped).  The fingerprint is a digest of the signed ``MANIFEST.json``, which
lists every file's hash, so a rebuild with an unchanged version number gets
its own path too.  A copy is a whole bundle directory because the signature
check refuses a directory holding anything the manifest does not cover.

On Windows the live directory is then never locked by a mapped ``.pyd``
either, so an update can replace it while the server runs.

Each process that loads a copy leaves a marker beside it
(``<copy>.pid-<pid>``).  ``cleanup`` removes copies no live process has
marked.  A process never drops its own markers: a library cannot be unmapped
(there is no safe ``dlclose`` for a Python extension), so the copy stays in
use until the process exits.
"""

import contextlib
import hashlib
import json
import os
import re
import shutil
import sys
import time
import uuid
from typing import List, Optional

from backend.utils.verbosity_logger import get_logger

logger = get_logger("backend.licensing.engine_runtime")

RUNTIME_DIR = ".runtime"
MANIFEST_NAME = "MANIFEST.json"
_MARKER = ".pid-"
_SAFE = re.compile(r"[^A-Za-z0-9._+-]+")
# A copy younger than this is never cleaned up: another worker may have made
# it and be about to mark it.
MIN_AGE_SECONDS = 600


def runtime_root(live_dir: str) -> str:
    """``<modules>/.runtime`` for an engine's live directory."""
    return os.path.join(os.path.dirname(os.path.abspath(live_dir)), RUNTIME_DIR)


def fingerprint(module_dir: str) -> Optional[str]:
    """A short digest of the bundle's signed manifest, or None without one."""
    try:
        with open(os.path.join(module_dir, MANIFEST_NAME), "rb") as handle:
            return hashlib.sha256(handle.read()).hexdigest()[:16]
    except OSError:
        return None


def dir_stamp(module_dir: str) -> str:
    """Names, sizes and mtimes of the installed files, hashed.

    Changes whenever ANY file of the build changes -- not just the manifest
    -- so a swap refused while an install was still copying files (say the
    manifest landed before its signature) is retried once the install ends."""
    digest = hashlib.sha256()
    try:
        names = sorted(os.listdir(module_dir))
    except OSError:
        return ""
    for name in names:
        try:
            info = os.stat(os.path.join(module_dir, name))
        except OSError:
            continue
        digest.update(f"{name}\0{info.st_size}\0{info.st_mtime_ns}\n".encode())
    return digest.hexdigest()[:16]


def read_version(module_dir: str) -> Optional[str]:
    """The bundle's ``metadata.json`` version, or None."""
    try:
        with open(os.path.join(module_dir, "metadata.json"), encoding="utf-8") as fh:
            version = json.load(fh).get("version")
    except (OSError, ValueError, AttributeError):
        return None
    return str(version) if version else None


def _copy_name(module_dir: str, digest: str) -> str:
    version = _SAFE.sub("_", read_version(module_dir) or "unknown")[:40]
    return f"{version}-{digest}"


def prepare_copy(module_code: str, live_so: str) -> str:
    """The path of ``live_so`` inside this build's runtime copy, made if needed.

    Raises ``OSError`` when the copy cannot be made, ``ValueError`` when the
    live directory has no manifest (an unsigned bundle; the signature gate
    refuses it either way).  Staged and renamed into place, so a reader never
    sees half a copy; when two workers race, both use the one that won.
    """
    live_dir = os.path.dirname(os.path.abspath(live_so))
    code_root = os.path.join(runtime_root(live_dir), module_code)
    os.makedirs(code_root, exist_ok=True)
    staging = os.path.join(code_root, f".tmp-{os.getpid()}-{uuid.uuid4().hex[:8]}")
    try:
        shutil.copytree(live_dir, staging)
        digest = fingerprint(staging)
        if digest is None:
            raise ValueError(f"{module_code}: no {MANIFEST_NAME} in {live_dir}")
        target = os.path.join(code_root, _copy_name(staging, digest))
        # copytree copies the live directory's times: make the copy "new" so
        # cleanup's age guard protects it until this process has marked it.
        os.utime(staging, None)
        if not os.path.isdir(target):
            try:
                os.rename(staging, target)
            except OSError:
                if not os.path.isdir(target):  # not a lost race: a real failure
                    raise
        else:
            os.utime(target, None)  # in use again: keep cleanup away from it
        claim(target)
        return os.path.join(target, os.path.basename(live_so))
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def claim(copy_dir: str) -> None:
    """Mark ``copy_dir`` as mapped by this process (until it exits)."""
    marker = f"{copy_dir.rstrip(os.sep)}{_MARKER}{os.getpid()}"
    with open(marker, "w", encoding="utf-8") as handle:
        handle.write(str(os.getpid()))


def _pid_alive(pid: int) -> bool:
    """Whether process ``pid`` exists (an unknown answer counts as alive)."""
    if pid <= 0:
        return False
    if sys.platform == "win32":  # pragma: no cover - exercised on Windows only
        return _windows_pid_alive(pid)
    try:
        os.kill(pid, 0)  # signal 0: existence check only, nothing is sent
    except ProcessLookupError:
        return False
    except OSError:
        return True  # it exists, owned by someone else
    return True


def _windows_pid_alive(pid: int) -> bool:  # pragma: no cover - Windows only
    # os.kill(pid, 0) TERMINATES a process on Windows; ask the kernel instead.
    import ctypes  # pylint: disable=import-outside-toplevel

    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    try:
        code = ctypes.c_ulong()
        kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        return code.value == 259  # STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def _live_markers(code_root: str, name: str) -> bool:
    """Whether a live process has marked copy ``name``; drops dead markers."""
    alive = False
    prefix = f"{name}{_MARKER}"
    for entry in os.listdir(code_root):
        if not entry.startswith(prefix):
            continue
        try:
            pid = int(entry[len(prefix) :])
        except ValueError:
            continue
        if _pid_alive(pid):
            alive = True
            continue
        # A copy another process removed first is gone either way.
        with contextlib.suppress(OSError):
            os.remove(os.path.join(code_root, entry))
    return alive


def cleanup(module_code: str, live_dir: str, now: Optional[float] = None) -> List[str]:
    """Remove runtime copies of ``module_code`` that no live process maps.

    Returns the names removed.  Never raises: a copy that cannot be removed
    (on Windows, a ``.pyd`` still mapped) is simply tried again next time.
    """
    code_root = os.path.join(runtime_root(live_dir), module_code)
    if not os.path.isdir(code_root):
        return []
    now = time.time() if now is None else now
    removed = []
    for name in sorted(os.listdir(code_root)):
        path = os.path.join(code_root, name)
        if _MARKER in name or not os.path.isdir(path):
            continue
        try:
            if now - os.path.getmtime(path) < MIN_AGE_SECONDS:
                continue
            if _live_markers(code_root, name):
                continue
            shutil.rmtree(path)
            removed.append(name)
        except OSError as exc:
            logger.debug("Could not remove runtime copy %s: %s", path, exc)
    if removed:
        logger.info(
            "Removed %d unused runtime copy(ies) of %s: %s",
            len(removed),
            module_code,
            ", ".join(removed),
        )
    return removed


def mapped_rss_kb(path: str) -> Optional[int]:
    """Resident KiB of this process's mappings of ``path`` (Linux smaps).

    What keeping an old engine build mapped really costs in pages; None
    where /proc is not available.  Reads the whole smaps file: call it off
    the event loop."""
    real = os.path.realpath(path)
    total, inside = 0, False
    try:
        with open("/proc/self/smaps", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                first = line.split(None, 1)[0] if line.strip() else ""
                if "-" in first and ":" not in first:  # a mapping header line
                    inside = line.rstrip("\n").endswith(real)
                elif inside and line.startswith("Rss:"):
                    total += int(line.split()[1])
    except (OSError, ValueError, IndexError):
        return None
    return total


def current_rss_kb() -> Optional[int]:
    """This process's resident memory in KiB (Linux /proc; else getrusage)."""
    # No /proc (macOS, the BSDs) or an odd line: fall back to getrusage.
    with contextlib.suppress(OSError, ValueError, IndexError):
        with open("/proc/self/status", encoding="ascii") as handle:
            for line in handle:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1])
    try:
        import resource  # pylint: disable=import-outside-toplevel

        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return int(peak / 1024) if sys.platform == "darwin" else int(peak)
    except (ImportError, OSError, ValueError):  # pragma: no cover - Windows
        return None
