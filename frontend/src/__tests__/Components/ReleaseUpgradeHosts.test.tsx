// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { vi, describe, beforeEach, test, expect } from 'vitest';

vi.mock('react-i18next', () => {
    const t = (key: string, fallback?: string, opts?: Record<string, string>) =>
        (typeof fallback === 'string' ? fallback : key).replace(/\{\{(\w+)\}\}/g, (_m, n) => opts?.[n] ?? '');
    return { useTranslation: () => ({ t, i18n: { language: 'en' } }) };
});

vi.mock('../../Services/updates', () => ({
    updatesService: {
        getReleaseUpgradeHosts: vi.fn(),
        startReleaseUpgrade: vi.fn(),
    },
}));

import { updatesService } from '../../Services/updates';
import ReleaseUpgradeHosts from '../../Components/ReleaseUpgradeHosts';

const host = (over = {}) => ({
    host_id: 'h1',
    fqdn: 'deb.invalid',
    platform: 'Linux',
    os_name: 'Debian',
    method: 'debian-full-upgrade',
    eligible: true,
    reason: null,
    tool: null,
    current: '12',
    targets: ['13'],
    needs_target: true,
    source: 'agent' as const,
    job: null,
    ...over,
});

describe('ReleaseUpgradeHosts', () => {
    beforeEach(() => {
        vi.mocked(updatesService.getReleaseUpgradeHosts).mockReset();
        vi.mocked(updatesService.startReleaseUpgrade).mockReset();
    });

    test('an eligible host upgrades to the chosen target', async () => {
        vi.mocked(updatesService.getReleaseUpgradeHosts).mockResolvedValue([host()]);
        vi.mocked(updatesService.startReleaseUpgrade).mockResolvedValue({} as never);
        render(<ReleaseUpgradeHosts />);
        expect(await screen.findByText('deb.invalid')).toBeTruthy();
        expect(screen.getByText('Debian release upgrade (APT sources, then full-upgrade)')).toBeTruthy();
        fireEvent.click(screen.getByRole('button', { name: 'Upgrade' }));
        await waitFor(() => expect(updatesService.startReleaseUpgrade).toHaveBeenCalledWith('h1', '13'));
    });

    test('a host that cannot upgrade shows why and its button is disabled', async () => {
        vi.mocked(updatesService.getReleaseUpgradeHosts).mockResolvedValue([
            host({ host_id: 'h2', fqdn: 'nb.invalid', os_name: 'NetBSD', method: 'netbsd-sysupgrade',
                   eligible: false, reason: 'missing_tool', tool: 'sysupgrade (pkgsrc sysutils/sysupgrade)',
                   targets: [] }),
        ]);
        render(<ReleaseUpgradeHosts />);
        expect(
            await screen.findByText('Requires sysupgrade (pkgsrc sysutils/sysupgrade), which is not installed on this host'),
        ).toBeTruthy();
        expect((screen.getByRole('button', { name: 'Upgrade' }) as HTMLButtonElement).disabled).toBe(true);
    });

    test('a typed target is required where none is known', async () => {
        vi.mocked(updatesService.getReleaseUpgradeHosts).mockResolvedValue([
            host({ method: 'freebsd-update', os_name: 'FreeBSD', targets: [] }),
        ]);
        render(<ReleaseUpgradeHosts />);
        const button = (await screen.findByRole('button', { name: 'Upgrade' })) as HTMLButtonElement;
        expect(button.disabled).toBe(true);
        fireEvent.change(screen.getByLabelText('Upgrade to'), { target: { value: '14.3' } });
        // The tooltip wrapper goes away once allowed, so look the button up again.
        expect((screen.getByRole('button', { name: 'Upgrade' }) as HTMLButtonElement).disabled).toBe(false);
    });

    test('a current host is shown up to date, with no upgrade to start', async () => {
        // Production, 2026-12-20: every current Ubuntu host had an active
        // Upgrade button. A host with a release offered still upgrades.
        vi.mocked(updatesService.getReleaseUpgradeHosts).mockResolvedValue([
            host({ host_id: 'u1', fqdn: 'current.invalid', os_name: 'Ubuntu', method: 'do-release-upgrade',
                   current: '26.04', targets: [], needs_target: false }),
            host({ host_id: 'u2', fqdn: 'behind.invalid', os_name: 'Ubuntu', method: 'do-release-upgrade',
                   current: '24.04', targets: ['26.04'], needs_target: false }),
        ]);
        render(<ReleaseUpgradeHosts />);
        expect(await screen.findByText('Up to date: no newer release is offered to this host')).toBeTruthy();
        const buttons = screen.getAllByRole('button', { name: 'Upgrade' }) as HTMLButtonElement[];
        expect(buttons.map(b => b.disabled)).toEqual([true, false]);
    });

    test("the agent's result and a refusal are shown", async () => {
        vi.mocked(updatesService.getReleaseUpgradeHosts).mockResolvedValue([
            host({ method: 'leapp', targets: [], needs_target: false,
                   job: { id: 'j', host_id: 'h1', method: 'leapp', from_version: '9.5', to_version: '10',
                          status: 'failed', error_message: 'leapp found problems', started_at: null,
                          completed_at: null, created_at: null } }),
        ]);
        vi.mocked(updatesService.startReleaseUpgrade).mockRejectedValue(new Error('refused'));
        render(<ReleaseUpgradeHosts />);
        expect(await screen.findByText('leapp found problems')).toBeTruthy();
        expect(screen.getByText('Failed (10)')).toBeTruthy();
        expect(screen.getByText('The newest release the host is offered')).toBeTruthy();
        fireEvent.click(screen.getByRole('button', { name: 'Upgrade' }));
        expect(await screen.findByRole('alert')).toBeTruthy();
    });
});
