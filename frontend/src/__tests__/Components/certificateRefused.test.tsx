// Copyright (c) 2024-2027 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// A host refused for its client certificate says why, in the hosts grid and
// on the host page, instead of a bare "down" (nextcloud, 2026-12-27).

import { render, screen } from '@testing-library/react';
import { describe, it, expect, vi } from 'vitest';
import type { TFunction } from 'i18next';
import type { GridRenderCellParams } from '@mui/x-data-grid';

vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (_k: string, fallback?: string | object, options?: Record<string, unknown>) => {
    const text = typeof fallback === 'string' ? fallback : _k;
    return options?.time ? text.replace('{{time}}', String(options.time)) : text;
  } }),
}));

import { buildHostColumns } from '../../Components/hostsColumns';
import CertificateRefusedAlert, { certificateRefusalMessage } from '../../Components/HostDetail/CertificateRefusedAlert';
import type { SysManageHost } from '../../Services/hosts';

const t = ((key: string, fallback?: string | object) =>
  (typeof fallback === 'string' ? fallback : key)) as unknown as TFunction;

const statusCell = (row: Partial<SysManageHost>) => {
  const columns = buildHostColumns({
    t, navigate: vi.fn(), canViewHostDetails: true, tableData: [], hasHealthData: false,
  } as unknown as Parameters<typeof buildHostColumns>[0]);
  const status = columns.find(c => c.field === 'status')!;
  return render(<>{status.renderCell?.({ row, value: row.status } as unknown as GridRenderCellParams)}</>);
};

const HOUR_AGO = new Date(Date.now() - 3600_000).toISOString();

const refusedHost = (reason: string | null) => ({
  id: '1', fqdn: 'nextcloud.lab', status: 'down', last_access: HOUR_AGO,
  certificate_refused_reason: reason,
  certificate_refused_at: reason ? '2026-12-27T09:30:00+00:00' : null,
}) as unknown as SysManageHost;

describe('Certificate refusal: messages', () => {
  it('has a distinct message for every reason the server records', () => {
    const reasons = ['wrong_host', 'untrusted', 'revoked', 'expired', 'required'];
    const messages = reasons.map(r => certificateRefusalMessage(t, r));
    messages.forEach(m => expect(m).toMatch(/^Connections refused: /));
    expect(new Set(messages).size).toBe(reasons.length);
  });

  it('tells how to recover from a certificate issued to another host', () => {
    const message = certificateRefusalMessage(t, 'wrong_host') ?? '';
    expect(message).toContain('issued to another host');
    expect(message).toContain('3.16.1.52');
    expect(message).toContain('/etc/sysmanage-agent');
  });

  it('says nothing for no reason or an unknown one', () => {
    expect(certificateRefusalMessage(t, null)).toBeNull();
    expect(certificateRefusalMessage(t, undefined)).toBeNull();
    expect(certificateRefusalMessage(t, 'something_else')).toBeNull();
  });
});

describe('Certificate refusal: hosts grid', () => {
  it('shows Connections refused instead of a bare Down', () => {
    statusCell(refusedHost('wrong_host'));
    expect(screen.getByTestId('certificate-refused-chip')).toHaveTextContent('Connections refused');
    expect(screen.queryByText('Down')).toBeNull();
  });

  it('shows the plain status when the host is not refused', () => {
    statusCell(refusedHost(null));
    expect(screen.queryByTestId('certificate-refused-chip')).toBeNull();
  });
});

describe('Certificate refusal: host page', () => {
  it('explains the refusal in a red notice', () => {
    render(<CertificateRefusedAlert host={refusedHost('wrong_host')} />);
    const notice = screen.getByTestId('certificate-refused');
    expect(notice).toHaveTextContent('Connections refused');
    expect(notice).toHaveTextContent('issued to another host');
    expect(notice).toHaveTextContent('clears at the next accepted connection');
    expect(notice.className).toMatch(/Error/);
  });

  it('is absent when the host is not refused', () => {
    render(<CertificateRefusedAlert host={refusedHost(null)} />);
    expect(screen.queryByTestId('certificate-refused')).toBeNull();
  });

  it('is absent with no host', () => {
    render(<CertificateRefusedAlert host={null} />);
    expect(screen.queryByTestId('certificate-refused')).toBeNull();
  });
});
