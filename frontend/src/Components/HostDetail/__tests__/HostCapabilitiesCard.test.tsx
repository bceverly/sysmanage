// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import { render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import HostCapabilitiesCard from '../HostCapabilitiesCard';

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        // Return the English fallback so assertions read as the user sees it.
        t: (_key: string, fallback?: string, params?: Record<string, string>) =>
            (fallback ?? _key).replace(/\{\{(\w+)\}\}/g, (_m, name) => params?.[name] ?? ''),
    }),
}));

describe('HostCapabilitiesCard', () => {
    it('reads as UNKNOWN when the agent never advertised', () => {
        // The important case: an agent that has not upgraded reports nothing,
        // and calling that "full" would state something the server cannot know.
        render(<HostCapabilitiesCard report={null} limited={null} />);
        expect(screen.getByText(/has not advertised/i)).toBeTruthy();
        expect(screen.queryByText('Full')).toBeNull();
        expect(screen.queryByText('Limited')).toBeNull();
    });

    it('shows Full for an agent with no gaps', () => {
        render(
            <HostCapabilitiesCard
                report={{ capabilities: ['packages'], commands: ['install_package'] }}
                limited={false}
            />
        );
        expect(screen.getByText('Full')).toBeTruthy();
        expect(screen.getByText('packages')).toBeTruthy();
    });

    it('shows Limited and names the unavailable group WITH its reason', () => {
        render(
            <HostCapabilitiesCard
                report={{
                    capabilities: ['packages'],
                    unavailable: { virtualization: 'no_handler' },
                }}
                limited={true}
            />
        );
        expect(screen.getByText('Limited')).toBeTruthy();
        expect(screen.getByText(/virtualization/)).toBeTruthy();
        expect(screen.getByText(/Not built into this agent/)).toBeTruthy();
    });

    it('names the missing tool, per platform', () => {
        // "A required tool is not installed" left the operator guessing which.
        const { unmount } = render(
            <HostCapabilitiesCard
                report={{ unavailable: { config_management: 'missing_tool' } }}
                limited={true}
                platform="Linux"
            />
        );
        expect(screen.getByText(/Requires ansible-core/)).toBeTruthy();
        unmount();
        render(
            <HostCapabilitiesCard
                report={{ unavailable: { config_management: 'missing_tool' } }}
                limited={true}
                platform="Windows"
            />
        );
        expect(screen.getByText(/Requires DSC/)).toBeTruthy();
    });

    it('keeps the generic text for a group with no known tool', () => {
        render(
            <HostCapabilitiesCard
                report={{ unavailable: { scripts: 'missing_tool' } }}
                limited={true}
            />
        );
        expect(screen.getByText(/A required tool is not installed/)).toBeTruthy();
    });

    it('shows an UNKNOWN reason code rather than swallowing it', () => {
        // A newer agent may send a code this build has no translation for.
        // Hiding it would leave the operator with a gap and no explanation.
        render(
            <HostCapabilitiesCard
                report={{ unavailable: { secrets: 'some_future_reason' } }}
                limited={true}
            />
        );
        expect(screen.getByText(/some_future_reason/)).toBeTruthy();
    });

    it('lists an optional tool apart from real gaps, not as Unavailable', () => {
        render(
            <HostCapabilitiesCard
                report={{ unavailable: { config_management: 'missing_tool', scripts: 'no_handler' } }}
                limited
                platform="Linux"
            />
        );
        expect(screen.getByText('Available once its tool is installed')).toBeTruthy();
        expect(
            screen.getByText('config_management -- Requires ansible-core, which is not installed on this host')
        ).toBeTruthy();
        // only the real gap is under Unavailable
        expect(screen.getByText('Unavailable')).toBeTruthy();
        expect(screen.getByText('scripts -- Not built into this agent')).toBeTruthy();
    });

    it('shows no Unavailable heading when the only gap is an optional tool', () => {
        render(
            <HostCapabilitiesCard
                report={{ unavailable: { config_management: 'missing_tool' } }}
                limited={false}
                platform="Linux"
            />
        );
        expect(screen.queryByText('Unavailable')).toBeNull();
        expect(screen.getByText('Full')).toBeTruthy();
    });

    it('tells an agent that still wants an NFS client for backups to upgrade', () => {
        // 28.10: backups go through restate-proxy; Equip installs no NFS client.
        render(
            <HostCapabilitiesCard
                report={{ unavailable: { backup: 'missing_nfs_client' } }}
                limited={true}
                platform="Linux"
            />
        );
        expect(screen.getByText('Unavailable')).toBeTruthy();
        expect(screen.getByText('backup -- Upgrade the agent')).toBeTruthy();
    });

    it('lists partially-supported groups with a count', () => {
        render(
            <HostCapabilitiesCard
                report={{ partial: { virtualization: ['initialize_kvm', 'delete_vm'] } }}
                limited={true}
            />
        );
        expect(screen.getByText('virtualization (2)')).toBeTruthy();
    });

    it('tolerates a report with no optional fields at all', () => {
        // normalize_report() guarantees `commands`, but the others can be
        // absent/empty; the card must not throw on a minimal report.
        render(<HostCapabilitiesCard report={{ commands: ['x'] }} limited={false} />);
        expect(screen.getByText('Full')).toBeTruthy();
    });
});

// The server sends naive UTC ("2026-12-23T09:27:12", no "Z").  Parsed as-is,
// the browser reads it as local time, so a US Eastern reader saw "9:27:12 AM"
// here while the refused-commands banner showed the same moment as 4:27:12 AM.
describe('HostCapabilitiesCard report time', () => {
    beforeEach(() => {
        vi.stubEnv('TZ', 'America/New_York');
    });
    afterEach(() => {
        vi.unstubAllEnvs();
    });

    it('shows a naive UTC report time in the reader\'s local zone', () => {
        render(
            <HostCapabilitiesCard
                report={{ capabilities: ['packages'] }}
                limited={false}
                updatedAt="2026-12-23T09:27:12"
            />
        );
        const line = screen.getByText(/^Reported:/).textContent ?? '';
        expect(line).toContain('4:27:12');
        expect(line).not.toContain('9:27:12');
    });

    it('keeps an explicit offset as sent', () => {
        render(
            <HostCapabilitiesCard
                report={{ capabilities: ['packages'] }}
                limited={false}
                updatedAt="2026-12-23T09:27:12+00:00"
            />
        );
        expect(screen.getByText(/^Reported:/).textContent).toContain('4:27:12');
    });
});
