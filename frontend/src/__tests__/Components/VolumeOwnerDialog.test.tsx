// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// A Mac's volume owner password (2026-12-20): set, replace and remove in a
// dialog that explains how it is kept, never shows the password again, and
// offers changes only to holders of the role.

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

vi.mock('../../Services/volumeOwner', () => ({
    volumeOwnerService: { get: vi.fn(), set: vi.fn(), clear: vi.fn() },
}));

const role = vi.hoisted(() => ({ held: true }));
vi.mock('../../Services/usePermission', () => ({ usePermission: () => role.held }));

import { volumeOwnerService } from '../../Services/volumeOwner';
import VolumeOwnerDialog from '../../Components/VolumeOwnerDialog';
import VolumeOwnerRowAction, { showsVolumeOwner } from '../../Components/VolumeOwnerRowAction';

const SET = {
    set: true,
    username: 'admin',
    set_at: '2026-12-20T10:00:00',
    set_by: 'op@example.com',
    last_sent_at: null,
};

beforeEach(() => {
    role.held = true;
    vi.mocked(volumeOwnerService.set).mockReset();
    vi.mocked(volumeOwnerService.clear).mockReset();
});

const renderDialog = (status: typeof SET | { set: false } | null, onChanged = vi.fn(), onClose = vi.fn()) =>
    render(
        <VolumeOwnerDialog
            open
            hostId="h1"
            hostName="mac.example"
            status={status}
            onClose={onClose}
            onChanged={onChanged}
        />,
    );

test('explains why it is needed and how it is protected', () => {
    renderDialog({ set: false });
    expect(screen.getByText(/only with the password of a volume owner/)).toBeInTheDocument();
    expect(screen.getByText(/keeps the password in its vault \(OpenBAO\), never in its database/)).toBeInTheDocument();
    expect(screen.getByText(/never written to the Mac's disk/)).toBeInTheDocument();
});

test('sets the password and sends it only to the server', async () => {
    const onChanged = vi.fn();
    vi.mocked(volumeOwnerService.set).mockResolvedValue(SET);
    renderDialog({ set: false }, onChanged);
    const save = screen.getByRole('button', { name: 'Save' });
    expect(save).toBeDisabled();
    fireEvent.change(screen.getByLabelText('Account name of a volume owner'), { target: { value: ' admin ' } });
    const password = screen.getByLabelText('Password');
    expect(password).toHaveAttribute('type', 'password');
    fireEvent.change(password, { target: { value: 's3cret' } });
    fireEvent.click(save);
    await waitFor(() => expect(volumeOwnerService.set).toHaveBeenCalledWith('h1', 'admin', 's3cret'));
    expect(onChanged).toHaveBeenCalledWith(SET);
});

test('a set password shows who set it, with Replace and Remove', async () => {
    const onChanged = vi.fn();
    vi.mocked(volumeOwnerService.clear).mockResolvedValue({ set: false });
    renderDialog(SET, onChanged);
    expect(screen.getByText(/Set by op@example.com on .* for the account admin\./)).toBeInTheDocument();
    expect(screen.queryByLabelText('Password')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Replace' }));
    expect(screen.getByLabelText('Password')).toHaveValue('');
    fireEvent.click(screen.getByRole('button', { name: 'Remove' }));
    fireEvent.click(screen.getByRole('button', { name: 'Remove the password' }));
    await waitFor(() => expect(volumeOwnerService.clear).toHaveBeenCalledWith('h1'));
    expect(onChanged).toHaveBeenCalledWith({ set: false });
});

test('without the role nothing can be changed', () => {
    role.held = false;
    renderDialog(SET);
    expect(screen.getByText('Changing it needs the Manage Volume Owner Passwords role.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Replace' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Remove' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Save' })).not.toBeInTheDocument();
});

test('a failed save says so', async () => {
    vi.mocked(volumeOwnerService.set).mockRejectedValue(new Error('down'));
    renderDialog({ set: false });
    fireEvent.change(screen.getByLabelText('Account name of a volume owner'), { target: { value: 'admin' } });
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'x' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByText('The password could not be saved.')).toBeInTheDocument();
});

test('the OS Upgrades row offers it where the upgrade waits for one', () => {
    const row = { host_id: 'h1', fqdn: 'mac.example', reason: 'needs_volume_owner', volume_owner: { set: false } };
    expect(showsVolumeOwner(row)).toBe(true);
    expect(showsVolumeOwner({ ...row, reason: 'not_privileged' })).toBe(false);
    expect(showsVolumeOwner({ ...row, volume_owner: undefined })).toBe(false);
    expect(showsVolumeOwner({ ...row, reason: null, volume_owner: SET })).toBe(true);
    render(<VolumeOwnerRowAction row={row} onChanged={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: 'Set volume owner password' }));
    expect(screen.getByText('Volume owner password for mac.example')).toBeInTheDocument();
});

test('the host page shows it on an Apple Silicon Mac only', async () => {
    const { default: VolumeOwnerNotice } = await import('../../Components/HostDetail/VolumeOwnerNotice');
    vi.mocked(volumeOwnerService.get).mockResolvedValue({ set: false, needed: true, key_problem: null });
    const mac = { id: 'h1', fqdn: 'mac.example', platform: 'macOS' } as never;
    const { unmount } = render(<VolumeOwnerNotice host={mac} />);
    expect(await screen.findByRole('button', { name: 'Set volume owner password' })).toBeInTheDocument();
    unmount();
    vi.mocked(volumeOwnerService.get).mockClear();
    const linux = { id: 'h2', fqdn: 'linux.example', platform: 'Linux' } as never;
    const { container } = render(<VolumeOwnerNotice host={linux} />);
    expect(container).toBeEmptyDOMElement();
    expect(volumeOwnerService.get).not.toHaveBeenCalled();
});
