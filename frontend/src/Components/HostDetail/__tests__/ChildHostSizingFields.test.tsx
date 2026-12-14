// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import React from 'react';
import { vi, describe, test, expect, beforeEach } from 'vitest';
import { act, render, screen, fireEvent, renderHook, waitFor } from '@testing-library/react';

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (_key: string, fallback?: string) => fallback ?? _key,
    }),
}));

vi.mock('../../../Services/api', () => ({
    default: { get: vi.fn() },
}));

import axiosInstance from '../../../Services/api';
import ChildHostSizingFields from '../ChildHostSizingFields';
import { useChildHostSizing } from '../useChildHostSizing';
import type { ChildHostFormData, ChildHostSizing } from '../hostDetailTypes';

const mockGet = axiosInstance.get as unknown as ReturnType<typeof vi.fn>;

const sizing = (overrides: Partial<ChildHostSizing> = {}): ChildHostSizing => ({
    child_type: 'kvm',
    supported: { cpus: true, memory: true, disk: true },
    optional: false,
    defaults: { cpus: 2, memory_mb: 2048, disk_gb: 20 },
    minimums: { cpus: 1, memory_mb: 1024, disk_gb: 10 },
    maximums: { cpus: 64, memory_mb: 1048576, disk_gb: 65536 },
    host: { cpus: 8, memory_mb: 16384, disk_free_gb: 100, disk_free_reliable: true, disk_path: '/var/lib/libvirt/images' },
    ...overrides,
});

const form = { cpus: '2', memoryGib: '2', diskGib: '20' } as ChildHostFormData;

const renderFields = (childType: string, answer: ChildHostSizing | null, setForm = vi.fn()) => {
    render(
        <ChildHostSizingFields
            childType={childType}
            sizing={answer}
            checks={{}}
            formData={form}
            setFormData={setForm}
            disabled={false}
        />,
    );
    return setForm;
};

describe('ChildHostSizingFields', () => {
    test('KVM shows all three fields with GiB units', () => {
        renderFields('kvm', sizing());
        expect(screen.getByTestId('child-sizing-cpus')).toBeInTheDocument();
        expect(screen.getByTestId('child-sizing-memory')).toBeInTheDocument();
        expect(screen.getByTestId('child-sizing-disk')).toBeInTheDocument();
        expect(screen.getByText('Memory (GiB)', { selector: 'label' })).toBeInTheDocument();
    });

    test('vmm hides vCPUs and says why', () => {
        renderFields('vmm', sizing({ child_type: 'vmm', supported: { cpus: false, memory: true, disk: true } }));
        expect(screen.queryByTestId('child-sizing-cpus')).toBeNull();
        expect(screen.getByText(/one vCPU/)).toBeInTheDocument();
    });

    test('WSL shows the .wslconfig note instead of fields', () => {
        renderFields('wsl', sizing({ supported: { cpus: false, memory: false, disk: false } }));
        expect(screen.getByTestId('child-sizing-wsl-note')).toHaveTextContent('.wslconfig');
        expect(screen.queryByTestId('child-sizing-fields')).toBeNull();
    });

    test('LXD says empty means no limit and names the quota pools', () => {
        renderFields('lxd', sizing({ child_type: 'lxd', optional: true }));
        expect(screen.getAllByText(/Leave empty for no limit/).length).toBeGreaterThan(0);
        expect(screen.getByText(/zfs, btrfs, lvm or ceph/)).toBeInTheDocument();
    });

    test('no answer from the server renders nothing', () => {
        renderFields('kvm', null);
        expect(screen.queryByTestId('child-sizing-fields')).toBeNull();
    });

    test('typing updates the form', () => {
        const setForm = renderFields('kvm', sizing());
        fireEvent.change(screen.getByTestId('child-sizing-cpus'), { target: { value: '4' } });
        expect(setForm).toHaveBeenCalled();
        const updater = setForm.mock.calls[0][0] as (_prev: ChildHostFormData) => ChildHostFormData;
        expect(updater(form).cpus).toBe('4');
    });
});

describe('useChildHostSizing', () => {
    beforeEach(() => mockGet.mockReset());

    test('fetches the sizing and prefills the defaults', async () => {
        mockGet.mockResolvedValue({ data: sizing() });
        const setForm = vi.fn();
        const { result } = renderHook(() => useChildHostSizing('h1', true, 'kvm', 'ubuntu-24.04', setForm));
        await waitFor(() => expect(result.current).not.toBeNull());
        expect(mockGet).toHaveBeenCalledWith('/api/v1/host/h1/virtualization/sizing', {
            params: { child_type: 'kvm', distribution: 'ubuntu-24.04' },
        });
        const last = setForm.mock.calls.at(-1)?.[0] as (_prev: ChildHostFormData) => ChildHostFormData;
        expect(last({} as ChildHostFormData)).toMatchObject({ cpus: '2', memoryGib: '2', diskGib: '20' });
    });

    test('a failed fetch leaves no sizing and clears the fields', async () => {
        mockGet.mockRejectedValueOnce(new Error('old server'));
        const setForm = vi.fn();
        const { result } = renderHook(() => useChildHostSizing('h1', true, 'kvm', '', setForm));
        await act(async () => {
            await Promise.resolve();
        });
        expect(result.current).toBeNull();
        expect(setForm).toHaveBeenCalledTimes(1);
        const first = setForm.mock.calls[0][0] as (_prev: ChildHostFormData) => ChildHostFormData;
        expect(first({ cpus: '9' } as ChildHostFormData).cpus).toBe('');
    });

    test('a closed dialog fetches nothing', () => {
        renderHook(() => useChildHostSizing('h1', false, 'kvm', '', vi.fn()));
        expect(mockGet).not.toHaveBeenCalled();
    });
});
