// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// The hosts grid's bulk reboot, shutdown, agent update and OpenTelemetry
// deployment send ONE request for all the checked hosts (ROADMAP 28.5), so
// four-eyes can hold it; a held answer says it waits for a second approver.

import { render, screen, fireEvent, act } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { vi, beforeEach, afterEach, describe, it, expect } from 'vitest';

vi.mock('react-i18next', () => {
  const t = (key: string, fallback?: unknown, values?: Record<string, unknown>) => {
    const text = typeof fallback === 'string' ? fallback : key;
    return text.replace(/\{\{(\w+)\}\}/g, (_m, name: string) => String(values?.[name] ?? ''));
  };
  const value = { t, i18n: { language: 'en' } };
  return { useTranslation: () => value };
});

const h = vi.hoisted(() => ({
  hosts: [] as Array<Record<string, unknown>>,
  bulk: vi.fn(),
  perHost: vi.fn(),
}));

vi.mock('../../Services/hosts', () => ({
  doGetHosts: vi.fn(() => Promise.resolve(h.hosts)),
  doDeleteHost: h.perHost,
  doApproveHost: h.perHost,
  doRefreshAllHostData: h.perHost,
  doRebootHost: h.perHost,
  doShutdownHost: h.perHost,
  doUpdateAgent: h.perHost,
  doRepairPackageManagers: vi.fn(),
  doRequestHostDiagnostics: vi.fn(),
}));
vi.mock('../../Services/hostsBulk', () => ({ doBulkHostAction: h.bulk }));
vi.mock('../../Services/opentelemetry', () => ({ doDeployOpenTelemetry: h.perHost }));
vi.mock('../../Services/license', () => ({
  getLicenseInfo: vi.fn(() => Promise.resolve({ modules: [] })),
}));
vi.mock('../../Services/permissions', () => ({
  hasPermission: vi.fn(() => Promise.resolve(true)),
  SecurityRoles: {},
}));
vi.mock('../../Services/broadcast', () => ({ broadcastService: { send: vi.fn() } }));
vi.mock('../../Services/api', () => ({
  default: { get: vi.fn(() => Promise.resolve({ data: [] })), post: vi.fn() },
}));
vi.mock('../../Services/columnPreferencesService', () => ({
  getColumnPreferences: vi.fn(() => Promise.resolve(null)),
  updateColumnPreferences: vi.fn(),
  deleteColumnPreferences: vi.fn(),
}));
vi.mock('../../hooks/useVisiblePolling', () => ({ useVisiblePolling: () => {} }));
vi.mock('../../Components/ColumnVisibilityButton', () => ({ default: () => null }));
vi.mock('../../Components/FirstBootSnippetsButton', () => ({ default: () => null }));
vi.mock('../../Components/BulkRebootDialog', () => ({
  default: ({ open, onConfirm }: { open: boolean; onConfirm: () => void }) =>
    open ? <button onClick={onConfirm}>confirm reboot</button> : null,
}));
vi.mock('../../Components/HostsActionBar', () => ({
  default: (p: Record<string, () => void>) => (
    <div>
      <button onClick={p.onRebootSelected}>reboot</button>
      <button onClick={p.onShutdownSelected}>shutdown</button>
      <button onClick={p.onUpdateAgentSelected}>update agent</button>
      <button onClick={p.onDeployOpenTelemetry}>otel</button>
      <button onClick={p.onApprove}>approve</button>
      <button onClick={p.onDelete}>delete</button>
      <button onClick={p.onRefreshData}>refresh</button>
    </div>
  ),
}));
vi.mock('@mui/x-data-grid', () => ({
  DataGrid: ({ rows, onRowSelectionModelChange }: {
    rows: Array<{ id: string }>;
    onRowSelectionModelChange: (_model: { type: 'include'; ids: Set<unknown> }) => void;
  }) => (
    <button onClick={() => onRowSelectionModelChange({ type: 'include', ids: new Set(rows.map(r => r.id)) })}>select all</button>
  ),
}));

import Hosts from '../../Pages/Hosts';

const host = (id: string, extra: Record<string, unknown> = {}) => ({
  id, fqdn: `${id}.example.com`, active: true, is_agent_privileged: true, tags: [], ...extra,
});

const renderAndSelectAll = async () => {
  await act(async () => {
    render(<MemoryRouter><Hosts /></MemoryRouter>);
  });
  fireEvent.click(screen.getByText('select all'));
};

const click = async (name: string) => {
  await act(async () => { fireEvent.click(screen.getByText(name)); });
};

