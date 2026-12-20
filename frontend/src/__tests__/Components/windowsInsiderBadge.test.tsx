// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// A Windows Insider host is flagged "Windows Insider (channel)" with an
// information icon that says what that means (2026-12-20, production x13s).

import { render, screen } from '@testing-library/react';
import { describe, it, expect, vi } from 'vitest';
import type { TFunction } from 'i18next';
import type { GridRenderCellParams } from '@mui/x-data-grid';

import WindowsInsiderBadge, { windowsInsiderHelp } from '../../Components/WindowsInsiderBadge';
import HostSoftwareChangesTab from '../../Components/HostDetail/HostSoftwareChangesTab';
import { buildHostColumns } from '../../Components/hostsColumns';
import type { SysManageHost } from '../../Services/hosts';

vi.mock('react-i18next', () => {
  const t = (key: string, fallback?: unknown, opts?: Record<string, unknown>) => {
    if (typeof fallback !== 'string') return key;
    return fallback.replace(/\{\{(\w+)\}\}/g, (whole, name) => (opts && name in opts ? String(opts[name]) : whole));
  };
  return { useTranslation: () => ({ t }) };
});
vi.mock('react-router', () => ({ useParams: () => ({}) }));
vi.mock('../../Components/AutoUpdates/HostAutoUpdatesCard', () => ({ default: () => null }));
vi.mock('../../Services/permissions', () => ({
  hasPermission: () => Promise.resolve(false),
  SecurityRoles: {},
}));
vi.mock('../../Services/usePermission', () => ({ usePermission: () => false }));

const t = ((key: string, fallback?: unknown, opts?: Record<string, unknown>) =>
  typeof fallback === 'string'
    ? fallback.replace(/\{\{(\w+)\}\}/g, (whole, name) => (opts && name in opts ? String(opts[name]) : whole))
    : key) as unknown as TFunction;

const BETA = { channel: 'Beta', preview_builds: true, leaving_at_next_release: false };

describe('WindowsInsiderBadge', () => {
  it('names the program and the channel, with the help on the icon', () => {
    render(<WindowsInsiderBadge insider={BETA} />);
    expect(screen.getByTestId('windows-insider-badge')).toHaveTextContent('Windows Insider (Beta)');
    const help = screen.getByTestId('windows-insider-info').getAttribute('aria-label') ?? '';
    expect(help).toContain('preview builds (Beta channel)');
    expect(help).toContain('no security fixes or CVE data');
    expect(help).toContain('stop getting preview builds when the next version is released');
  });

  it('renders nothing for a host that is not an Insider', () => {
    const { container } = render(<WindowsInsiderBadge insider={null} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('says when the host already leaves at the next release', () => {
    const help = windowsInsiderHelp(t, { ...BETA, leaving_at_next_release: true });
    expect(help).toContain('set to leave the Insider program when the next version');
    expect(help).not.toContain('reinstall');
  });

  it('explains Release Preview differently: its builds are serviced', () => {
    const help = windowsInsiderHelp(t, { channel: 'Release Preview', preview_builds: false });
    expect(help).toContain('Release Preview channel');
    expect(help).toContain('graded as usual');
    expect(help).not.toContain('no security fixes');
  });

  it('works without a known channel', () => {
    render(<WindowsInsiderBadge insider={{ channel: null, preview_builds: true }} />);
    expect(screen.getByTestId('windows-insider-badge')).toHaveTextContent(/^Windows Insider$/);
  });
});

describe('where the badge appears', () => {
  it('the hosts list, next to the OS', () => {
    const columns = buildHostColumns({
      t, navigate: vi.fn(), canViewHostDetails: true, tableData: [], hasHealthData: false,
    } as unknown as Parameters<typeof buildHostColumns>[0]);
    const column = columns.find(c => c.field === 'platform')!;
    const row: Partial<SysManageHost> = { platform: 'Windows', windows_insider: BETA };
    render(<>{column.renderCell?.({ row, value: 'Windows', formattedValue: 'Windows' } as unknown as GridRenderCellParams)}</>);
    expect(screen.getByText('Windows')).toBeInTheDocument();
    expect(screen.getByTestId('windows-insider-badge')).toHaveTextContent('Windows Insider (Beta)');
  });

  it("the host's updates area, with the explanation spelled out", () => {
    render(
      <HostSoftwareChangesTab
        installationHistory={[]}
        installationHistoryLoading={false}
        handleViewInstallationLog={vi.fn()}
        handleDeleteInstallation={vi.fn()}
        windowsInsider={BETA}
      />,
    );
    expect(screen.getByTestId('windows-insider-badge')).toBeInTheDocument();
    expect(screen.getByText(/Windows Update offers it new preview builds/)).toBeInTheDocument();
  });
});
