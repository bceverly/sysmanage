// Copyright (c) 2024-2027 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// A failed Ubuntu Pro attach (2026-12-28): flagged in the hosts grid, with
// the agent's own error on hover, so a failure is noticed.

import { fireEvent, render, screen } from '@testing-library/react';
import { describe, it, expect, vi } from 'vitest';
import type { TFunction } from 'i18next';
import type { GridRenderCellParams } from '@mui/x-data-grid';

vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (_k: string, fallback?: string | object) =>
    (typeof fallback === 'string' ? fallback : _k) }),
}));

import { buildHostColumns } from '../../Components/hostsColumns';
import HostUbuntuProTab from '../../Components/HostDetail/HostUbuntuProTab';
import type { SysManageHost, UbuntuProInfo } from '../../Services/hosts';

const t = ((key: string, fallback?: string | object) =>
  (typeof fallback === 'string' ? fallback : key)) as unknown as TFunction;

const statusCell = (row: Partial<SysManageHost>) => {
  const columns = buildHostColumns({
    t, navigate: vi.fn(), canViewHostDetails: true, tableData: [], hasHealthData: false,
  } as unknown as Parameters<typeof buildHostColumns>[0]);
  const status = columns.find(c => c.field === 'status')!;
  return render(<>{status.renderCell?.({ row, value: row.status } as unknown as GridRenderCellParams)}</>);
};

const ERROR = 'Failed to attach Ubuntu Pro: Command timed out after 180 seconds';

describe('Ubuntu Pro attach failed', () => {
  it('flags the host in the grid, with the agent\'s error on hover', async () => {
    statusCell({ id: '1', status: 'up', last_access: new Date().toISOString(),
      ubuntu_pro_attach_failed_at: '2026-12-28T12:00:00+00:00',
      ubuntu_pro_attach_error: ERROR } as Partial<SysManageHost>);
    const chip = screen.getByTestId('ubuntu-pro-attach-failed');
    expect(chip).toHaveTextContent('Pro attach failed');
    expect(chip.className).toMatch(/colorError/);
    fireEvent.mouseOver(chip);
    expect(await screen.findByRole('tooltip')).toHaveTextContent(ERROR);
  });

  it('says what failed when the agent gave no error', async () => {
    statusCell({ id: '1', status: 'up', last_access: new Date().toISOString(),
      ubuntu_pro_attach_failed_at: '2026-12-28T12:00:00+00:00',
      ubuntu_pro_attach_error: null } as Partial<SysManageHost>);
    fireEvent.mouseOver(screen.getByTestId('ubuntu-pro-attach-failed'));
    expect(await screen.findByRole('tooltip')).toHaveTextContent('The last Ubuntu Pro attach failed');
  });

  it('is not flagged otherwise', () => {
    statusCell({ id: '1', status: 'up', last_access: new Date().toISOString(),
      ubuntu_pro_attach_failed_at: null } as Partial<SysManageHost>);
    expect(screen.queryByTestId('ubuntu-pro-attach-failed')).toBeNull();
  });
});

const tab = (info: Partial<UbuntuProInfo>) => {
  const props = {
    host: { id: '1', is_agent_privileged: false } as SysManageHost,
    ubuntuProInfo: { available: true, attached: false, services: [], ...info } as UbuntuProInfo,
    ubuntuProAttaching: false, ubuntuProDetaching: false, canAttachUbuntuPro: false,
    canDetachUbuntuPro: false, servicesEditMode: false, servicesSaving: false, servicesMessage: '',
    editedServices: {}, handleUbuntuProAttach: vi.fn(), handleUbuntuProDetach: vi.fn(),
    handleServicesEditToggle: vi.fn(), handleServicesSave: vi.fn(), handleServiceToggle: vi.fn(),
    getEditedServiceLabel: vi.fn(),
  };
  return render(<HostUbuntuProTab {...props} />);
};

describe('Ubuntu Pro tab: attach failed', () => {
  it('shows when the last attach failed, and the agent\'s error', () => {
    tab({ ubuntu_pro_attach_failed_at: '2026-12-28T12:00:00+00:00', ubuntu_pro_attach_error: ERROR });
    const notice = screen.getByTestId('ubuntu-pro-attach-failed-notice');
    expect(notice).toHaveTextContent('The last Ubuntu Pro attach failed');
    expect(notice).toHaveTextContent(ERROR);
  });

  it('shows nothing without a failure', () => {
    tab({ ubuntu_pro_attach_failed_at: null });
    expect(screen.queryByTestId('ubuntu-pro-attach-failed-notice')).toBeNull();
  });
});
