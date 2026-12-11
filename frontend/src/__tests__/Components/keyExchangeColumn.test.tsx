// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Post-quantum (28.18): the hosts grid shows which hosts still connect with
// classical key exchange.

import { render, screen } from '@testing-library/react';
import { describe, it, expect, vi } from 'vitest';
import type { TFunction } from 'i18next';
import type { GridRenderCellParams } from '@mui/x-data-grid';

import { buildHostColumns } from '../../Components/hostsColumns';
import type { SysManageHost } from '../../Services/hosts';

const t = ((key: string, fallback?: string | object) =>
  (typeof fallback === 'string' ? fallback : key)) as unknown as TFunction;

const cell = (row: Partial<SysManageHost>) => {
  const columns = buildHostColumns({
    t, navigate: vi.fn(), canViewHostDetails: true, tableData: [], hasHealthData: false,
  } as unknown as Parameters<typeof buildHostColumns>[0]);
  const column = columns.find(c => c.field === 'tls_status')!;
  return render(<>{column.renderCell?.({ row, value: row.tls_status } as unknown as GridRenderCellParams)}</>);
};

describe('Key exchange column', () => {
  it('marks a post-quantum host', () => {
    cell({ approval_status: 'approved', tls_status: 'post_quantum', tls_group: 'X25519MLKEM768' });
    expect(screen.getByTestId('key-exchange-chip')).toHaveTextContent('Post-quantum');
  });

  it('marks a classical host and names its group and library', () => {
    cell({ approval_status: 'approved', tls_status: 'classical', tls_group: 'X25519', tls_library: 'OpenSSL 3.0.13' });
    const chip = screen.getByTestId('key-exchange-chip');
    expect(chip).toHaveTextContent('Classical');
    expect(chip.getAttribute('title')).toContain('(X25519, OpenSSL 3.0.13)');
  });

  it('shows nothing for a host not yet approved', () => {
    cell({ approval_status: 'pending', tls_status: 'classical' });
    expect(screen.queryByTestId('key-exchange-chip')).toBeNull();
  });
});

// 28.23: the agent channel beside it, so the upgrade lane is visible per host.
const channelCell = (row: Partial<SysManageHost>) => {
  const columns = buildHostColumns({
    t, navigate: vi.fn(), canViewHostDetails: true, tableData: [], hasHealthData: false,
  } as unknown as Parameters<typeof buildHostColumns>[0]);
  const column = columns.find(c => c.field === 'pq_channel')!;
  return render(<>{column.renderCell?.({ row, value: row.pq_channel } as unknown as GridRenderCellParams)}</>);
};

describe('Agent channel column', () => {
  it('marks an agent on the post-quantum channel', () => {
    channelCell({ approval_status: 'approved', pq_channel: 'authenticated' });
    expect(screen.getByTestId('agent-channel-chip')).toHaveTextContent('Post-quantum');
  });

  it('marks an agent without it and says what that means once required', () => {
    channelCell({ approval_status: 'approved', pq_channel: 'none' });
    const chip = screen.getByTestId('agent-channel-chip');
    expect(chip).toHaveTextContent('None');
    expect(chip.getAttribute('title')).toContain('receives only the agent update');
  });

  it('says unknown before the agent has connected to this server', () => {
    channelCell({ approval_status: 'approved', pq_channel: null });
    expect(screen.getByTestId('agent-channel-chip')).toHaveTextContent('Unknown');
  });

  it('shows nothing for a host not yet approved', () => {
    channelCell({ approval_status: 'pending', pq_channel: 'none' });
    expect(screen.queryByTestId('agent-channel-chip')).toBeNull();
  });
});
