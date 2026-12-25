// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Full Disk Access on a Mac (ROADMAP 28.17): the host page says "not
// granted" with the steps before the first backup, and the Backups page
// offers the profile when a Mac is among the hosts.

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { vi, beforeEach, test, expect } from 'vitest';

vi.mock('react-i18next', () => {
    const value = {
        t: (k: string, f?: string | Record<string, unknown>, o?: Record<string, unknown>) => {
            let text = typeof f === 'string' ? f : k;
            for (const [name, v] of Object.entries(o ?? {})) text = text.replace(`{{${name}}}`, String(v));
            return text;
        },
        i18n: { language: 'en' },
    };
    return { useTranslation: () => value };
});

vi.mock('../../Services/macFullDiskAccess', () => ({
    saveFullDiskAccessProfile: vi.fn(),
    getFullDiskAccessProfileInfo: vi.fn(),
}));
vi.mock('../../Services/backups', () => ({ recheckBackup: vi.fn() }));

import { getFullDiskAccessProfileInfo, saveFullDiskAccessProfile } from '../../Services/macFullDiskAccess';
import { recheckBackup } from '../../Services/backups';
import FullDiskAccessNotice from '../../Components/MacFullDiskAccess/FullDiskAccessNotice';
import MacFullDiskAccessCard from '../../Components/MacFullDiskAccess/MacFullDiskAccessCard';
import { equipFailureLabel } from '../../Components/Backups/EquipForBackup';
import type { SysManageHost } from '../../Services/hosts';

const t = (k: string, f?: string) => f ?? k;

const mac = (fda?: Record<string, string> | null): SysManageHost =>
    ({
        id: 'h1',
        fqdn: 'mac.example',
        platform: 'macOS',
        agent_capabilities: fda === undefined ? { commands: ['x'] } : { commands: ['x'], full_disk_access: fda },
    }) as unknown as SysManageHost;

beforeEach(() => {
    vi.mocked(saveFullDiskAccessProfile).mockReset();
    vi.mocked(recheckBackup).mockReset();
    vi.mocked(getFullDiskAccessProfileInfo).mockReset();
});

test('a Mac without the grant shows the warning, the steps and its interpreter', () => {
    render(<FullDiskAccessNotice host={mac({ state: 'denied', program: '/opt/sysmanage-agent/python/bin/python3.12' })} />);
    expect(screen.getByText('Full Disk Access not granted')).toBeTruthy();
    expect(screen.getByText(/Grant it before the first backup/)).toBeTruthy();
    expect(screen.getByText(/enter \/opt\/sysmanage-agent\/python\/bin\/python3.12 and turn it on/)).toBeTruthy();
    expect(screen.getByText(/Do the same for \/usr\/local\/sbin\/restate/)).toBeTruthy();
});

test('nothing shows when granted, unreported, or not a Mac', () => {
    const { container, rerender } = render(<FullDiskAccessNotice host={mac({ state: 'granted' })} />);
    expect(container.textContent).toBe('');
    rerender(<FullDiskAccessNotice host={mac()} />);
    expect(container.textContent).toBe('');
    const linux = { ...mac({ state: 'denied' }), platform: 'Linux' } as SysManageHost;
    rerender(<FullDiskAccessNotice host={linux} />);
    expect(container.textContent).toBe('');
});

test('an unknown state is an info notice with the default interpreter path', () => {
    render(<FullDiskAccessNotice host={mac({ state: 'unknown' })} />);
    expect(screen.getByText('Full Disk Access not known')).toBeTruthy();
    expect(screen.getByText(/python3.12 and turn it on/)).toBeTruthy();
});

test('download and check again', async () => {
    vi.mocked(saveFullDiskAccessProfile).mockResolvedValue(undefined);
    vi.mocked(recheckBackup).mockResolvedValue({ command_id: 'c1' });
    render(<FullDiskAccessNotice host={mac({ state: 'denied' })} />);
    fireEvent.click(screen.getByText('Download Full Disk Access profile'));
    await waitFor(() => expect(saveFullDiskAccessProfile).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByText('Check again'));
    await waitFor(() => expect(recheckBackup).toHaveBeenCalledWith('h1'));
    expect(await screen.findByText(/Asked the agent to check again/)).toBeTruthy();
});

test('a failed download or check says so', async () => {
    vi.mocked(saveFullDiskAccessProfile).mockRejectedValue(new Error('no'));
    vi.mocked(recheckBackup).mockRejectedValue(new Error('403'));
    render(<FullDiskAccessNotice host={mac({ state: 'denied' })} />);
    fireEvent.click(screen.getByText('Download Full Disk Access profile'));
    expect(await screen.findByText('The profile could not be downloaded.')).toBeTruthy();
    fireEvent.click(screen.getByText('Check again'));
    expect(await screen.findByText('The agent could not be asked to check again.')).toBeTruthy();
});

test('the Backups card shows only with a Mac, and says whether the profile is signed', async () => {
    const { container, rerender } = render(<MacFullDiskAccessCard show={false} />);
    expect(container.textContent).toBe('');
    expect(getFullDiskAccessProfileInfo).not.toHaveBeenCalled();
    vi.mocked(getFullDiskAccessProfileInfo).mockResolvedValue({
        signed: false,
        team_id: 'M2M9W5M6KG',
        filename: 'SysManage-Full-Disk-Access.mobileconfig',
        signed_path: '/var/lib/sysmanage/macos/SysManage-Full-Disk-Access.mobileconfig',
        programs: [],
    });
    rerender(<MacFullDiskAccessCard show />);
    expect(await screen.findByText(/serves the profile unsigned/)).toBeTruthy();
    expect(screen.getByText(/Team ID M2M9W5M6KG/)).toBeTruthy();
    vi.mocked(saveFullDiskAccessProfile).mockRejectedValue(new Error('no'));
    fireEvent.click(screen.getByText('Download Full Disk Access profile'));
    expect(await screen.findByText('The profile could not be downloaded.')).toBeTruthy();
});

test('the signed profile is named as such', async () => {
    vi.mocked(getFullDiskAccessProfileInfo).mockResolvedValue({
        signed: true,
        team_id: 'M2M9W5M6KG',
        filename: 'f',
        signed_path: '/p',
        programs: [],
    });
    render(<MacFullDiskAccessCard show />);
    expect(await screen.findByText('This server serves the profile signed with the Developer ID.')).toBeTruthy();
});

test('Equip names a refused signature', () => {
    expect(equipFailureLabel(t as never, 'signature_refused')).toMatch(/not signed with the Developer ID/);
});
