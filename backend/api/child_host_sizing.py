# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Child host sizing: vCPUs, memory and virtual disk size (ROADMAP 28.32).

One place decides, per hypervisor and distribution, which of the three a
create request may set, what the defaults and limits are, and how a value
such as ``"4G"`` or ``"4096M"`` is normalized.  The create dialog reads the
same answer from ``GET .../virtualization/sizing`` that the create endpoint
enforces, so the dialog is a convenience and never the check.

What each hypervisor honors (and why the rest is refused, not ignored):

* kvm, bhyve -- vCPUs, memory and disk, always set (defaults applied).
* vmm -- memory and disk.  OpenBSD's vmm(4) gives every guest one vCPU and
  vm.conf has no setting for more, so only 1 is accepted.
* lxd -- containers take ``limits.cpu`` / ``limits.memory`` and a root disk
  size; each is optional (empty means no limit), and the root disk size needs
  a storage pool that can enforce quotas (the engine checks the pool).
* wsl -- nothing per distribution: every WSL 2 distribution runs in one shared
  virtual machine whose processors and memory come from the Windows user's
  ``.wslconfig`` on the parent, and its virtual disks grow on demand.

Units are binary throughout: ``G`` means GiB and ``M`` MiB, whether written
``4G``, ``4GB`` or ``4GiB``.
"""

import logging
import re
from typing import Any, Dict, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import sessionmaker

from backend.api.child_host_utils import authorize_on_main, get_host_or_404
from backend.auth.auth_bearer import JWTBearer, get_current_user
from backend.i18n import _
from backend.licensing.module_loader import module_loader
from backend.persistence import db, models
from backend.persistence.models import ChildHostDistribution
from backend.persistence.partitions import request_sessionmaker
from backend.security.roles import SecurityRoles
from backend.utils.log_sanitize import scrub

router = APIRouter()

_MIB_PER_GIB = 1024
_BYTES_PER_GIB = 1024**3

# Ceilings no request may pass, whatever the parent reports: the engines'
# own vCPU limit, and sizes far beyond any real parent (a typo guard).
MAX_CPUS = 64
MAX_MEMORY_MB = 1024 * 1024  # 1 TiB
MAX_DISK_GB = 64 * 1024  # 64 TiB

# LXD containers carry no guest kernel, so they need far less than a VM.
_LXD_MIN_MEMORY_MB = 128

# child type -> which of (cpus, memory, disk) it honors, and whether an empty
# value means "no limit" rather than "use the default".
_SUPPORT = {
    "kvm": {"cpus": True, "memory": True, "disk": True, "optional": False},
    "bhyve": {"cpus": True, "memory": True, "disk": True, "optional": False},
    "vmm": {"cpus": False, "memory": True, "disk": True, "optional": False},
    "lxd": {"cpus": True, "memory": True, "disk": True, "optional": True},
    "wsl": {"cpus": False, "memory": False, "disk": False, "optional": False},
}
_NO_SUPPORT = {"cpus": False, "memory": False, "disk": False, "optional": False}

# Where each hypervisor keeps its disks, for the free-space check.  Only the
# ones whose location is fixed: bhyve's vm-bhyve directory and LXD's storage
# pools are configurable (often a ZFS dataset), so a mount point's free space
# says nothing reliable about them.
_DISK_PATHS = {"kvm": "/var/lib/libvirt/images", "vmm": "/var/vmm"}


# (words matched in the distribution, min memory MiB, default memory MiB,
#  min disk GiB, default disk GiB, default vCPUs).  First match wins.
_PROFILES: Tuple[Tuple[Tuple[str, ...], int, int, int, int, int], ...] = (
    (("windows",), 2048, 4096, 32, 64, 2),
    (("alpine",), 256, 1024, 2, 8, 1),
    (("openbsd",), 256, 1024, 4, 20, 1),
    (("ubuntu",), 1024, 2048, 10, 20, 2),
    (
        ("fedora", "rhel", "red hat", "rocky", "alma", "centos", "oracle", "suse"),
        1024,
        2048,
        10,
        20,
        2,
    ),
    (("debian",), 512, 2048, 8, 20, 2),
    (("freebsd", "netbsd"), 512, 2048, 8, 20, 2),
)
_FALLBACK_PROFILE = ((), 512, 2048, 8, 20, 2)

_SIZE_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*([MGT]?)(?:I?B)?\Z", re.IGNORECASE)
_UNIT_MIB = {"M": 1, "G": _MIB_PER_GIB, "T": _MIB_PER_GIB * _MIB_PER_GIB}


def sizing_support(child_type: str) -> Dict[str, bool]:
    """Which sizing fields the child type honors."""
    return dict(_SUPPORT.get(child_type or "", _NO_SUPPORT))


def _distribution_text(distribution, requested: str) -> str:
    parts = [requested or ""]
    if distribution is not None:
        for attr in ("install_identifier", "distribution_name", "display_name"):
            value = getattr(distribution, attr, None)
            if isinstance(value, str):
                parts.append(value)
    return " ".join(parts).lower()


def _profile(distribution, requested: str):
    text = _distribution_text(distribution, requested)
    for profile in _PROFILES:
        if any(word in text for word in profile[0]):
            return profile
    return _FALLBACK_PROFILE


def _size_to_mib(value: Any, bare_unit: str) -> Optional[float]:
    """``value`` in MiB, or None when it is not a size.  A bare number is in
    ``bare_unit`` (MiB for memory, GiB for disk, as the engines read it)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        text = str(value)
    elif isinstance(value, str):
        text = value.strip()
    else:
        return None
    match = _SIZE_RE.match(text)
    if not match:
        return None
    unit = (match.group(2) or bare_unit).upper()
    return float(match.group(1)) * _UNIT_MIB[unit]


