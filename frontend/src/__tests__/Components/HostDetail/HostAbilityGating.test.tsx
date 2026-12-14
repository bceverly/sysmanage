// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// ROADMAP 28.16 (G1): host actions read the agent's capability report and
// are DISABLED with the reason, never hidden; the capabilities card names
// the agent's privilege mode and the not_privileged reason.

import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, test, vi } from 'vitest';
import { MemoryRouter } from 'react-router';

vi.mock('react-i18next', () => {
    const t = (key: string, fallback?: string, opts?: Record<string, unknown>) => {
        let s = typeof fallback === 'string' ? fallback : key;
        if (opts) {
            for (const [k, v] of Object.entries(opts)) {
                s = s.replace(`{{${k}}}`, String(v));
            }
        }
        return s;
    };
    return { useTranslation: () => ({ t, i18n: { language: 'en' } }) };
});

vi.mock('../../../Services/permissions', () => ({
    hasPermissionSync: () => true,
    SecurityRoles: { UPDATE_AGENT: 'u', APPROVE_HOST_REGISTRATION: 'a' },
}));

import HostDetailHeader from '../../../Components/HostDetail/HostDetailHeader';
import HostCapabilitiesCard from '../../../Components/HostDetail/HostCapabilitiesCard';
import type { SysManageHost } from '../../../Services/hosts';

const baseHost = {
    id: 'h1',
    fqdn: 'netbsd.example',
    active: true,
    is_agent_privileged: true,
    platform: 'NetBSD',
} as unknown as SysManageHost;

const renderHeader = (host: SysManageHost) => render(
    <MemoryRouter>
        <HostDetailHeader
            host={host}
            hostId="h1"
            canEditHostname
            handleHostnameEditClick={vi.fn()}
            handleRequestPackages={vi.fn()}
            handleRebootClick={vi.fn()}
            handleShutdownClick={vi.fn()}
            handleReenrollClick={vi.fn()}
            handleUpdateAgent={vi.fn()}
        />
    </MemoryRouter>,
);

describe('HostDetailHeader gating', () => {
    test('an agent that cannot update itself gets a disabled Update Agent with the reason', async () => {
        const host = {
            ...baseHost,
            agent_capabilities: {
                schema_version: 1,
                commands: ['reboot_system', 'shutdown_system', 'collect_available_packages', 'change_hostname'],
                unavailable: { agent_update: 'no_handler' },
                privilege: { mode: 'root', root: true },
            },
        } as unknown as SysManageHost;
        renderHeader(host);
        const button = screen.getByRole('button', { name: /Update Agent/ });
        expect(button).toBeDisabled();
        expect(screen.getByRole('button', { name: /Reboot/ })).toBeEnabled();
        fireEvent.mouseOver(button.parentElement as HTMLElement);
        expect(await screen.findByText('Not built into this agent')).toBeInTheDocument();
    });

    test('an unprivileged agent: reboot and shutdown disabled, not hidden', () => {
        const host = {
            ...baseHost,
            agent_capabilities: {
                schema_version: 1,
                commands: ['update_agent', 'collect_available_packages'],
                unavailable: { power: 'not_privileged', hostname: 'not_privileged' },
                privilege: { mode: 'none', root: false },
            },
        } as unknown as SysManageHost;
        renderHeader(host);
        expect(screen.getByRole('button', { name: /Reboot/ })).toBeDisabled();
        expect(screen.getByRole('button', { name: /Shutdown/ })).toBeDisabled();
        expect(screen.getByRole('button', { name: /Update Agent/ })).toBeEnabled();
        expect(screen.getByRole('button', { name: /Edit Hostname/ })).toBeDisabled();
    });

    test('an older agent (no report) keeps every action', () => {
        renderHeader(baseHost);
        expect(screen.getByRole('button', { name: /Update Agent/ })).toBeEnabled();
        expect(screen.getByRole('button', { name: /Reboot/ })).toBeEnabled();
    });
});

describe('HostCapabilitiesCard privilege', () => {
    test('names an unprivileged agent and labels not_privileged', () => {
        render(
            <HostCapabilitiesCard
                limited
                report={{
                    schema_version: 1,
                    capabilities: ['inventory'],
                    commands: ['get_system_info'],
                    unavailable: { users_groups: 'not_privileged' },
                    privilege: { mode: 'none', root: false },
                }}
            />,
        );
        expect(screen.getByText('No root access: privileged actions are unavailable')).toBeInTheDocument();
        expect(screen.getByText(/users_groups -- The agent has no root access/)).toBeInTheDocument();
    });

    test('a sudo agent names its escalation tool', () => {
        render(
            <HostCapabilitiesCard
                report={{ schema_version: 1, commands: ['get_system_info'], privilege: { mode: 'sudo', root: false, escalation: 'doas' } }}
            />,
        );
        expect(screen.getByText('Runs unprivileged and elevates through doas')).toBeInTheDocument();
    });
});