describe('Hosts bulk actions', () => {
  let alertSpy: ReturnType<typeof vi.spyOn>;

  beforeEach(() => {
    localStorage.setItem('bearer_token', 'tok');
    h.bulk.mockReset();
    h.perHost.mockReset();
    h.hosts = [
      host('h1'),
      host('h2'),
      host('h3', { active: false }),
      host('h4', { reboot_unsafe: true }),
    ];
    alertSpy = vi.spyOn(globalThis, 'alert').mockImplementation(() => {});
  });

  afterEach(() => {
    alertSpy.mockRestore();
  });

  it('sends one shutdown request for the active privileged hosts', async () => {
    h.bulk.mockResolvedValue({ requested: 3, sent: 3, skipped: [] });
    await renderAndSelectAll();
    await click('shutdown');
    expect(h.bulk).toHaveBeenCalledTimes(1);
    expect(h.bulk).toHaveBeenCalledWith('shutdown', ['h1', 'h2', 'h4']);
    expect(h.perHost).not.toHaveBeenCalled();
    expect(alertSpy).not.toHaveBeenCalled();
  });

  it('leaves a host not safe to reboot out of the reboot request', async () => {
    h.bulk.mockResolvedValue({ requested: 2, sent: 2, skipped: [] });
    await renderAndSelectAll();
    await click('reboot');
    await click('confirm reboot');
    expect(h.bulk).toHaveBeenCalledWith('reboot', ['h1', 'h2']);
  });

  it('says a held request waits for a second approver', async () => {
    h.bulk.mockResolvedValue({
      status: 'awaiting_approval', request_id: 'r1', kind: 'agent_update', hosts: 3,
    });
    await renderAndSelectAll();
    await click('update agent');
    expect(h.bulk).toHaveBeenCalledWith('update-agent', ['h1', 'h2', 'h4']);
    expect(alertSpy).toHaveBeenCalledWith(expect.stringContaining('second person'));
  });

  it('names each host the server did not send to, with its reason', async () => {
    h.bulk.mockResolvedValue({
      requested: 4, sent: 3,
      skipped: [{ host_id: 'h3', fqdn: 'h3.example.com', reason: 'Host not found or not active' }],
    });
    await renderAndSelectAll();
    await click('otel');
    expect(h.bulk).toHaveBeenCalledWith('deploy-opentelemetry', ['h1', 'h2', 'h3', 'h4']);
    expect(alertSpy).toHaveBeenCalledTimes(1);
    expect(alertSpy.mock.calls[0][0]).toContain('h3.example.com: Host not found or not active');
  });

  it('shows the server refusal when the request fails', async () => {
    h.bulk.mockRejectedValue({ response: { data: { detail: 'Permission denied: SHUTDOWN_HOST role required' } } });
    await renderAndSelectAll();
    await click('shutdown');
    expect(alertSpy).toHaveBeenCalledWith(expect.stringContaining('SHUTDOWN_HOST'));
  });

  // 2026-12-18: approve, delete and refresh are one request each too.
  it('approves the checked pending hosts in one request', async () => {
    h.hosts = [host('h1', { approval_status: 'pending' }), host('h2'), host('h3', { approval_status: 'pending' })];
    h.bulk.mockResolvedValue({ requested: 2, sent: 2, skipped: [] });
    await renderAndSelectAll();
    await click('approve');
    expect(h.bulk).toHaveBeenCalledTimes(1);
    expect(h.bulk).toHaveBeenCalledWith('approve', ['h1', 'h3']);
    expect(h.perHost).not.toHaveBeenCalled();
  });

  it('deletes the checked hosts in one request, and says when it is held', async () => {
    h.bulk.mockResolvedValue({
      status: 'awaiting_approval', request_id: 'r2', kind: 'host_delete', hosts: 4,
    });
    await renderAndSelectAll();
    await click('delete');
    expect(h.bulk).toHaveBeenCalledWith('delete', ['h1', 'h2', 'h3', 'h4']);
    expect(h.perHost).not.toHaveBeenCalled();
    expect(alertSpy).toHaveBeenCalledWith(expect.stringContaining('second person'));
  });

  it('asks the checked hosts to refresh in one request', async () => {
    h.bulk.mockResolvedValue({ requested: 4, sent: 4, skipped: [] });
    await renderAndSelectAll();
    await click('refresh');
    expect(h.bulk).toHaveBeenCalledWith('refresh', ['h1', 'h2', 'h3', 'h4']);
    expect(h.perHost).not.toHaveBeenCalled();
  });
});
