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
        installReleaseUpgradeTool: vi.fn(),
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
        vi.mocked(updatesService.installReleaseUpgradeTool).mockReset();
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

    test('a host missing only its tool lists every target and offers the install', async () => {
        // netbsd, production 2026-12-20: 10.1 without pkgsrc sysupgrade showed
        // neither 10.2 nor 11.1 nor a way forward.
        const missing = host({ host_id: 'nb', fqdn: 'nb.invalid', os_name: 'NetBSD', method: 'netbsd-sysupgrade',
                               eligible: false, reason: 'missing_tool',
                               tool: 'sysupgrade (pkgsrc sysutils/sysupgrade)', current: '10.1',
                               targets: ['10.2', '11.1'], install_package: 'sysupgrade' });
        vi.mocked(updatesService.getReleaseUpgradeHosts).mockResolvedValue([missing]);
        vi.mocked(updatesService.installReleaseUpgradeTool).mockResolvedValue({ package: 'sysupgrade' });
        render(<ReleaseUpgradeHosts />);
        expect(await screen.findByText('Available once installed: 10.2, 11.1')).toBeTruthy();
        expect(screen.queryByRole('button', { name: 'Upgrade' })).toBeNull();
        fireEvent.click(screen.getByRole('button', { name: 'Install sysupgrade' }));
        await waitFor(() => expect(updatesService.installReleaseUpgradeTool).toHaveBeenCalledWith('nb'));
        expect(await screen.findByText(/Installing sysupgrade on nb\.invalid/)).toBeTruthy();
    });

    test('once the tool is installed every target is offered with the Upgrade button', async () => {
        vi.mocked(updatesService.getReleaseUpgradeHosts).mockResolvedValue([
            host({ host_id: 'nb', fqdn: 'nb.invalid', os_name: 'NetBSD', method: 'netbsd-sysupgrade',
                   current: '10.1', targets: ['10.2', '11.1'], install_package: null }),
        ]);
        vi.mocked(updatesService.startReleaseUpgrade).mockResolvedValue({} as never);
        render(<ReleaseUpgradeHosts />);
        await screen.findByText('nb.invalid');
        expect(screen.queryByRole('button', { name: 'Install sysupgrade' })).toBeNull();
        fireEvent.mouseDown(screen.getByRole('combobox', { name: 'Upgrade to' }));
        expect(screen.getByRole('option', { name: '10.2' })).toBeTruthy();
        fireEvent.click(screen.getByRole('option', { name: '11.1' }));
        fireEvent.click(screen.getByRole('button', { name: 'Upgrade' }));
        await waitFor(() => expect(updatesService.startReleaseUpgrade).toHaveBeenCalledWith('nb', '11.1'));
    });

    test('a Windows Insider offered no feature update has no upgrade to start', async () => {
        // x13s, production 2026-12-20: "The newest release the host is
        // offered" and an enabled Upgrade button on an Insider Beta host.
        vi.mocked(updatesService.getReleaseUpgradeHosts).mockResolvedValue([
            host({ host_id: 'x13s', fqdn: 'x13s.invalid', platform: 'Windows', os_name: 'Windows',
                   method: 'windows-feature-update', current: '10.0.26320', targets: [], needs_target: false,
                   nothing_offered: true,
                   windows_insider: { channel: 'Beta', preview_builds: true, leaving_at_next_release: true } }),
        ]);
        render(<ReleaseUpgradeHosts />);
        expect(await screen.findByText('Up to date: no newer release is offered to this host')).toBeTruthy();
        expect(screen.queryByText('The newest release the host is offered')).toBeNull();
        expect(screen.getByTestId('windows-insider-badge')).toBeTruthy();
        expect((screen.getByRole('button', { name: 'Upgrade' }) as HTMLButtonElement).disabled).toBe(true);
    });

    test('a Windows host with a listed feature update offers it', async () => {
        vi.mocked(updatesService.getReleaseUpgradeHosts).mockResolvedValue([
            host({ host_id: 'w', fqdn: 'w.invalid', platform: 'Windows', os_name: 'Windows',
                   method: 'windows-feature-update', current: '10.0.26100', targets: ['25H2'],
                   needs_target: false, nothing_offered: false }),
        ]);
        vi.mocked(updatesService.startReleaseUpgrade).mockResolvedValue({} as never);
        render(<ReleaseUpgradeHosts />);
        expect(await screen.findByText('25H2')).toBeTruthy();
        fireEvent.click(screen.getByRole('button', { name: 'Upgrade' }));
        await waitFor(() => expect(updatesService.startReleaseUpgrade).toHaveBeenCalledWith('w', '25H2'));
    });
});
