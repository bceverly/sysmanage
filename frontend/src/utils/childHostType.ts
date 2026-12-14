// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// The label for a child host's type.  The agent reports the desktop
// hypervisors and container engines it finds (sysmanage-agent
// communication/child_host_desktop.py) by their lower-case kind; without a
// label they showed as "PARALLELS", "VMWARE", "NVMM".  The types SysManage
// creates (wsl, lxd, kvm, vmm, bhyve) keep their upper-case names, which are
// their proper names already.

import type { TFunction } from 'i18next';

export const childHostTypeLabel = (t: TFunction, childType: string | null | undefined): string => {
    const type = (childType || '').toLowerCase();
    // Literal t() calls, so the i18n tooling sees every key.
    const known: Record<string, string> = {
        parallels: t('childHostTypes.parallels', 'Parallels Desktop'),
        virtualbox: t('childHostTypes.virtualbox', 'VirtualBox'),
        vmware: t('childHostTypes.vmware', 'VMware'),
        utm: t('childHostTypes.utm', 'UTM'),
        docker: t('childHostTypes.docker', 'Docker'),
        podman: t('childHostTypes.podman', 'Podman'),
        // QEMU with NetBSD's NVMM accelerator.
        nvmm: t('childHostTypes.nvmm', 'QEMU (NVMM)'),
        qemu: t('childHostTypes.qemu', 'QEMU'),
        xen: t('childHostTypes.xen', 'Xen'),
        hyperv: t('childHostTypes.hyperv', 'Hyper-V'),
    };
    return known[type] || type.toUpperCase();
};
