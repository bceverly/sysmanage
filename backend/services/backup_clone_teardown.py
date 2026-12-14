# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""What a clone's plan made, taken down again (ROADMAP 27.2, Enterprise).

A clone, a migration's clone or a restore drill that is canceled, or fails,
once its VM is being made leaves the VM, its disks and its seed on the
hypervisor (and, for a drill, its sandbox network and allow-list).  Lab,
2026-12-04: a drill canceled mid-install left all of it until the drill tick
came round; a clone's was never removed at all.

The virtualization engine tags each VM it makes for a recovery (libvirt
description ``sysmanage-clone:<recovery id>``), and its teardown plan
destroys a VM only when it carries that tag -- never a VM of the same name
that the recovery did not make.  The plan is marked express, so the agent
runs it beside an install still running, which it then ends.

A VM made before the tag existed (no ``vm_owner`` in the recovery's
options) is left to the drill's own teardown (by name, as before) or, for a
clone, untouched.
"""

import logging
import uuid
from typing import Optional

from sqlalchemy.orm import Session

from backend.licensing.module_loader import module_loader
from backend.persistence import models
from backend.services import backup_recovery as recovery

logger = logging.getLogger(__name__)

VIRT_ENGINE = "virtualization_engine"
TEARDOWN_TIMEOUT = 300


def owner_of(rec: models.BackupRecovery) -> str:
    """The tag's id: the recovery's, as 32 hex digits."""
    return uuid.UUID(str(rec.id)).hex


def _virt():
    return module_loader.get_module(VIRT_ENGINE)


def engine_tags(virt) -> bool:
    """Can this virtualization engine tag a clone's VM (and so tear it down)?"""
    request = getattr(virt, "KvmCloneRequest", None)
    fields = getattr(request, "model_fields", None) or {}
    return "owner" in fields and hasattr(virt, "build_kvm_clone_teardown_plan")


def _dispatch(rec: models.BackupRecovery, plan) -> None:
    # pylint: disable-next=import-outside-toplevel
    from backend.services.proplus_dispatch import enqueue_apply_plan

    enqueue_apply_plan(str(rec.target_host_id), plan, timeout=TEARDOWN_TIMEOUT)


def _drop_child(db: Session, child: Optional[models.HostChild]) -> None:
    """The copy's child-host record, and the host it enrolled as."""
    if child is None:
        return
    # pylint: disable-next=import-outside-toplevel
    from backend.api.recent_host_deletions import record_recent_child_host_deletion

    linked = db.get(models.Host, child.child_host_id) if child.child_host_id else None
    db.delete(child)
    if linked is not None:
        record_recent_child_host_deletion(linked.fqdn, linked.ipv4)
        # A clone backed up on its own leaves its backups: record them (28.24).
        from backend.services import (
            backup_gone,
        )  # pylint: disable=import-outside-toplevel

        backup_gone.retain_host(db, linked.id, "system:clone-teardown")
        db.delete(linked)


def _remove_drill_network(rec: models.BackupRecovery, virt) -> None:
    """A drill's sandbox network and allow-list, after its VM."""
    opts = recovery.options(rec)
    if not opts.get("drill_network"):
        return
    # pylint: disable-next=import-outside-toplevel
    from backend.services import backup_drill

    kind = opts.get("drill_hypervisor") or "kvm"
    plan = backup_drill.drill_plan(virt, kind, "remove", owner_of(rec))
    if plan is None:
        logger.error("Recovery %s: its drill network could not be removed (no engine)",
                     rec.id)  # fmt: skip
        return
    _dispatch(rec, dict(plan, express=True))


def teardown(db: Session, rec: models.BackupRecovery) -> bool:
    """Take down what this recovery's plan made on its hypervisor; True when
    done (or done already), False when it cannot be done this way (a VM
    made before the tag, or no engine) -- the caller decides then."""
    opts = recovery.options(rec)
    if opts.get("destroyed"):
        return True
    owner = opts.get("vm_owner")
    virt = _virt()
    if not owner or rec.target_host_id is None or not engine_tags(virt):
        return False
    child = db.get(models.HostChild, rec.child_id) if rec.child_id else None
    name = (child.child_name if child is not None else None) or rec.name
    try:
        plan = virt.build_kvm_clone_teardown_plan(
            name, owner, int(opts.get("vm_disks") or 1)
        )
    except ValueError as error:
        logger.exception("Recovery %s: no teardown for %s: %s", rec.id, name, error)
        return False
    _dispatch(rec, plan)
    _remove_drill_network(rec, virt)
    _drop_child(db, child)
    recovery.set_option(rec, destroyed=True)
    logger.info("Recovery %s: what it made on its hypervisor (VM %s) is being removed",
                rec.id, name)  # fmt: skip
    return True


def after_stop(db: Session, rec: models.BackupRecovery) -> None:
    """A clone canceled or failed while its VM was being made: take it down.
    A drill without the tag is left to the drill tick (by name, as before);
    an untagged clone's VM is never touched."""
    if teardown(db, rec):
        return
    if rec.kind != recovery.DRILL and rec.child_id is not None:
        logger.warning(
            "Recovery %s stopped, but its VM carries no tag of this recovery "
            "(made by an older virtualization engine); it is left as it is",
            rec.id,
        )
