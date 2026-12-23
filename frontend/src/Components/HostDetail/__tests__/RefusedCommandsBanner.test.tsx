// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import { render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import RefusedCommandsBanner, { commandClassLabel } from '../RefusedCommandsBanner';
import { commandPolicyService } from '../../../Services/commandPolicy';

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        // Return the English fallback so assertions read as the user sees it.
        t: (_key: string, fallback?: string, params?: Record<string, string>) =>
            (fallback ?? _key).replace(/\{\{(\w+)\}\}/g, (_m, name) => params?.[name] ?? ''),
    }),
}));

vi.mock('../../../Services/commandPolicy', () => ({
    commandPolicyService: { refusedCommands: vi.fn() },
}));

const refusedCommands = vi.mocked(commandPolicyService.refusedCommands);

describe('RefusedCommandsBanner', () => {
    afterEach(() => {
        refusedCommands.mockReset();
    });

    it('shows nothing when the host refused nothing', async () => {
        refusedCommands.mockResolvedValue({ window_days: 7, refusals: [] });
        render(<RefusedCommandsBanner hostId="h-1" />);
        await waitFor(() => expect(refusedCommands).toHaveBeenCalledWith('h-1'));
        expect(screen.queryByTestId('refused-commands-banner')).toBeNull();
    });

    it('names each refused command as refused by the host policy, not a failure', async () => {
        refusedCommands.mockResolvedValue({
            window_days: 7,
            refusals: [
                {
                    timestamp: '2026-12-18T10:00:00',
                    command_type: 'install_packages',
                    command_class: 'updates',
                    allowed_classes: ['inventory'],
                },
                {
                    timestamp: '2026-12-18T09:00:00',
                    command_type: 'execute_script',
                    command_class: 'scripts',
                    allowed_classes: ['inventory'],
                },
            ],
        });
        render(<RefusedCommandsBanner hostId="h-1" />);
        expect(await screen.findByTestId('refused-commands-banner')).toBeTruthy();
        expect(screen.getByText("Refused by this host's command policy")).toBeTruthy();
        expect(screen.getByText(/install_packages \(Software updates are not accepted\)/)).toBeTruthy();
        expect(screen.getByText(/execute_script \(Scripts and code are not accepted\)/)).toBeTruthy();
        expect(screen.getByText('Accepted here: Inventory')).toBeTruthy();
        expect(screen.getByText(/only the host's administrator can/)).toBeTruthy();
    });

    it('shows no banner rather than a wrong one when the request fails', async () => {
        refusedCommands.mockRejectedValue(new Error('403'));
        render(<RefusedCommandsBanner hostId="h-1" />);
        await waitFor(() => expect(refusedCommands).toHaveBeenCalled());
        expect(screen.queryByTestId('refused-commands-banner')).toBeNull();
    });

    it('labels every class the agent knows and passes an unknown one through', () => {
        const t = ((_key: string, fallback?: string) => fallback ?? _key) as never;
        expect(commandClassLabel(t, 'backups')).toBe('Backups');
        expect(commandClassLabel(t, 'unclassified')).toBe('Unclassified commands');
        expect(commandClassLabel(t, 'brand_new')).toBe('brand_new');
    });
});

// Same moment, same zone as the capabilities card: naive UTC from the server
// is shown in the reader's local time (US Eastern here), never as local.
describe('RefusedCommandsBanner time', () => {
    afterEach(() => {
        vi.unstubAllEnvs();
        refusedCommands.mockReset();
    });

    it('shows a naive UTC refusal time in the reader\'s local zone', async () => {
        vi.stubEnv('TZ', 'America/New_York');
        refusedCommands.mockResolvedValue({
            window_days: 7,
            refusals: [
                {
                    timestamp: '2026-12-23T09:27:12',
                    command_type: 'install_packages',
                    command_class: 'updates',
                    allowed_classes: ['inventory'],
                },
            ],
        });
        render(<RefusedCommandsBanner hostId="h-1" />);
        const item = await screen.findByText(/install_packages \(Software updates/);
        expect(item.textContent).toContain('4:27:12');
        expect(item.textContent).not.toContain('9:27:12');
    });
});
