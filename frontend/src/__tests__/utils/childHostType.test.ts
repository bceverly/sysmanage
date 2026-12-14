// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// The child host types the agent reports from desktop hypervisors and
// container engines get their proper names, not the raw upper-cased kind.

import { describe, expect, it } from 'vitest';
import type { TFunction } from 'i18next';
import { childHostTypeLabel } from '../../utils/childHostType';

const t = ((_key: string, fallback: string) => fallback) as unknown as TFunction;

describe('childHostTypeLabel', () => {
    it.each([
        ['parallels', 'Parallels Desktop'],
        ['virtualbox', 'VirtualBox'],
        ['vmware', 'VMware'],
        ['utm', 'UTM'],
        ['docker', 'Docker'],
        ['podman', 'Podman'],
        ['nvmm', 'QEMU (NVMM)'],
        ['qemu', 'QEMU'],
        ['xen', 'Xen'],
        ['hyperv', 'Hyper-V'],
    ])('labels %s as %s', (kind, label) => {
        expect(childHostTypeLabel(t, kind)).toBe(label);
    });

    it('keeps the upper-case name of the types SysManage creates', () => {
        expect(childHostTypeLabel(t, 'wsl')).toBe('WSL');
        expect(childHostTypeLabel(t, 'lxd')).toBe('LXD');
        expect(childHostTypeLabel(t, 'kvm')).toBe('KVM');
    });

    it('reads the kind case-insensitively and survives a missing one', () => {
        expect(childHostTypeLabel(t, 'VMware')).toBe('VMware');
        expect(childHostTypeLabel(t, undefined)).toBe('');
        expect(childHostTypeLabel(t, null)).toBe('');
    });
});
