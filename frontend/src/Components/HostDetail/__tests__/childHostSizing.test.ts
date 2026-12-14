// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import { describe, test, expect } from 'vitest';
import type { TFunction } from 'i18next';

import {
    checkSizing,
    formatChildSizing,
    hasSizingError,
    mibToGibText,
    sizingDefaults,
    sizingRequestFields,
} from '../childHostSizing';
import { buildCreateChildRequest } from '../childHostFormLogic';
import type { ChildHost, ChildHostFormData, ChildHostSizing } from '../hostDetailTypes';

const t = ((_key: string, fallback?: string) => fallback ?? _key) as unknown as TFunction;

const kvmSizing = (overrides: Partial<ChildHostSizing> = {}): ChildHostSizing => ({
    child_type: 'kvm',
    supported: { cpus: true, memory: true, disk: true },
    optional: false,
    defaults: { cpus: 2, memory_mb: 2048, disk_gb: 20 },
    minimums: { cpus: 1, memory_mb: 1024, disk_gb: 10 },
    maximums: { cpus: 64, memory_mb: 1048576, disk_gb: 65536 },
    host: {
        cpus: 8,
        memory_mb: 16384,
        disk_free_gb: 100,
        disk_free_reliable: true,
        disk_path: '/var/lib/libvirt/images',
    },
    ...overrides,
});

const form = (overrides: Partial<ChildHostFormData> = {}): ChildHostFormData => ({
    childType: 'kvm',
    distribution: 'ubuntu-24.04',
    containerName: '',
    vmName: 'vm1',
    hostname: 'vm1',
    username: 'admin',
    password: 'pw',
    confirmPassword: 'pw',
    rootPassword: '',
    confirmRootPassword: '',
    autoApprove: false,
    windowsEdition: 'standard-core',
    windowsProductKey: '',
    windowsIsoPath: '',
    windowsTimezone: 'UTC',
    windowsLocale: 'en-US',
    windowsJoinDomain: '',
    windowsDomainOu: '',
    windowsDomainUser: '',
    windowsDomainPassword: '',
    ...overrides,
});

describe('sizingDefaults', () => {
    test('prefills the distribution defaults in GiB', () => {
        expect(sizingDefaults(kvmSizing())).toEqual({ cpus: '2', memoryGib: '2', diskGib: '20' });
    });

    test('leaves unsupported and unlimited fields empty', () => {
        const vmm = kvmSizing({ supported: { cpus: false, memory: true, disk: true } });
        expect(sizingDefaults(vmm).cpus).toBe('');
        const lxd = kvmSizing({ optional: true, defaults: { cpus: null, memory_mb: null, disk_gb: null } });
        expect(sizingDefaults(lxd)).toEqual({ cpus: '', memoryGib: '', diskGib: '' });
    });

    test('mibToGibText keeps halves', () => {
        expect(mibToGibText(1536)).toBe('1.5');
        expect(mibToGibText(4096)).toBe('4');
    });
});

describe('checkSizing', () => {
    test('accepts the defaults', () => {
        const checks = checkSizing(t, form({ cpus: '2', memoryGib: '2', diskGib: '20' }), kvmSizing());
        expect(hasSizingError(checks)).toBe(false);
        expect(checks.cpus?.warning).toBeUndefined();
    });

    test('overcommitting CPU or memory warns but does not block', () => {
        const checks = checkSizing(t, form({ cpus: '16', memoryGib: '32', diskGib: '20' }), kvmSizing());
        expect(checks.cpus?.warning).toMatch(/overcommitted/);
        expect(checks.memory?.warning).toMatch(/overcommitted/);
        expect(hasSizingError(checks)).toBe(false);
    });

    test('a disk over reliable free space blocks', () => {
        const checks = checkSizing(t, form({ diskGib: '200' }), kvmSizing());
        expect(checks.disk?.error).toMatch(/free space/);
        expect(hasSizingError(checks)).toBe(true);
    });

    test('a disk over unreliable free space does not block', () => {
        const sizing = kvmSizing({
            host: { cpus: 8, memory_mb: 16384, disk_free_gb: null, disk_free_reliable: false, disk_path: null },
        });
        expect(hasSizingError(checkSizing(t, form({ diskGib: '5000' }), sizing))).toBe(false);
    });

    test.each([
        [{ cpus: '0' }, 'cpus'],
        [{ cpus: '1.5' }, 'cpus'],
        [{ cpus: '65' }, 'cpus'],
        [{ memoryGib: '0.5' }, 'memory'],
        [{ memoryGib: 'abc' }, 'memory'],
        [{ memoryGib: '2.' }, 'memory'],
        [{ memoryGib: '.5' }, 'memory'],
        [{ memoryGib: '1.2.3' }, 'memory'],
        [{ diskGib: '5' }, 'disk'],
        [{ diskGib: '20.5' }, 'disk'],
    ])('%o is refused on %s', (overrides, field) => {
        const checks = checkSizing(t, form(overrides), kvmSizing());
        expect(checks[field as 'cpus' | 'memory' | 'disk']?.error).toBeTruthy();
    });

    test('empty fields are allowed (server default or no limit)', () => {
        expect(hasSizingError(checkSizing(t, form({ cpus: '', memoryGib: '', diskGib: '' }), kvmSizing()))).toBe(false);
    });

    test('unsupported fields are never checked, and no sizing means no checks', () => {
        const vmm = kvmSizing({ supported: { cpus: false, memory: true, disk: true } });
        expect(checkSizing(t, form({ cpus: '99' }), vmm).cpus).toBeUndefined();
        expect(checkSizing(t, form({ cpus: '99' }), null)).toEqual({});
    });
});

describe('request fields', () => {
    test('memory goes as MiB, disk as GiB, cpus as a number', () => {
        expect(sizingRequestFields(form({ cpus: '4', memoryGib: '1.5', diskGib: '40' }))).toEqual({
            cpus: 4,
            memory: '1536M',
            disk_size: '40G',
        });
    });

    test('empty fields are not sent', () => {
        expect(sizingRequestFields(form())).toEqual({});
    });

    test('buildCreateChildRequest carries them', () => {
        const request = buildCreateChildRequest(form({ cpus: '2', memoryGib: '4', diskGib: '30' }), 'vm1.example.com');
        expect(request.cpus).toBe(2);
        expect(request.memory).toBe('4096M');
        expect(request.disk_size).toBe('30G');
    });
});

describe('formatChildSizing', () => {
    const child = (overrides: Partial<ChildHost> = {}): ChildHost => ({
        id: 'c1',
        parent_host_id: 'p1',
        child_host_id: null,
        child_name: 'vm1',
        child_type: 'kvm',
        distribution: 'Ubuntu',
        distribution_version: '24.04',
        hostname: null,
        status: 'running',
        installation_step: null,
        error_message: null,
        created_at: null,
        installed_at: null,
        ...overrides,
    });

    test('joins what is set', () => {
        const text = formatChildSizing(t, child({ configured_cpus: 2, configured_memory_mb: 4096, configured_disk_gb: 20 }));
        expect(text).toBe('Virtual CPUs: {{cpus}}, Memory: {{memory}} GiB, Disk: {{disk}} GiB');
    });

    test('nothing set is empty', () => {
        expect(formatChildSizing(t, child())).toBe('');
    });
});