def _unprocessable(message: str) -> HTTPException:
    return HTTPException(status_code=422, detail=message)


def parse_memory_mb(value: Any) -> int:
    """Normalize a memory size to whole MiB, or raise 422."""
    mib = _size_to_mib(value, "M")
    if mib is None or mib != int(mib) or mib <= 0:
        raise _unprocessable(
            _(
                "Memory must be a size such as 4G or 4096M (G = GiB, "
                "M = MiB); got '%s'"
            )
            % str(value)[:40]
        )
    return int(mib)


def parse_disk_gb(value: Any) -> int:
    """Normalize a disk size to whole GiB, or raise 422."""
    mib = _size_to_mib(value, "G")
    if mib is None or mib <= 0 or mib % _MIB_PER_GIB:
        raise _unprocessable(
            _("Disk size must be a whole number of GiB, such as 20G or 1T; got '%s'")
            % str(value)[:40]
        )
    return int(mib // _MIB_PER_GIB)


def _positive_int(value: Any) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value


def host_cpus(host) -> Optional[int]:
    """Logical processors the parent reports (threads, else cores)."""
    return _positive_int(getattr(host, "cpu_threads", None)) or _positive_int(
        getattr(host, "cpu_cores", None)
    )


def host_memory_mb(host) -> Optional[int]:
    """Memory the parent reports, in MiB."""
    return _positive_int(getattr(host, "memory_total_mb", None))


def _covers(mount_point: str, path: str) -> bool:
    if mount_point == "/":
        return True
    mount = mount_point.rstrip("/")
    return path == mount or path.startswith(mount + "/")


def disk_free(session, host, child_type: str) -> Tuple[Optional[int], Optional[str]]:
    """``(free GiB, path)`` for the filesystem holding the hypervisor's disks.

    ``(None, path or None)`` when the figure is not reliable: the hypervisor
    keeps its disks somewhere configurable, or the parent's inventory has no
    mount point covering the path.
    """
    path = _DISK_PATHS.get(child_type)
    if not path or session is None or host is None:
        return None, path
    try:
        rows = (
            session.query(models.StorageDevice)
            .filter(models.StorageDevice.host_id == host.id)
            .all()
        )
    except Exception as exc:  # pylint: disable=broad-exception-caught
        # No inventory to read is "free space unknown", never a refusal.
        logging.getLogger(__name__).warning(
            "Could not read storage inventory for host %s: %s",
            scrub(getattr(host, "id", "")),
            scrub(exc),
        )
        return None, path
    best = None
    for row in rows:
        mount = row.mount_point
        if not isinstance(mount, str) or not mount.startswith("/"):
            continue
        if not isinstance(row.available_size_bytes, int):
            continue
        if not _covers(mount, path):
            continue
        if best is None or len(mount) > len(best.mount_point):
            best = row
    if best is None:
        return None, path
    return best.available_size_bytes // _BYTES_PER_GIB, path


def sizing_limits(child_type: str, distribution, requested: str = "") -> dict:
    """Defaults and limits for one child type + distribution."""
    support = sizing_support(child_type)
    _words, min_mem, def_mem, min_disk, def_disk, def_cpus = _profile(
        distribution, requested
    )
    optional = support["optional"]
    if optional:
        min_mem = _LXD_MIN_MEMORY_MB
    cpus_default = def_cpus if support["cpus"] else 1
    return {
        "child_type": child_type,
        "supported": {k: support[k] for k in ("cpus", "memory", "disk")},
        "optional": optional,
        "defaults": {
            "cpus": None if optional else cpus_default,
            "memory_mb": None if optional or not support["memory"] else def_mem,
            "disk_gb": None if optional or not support["disk"] else def_disk,
        },
        "minimums": {"cpus": 1, "memory_mb": min_mem, "disk_gb": min_disk},
        "maximums": {
            "cpus": MAX_CPUS,
            "memory_mb": MAX_MEMORY_MB,
            "disk_gb": MAX_DISK_GB,
        },
    }


def _refuse_unsupported(child_type: str, field: str, value: Any) -> Optional[int]:
    """The value a field a hypervisor cannot set resolves to, or 422."""
    if child_type == "vmm" and field == "cpus":
        if value in (None, "", 1):
            return 1
        raise _unprocessable(
            _(
                "OpenBSD vmm gives every virtual machine exactly one vCPU; "
                "leave vCPUs empty or set it to 1"
            )
        )
    if value in (None, ""):
        return None
    if child_type == "wsl" and field == "disk":
        raise _unprocessable(
            _(
                "A WSL distribution's virtual disk grows on demand; its size "
                "cannot be set when the distribution is created"
            )
        )
    if child_type == "wsl":
        raise _unprocessable(
            _(
                "WSL distributions share one virtual machine whose processors "
                "and memory are set for the whole parent host in .wslconfig; "
                "they cannot be set per distribution"
            )
        )
    labels = {"cpus": _("vCPUs"), "memory": _("memory"), "disk": _("disk size")}
    raise _unprocessable(
        _("%(type)s child hosts do not accept a %(field)s setting")
        % {"type": child_type, "field": labels[field]}
    )


def _check_range(value: int, low: int, high: int, message: str) -> int:
    if value < low or value > high:
        raise _unprocessable(message % {"value": value, "min": low, "max": high})
    return value


def _resolve_cpus(raw: Any, limits: dict) -> Optional[int]:
    if raw in (None, ""):
        return limits["defaults"]["cpus"]
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise _unprocessable(_("vCPUs must be a whole number"))
    return _check_range(
        raw,
        limits["minimums"]["cpus"],
        limits["maximums"]["cpus"],
        _("vCPUs must be between %(min)d and %(max)d; got %(value)d"),
    )


def _resolve_memory(raw: Any, limits: dict) -> Optional[int]:
    if raw in (None, ""):
        return limits["defaults"]["memory_mb"]
    return _check_range(
        parse_memory_mb(raw),
        limits["minimums"]["memory_mb"],
        limits["maximums"]["memory_mb"],
        _(
            "Memory must be between %(min)d MiB and %(max)d MiB for this "
            "distribution; got %(value)d MiB"
        ),
    )


def _resolve_disk(raw: Any, limits: dict) -> Optional[int]:
    if raw in (None, ""):
        return limits["defaults"]["disk_gb"]
    return _check_range(
        parse_disk_gb(raw),
        limits["minimums"]["disk_gb"],
        limits["maximums"]["disk_gb"],
        _(
            "Disk size must be between %(min)d GiB and %(max)d GiB for this "
            "distribution; got %(value)d GiB"
        ),
    )


_RESOLVERS = (
    ("cpus", "cpus", _resolve_cpus),
    ("memory", "memory_mb", _resolve_memory),
    ("disk", "disk_gb", _resolve_disk),
)


def resolve_sizing(request, distribution, session=None, host=None) -> dict:
    """Validate the request's sizing and return ``{cpus, memory_mb, disk_gb}``.

    Values are normalized integers, defaults filled in where the hypervisor
    needs a value, and None where nothing applies.  Raises 422 for a bad
    format, a value out of range, a field the hypervisor cannot honor, or a
    disk larger than the parent's reliably known free space.
    """
    child_type = request.child_type
    limits = sizing_limits(child_type, distribution, request.distribution)
    raw = {
        "cpus": request.cpus,
        "memory": request.memory,
        "disk": request.disk_size,
    }
    result: Dict[str, Optional[int]] = {}
    for field, key, resolver in _RESOLVERS:
        if limits["supported"][field]:
            result[key] = resolver(raw[field], limits)
        else:
            result[key] = _refuse_unsupported(child_type, field, raw[field])
    free_gb, path = disk_free(session, host, child_type)
    if result["disk_gb"] is not None and free_gb is not None:
        if result["disk_gb"] > free_gb:
            raise _unprocessable(
                _(
                    "The virtual disk (%(size)d GiB) is larger than the free "
                    "space the parent host reports for %(path)s (%(free)d GiB)"
                )
                % {"size": result["disk_gb"], "path": path, "free": free_gb}
            )
    return result


def engine_memory(memory_mb: Optional[int]) -> Optional[str]:
    """The engines' memory string for a MiB count ("4096M")."""
    return None if memory_mb is None else f"{memory_mb}M"


def engine_disk(disk_gb: Optional[int]) -> Optional[str]:
    """The engines' disk string for a GiB count ("20G")."""
    return None if disk_gb is None else f"{disk_gb}G"


def configured_sizing(child) -> dict:
    """The sizing stored on a ``host_child`` row, for API responses."""
    out = {}
    for name in ("configured_cpus", "configured_memory_mb", "configured_disk_gb"):
        out[name] = _positive_int(getattr(child, name, None))
    return out


@router.get(
    "/host/{host_id}/virtualization/sizing",
    dependencies=[Depends(JWTBearer())],
)
def get_child_host_sizing(
    host_id: str,
    child_type: str = Query(..., max_length=20),
    distribution: str = Query("", max_length=500),
    current_user: str = Depends(get_current_user),
):
    """What the create dialog may ask for: per-field support, defaults,
    limits, and what the parent host reports (CPUs, memory, free disk)."""
    if module_loader.get_module("container_engine") is None:
        raise HTTPException(
            status_code=402,
            detail=_(
                "Container/VM management requires a SysManage Professional+ license. "
                "Please upgrade to access this feature."
            ),
        )
    authorize_on_main(current_user, SecurityRoles.CREATE_CHILD_HOST)
    ref_local = sessionmaker(autocommit=False, autoflush=False, bind=db.get_engine())
    with request_sessionmaker()() as session, ref_local() as ref_session:
        host = get_host_or_404(session, host_id)
        dist = None
        if distribution:
            dist = (
                ref_session.query(ChildHostDistribution)
                .filter(
                    ChildHostDistribution.child_type == child_type,
                    ChildHostDistribution.install_identifier == distribution,
                )
                .first()
            )
        limits = sizing_limits(child_type, dist, distribution)
        free_gb, path = disk_free(session, host, child_type)
        limits["host"] = {
            "cpus": host_cpus(host),
            "memory_mb": host_memory_mb(host),
            "disk_free_gb": free_gb,
            "disk_free_reliable": free_gb is not None,
            "disk_path": path,
        }
        return limits
