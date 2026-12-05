// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// The dashboard's first load: one spinner for the whole card area until every
// card's data (the license-dependent automatic-update cards too) is in, then
// the whole grid at once.  Failures and a slow fetch never hold the page, and
// a later refresh never brings the spinner back.

import { render, screen, act } from '@testing-library/react';
import { BrowserRouter } from 'react-router';
import { vi, beforeEach, afterEach } from 'vitest';
import { http, HttpResponse } from 'msw';
import Home, { FIRST_LOAD_TIMEOUT_MS } from '../../Pages/Home';
import { doGetHostsSummary } from '../../Services/hosts';
import { server } from '../../mocks/node';

Object.defineProperty(window, 'localStorage', {
  value: {
    getItem: vi.fn(() => 'mock-token'),
    setItem: vi.fn(),
    removeItem: vi.fn(),
    clear: vi.fn(),
  },
});

const SUMMARY = {
  total: 7, approved: 6, approved_up: 5, approved_down: 1, reboot_required: 3,
};

vi.mock('../../Services/hosts', () => ({
  doGetHosts: vi.fn(() => Promise.resolve([])),
  doGetHostsSummary: vi.fn(),
}));

vi.mock('../../Services/updates', () => ({
  updatesService: {
    getUpdatesSummary: vi.fn(() => Promise.resolve({
      total_hosts: 2, hosts_with_updates: 1, total_updates: 5,
      security_updates: 2, system_updates: 2, application_updates: 1,
    })),
  },
}));

vi.mock('@mui/x-charts/Gauge', () => ({
  Gauge: vi.fn(() => null),
  gaugeClasses: {},
}));

const renderHome = async () => {
  await act(async () => {
    render(<BrowserRouter><Home /></BrowserRouter>);
  });
};

// The whole-page spinner is the only progressbar with an accessible name.
const pageSpinner = () => screen.queryByRole('progressbar', { name: /loading/i });

const deferred = <T,>() => {
  let resolve!: (_value: T) => void;
  let reject!: (_reason: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
};

describe('Home first load', () => {
  beforeEach(() => {
    vi.mocked(doGetHostsSummary).mockReset();
    vi.mocked(doGetHostsSummary).mockResolvedValue(SUMMARY);
    server.use(
      http.get('/api/v1/user-preferences/dashboard-cards', () =>
        HttpResponse.json({ preferences: [] }),
      ),
      http.get('/api/v1/antivirus-coverage', () =>
        HttpResponse.json({ coverage_percentage: 0 }),
      ),
      http.get('/api/v1/opentelemetry/opentelemetry-coverage', () =>
        HttpResponse.json({ coverage_percentage: 0 }),
      ),
    );
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  test('shows one spinner and no card outlines while loading', async () => {
    const hosts = deferred<typeof SUMMARY>();
    vi.mocked(doGetHostsSummary).mockReturnValue(hosts.promise);
    await renderHome();

    expect(pageSpinner()).toBeInTheDocument();
    expect(screen.getAllByRole('progressbar')).toHaveLength(1);
    expect(screen.queryByText('Hosts')).not.toBeInTheDocument();
    expect(screen.queryByText('Clocks out of bounds')).not.toBeInTheDocument();

    await act(async () => {
      hosts.resolve(SUMMARY);
    });
    expect(await screen.findByText('Hosts')).toBeInTheDocument();
    expect(pageSpinner()).not.toBeInTheDocument();
  });

  test('the Pro+ cards appear together with the open-source ones', async () => {
    const gate = deferred<void>();
    server.use(
      http.get('/api/v1/auto-updates/settings', async () => {
        await gate.promise;
        return HttpResponse.json({
          hold_all: false,
          counts: {
            failed_recent: 0, queued: 0, reboot_not_back: 0, opted_out_hosts: 0,
            reboot_waiting: 4,
          },
        });
      }),
    );
    await renderHome();
    // Give every open-source fetch time to land: the grid must still wait.
    await act(async () => {
      await new Promise((r) => setTimeout(r, 50));
    });
    expect(pageSpinner()).toBeInTheDocument();
    expect(screen.queryByText('Hosts')).not.toBeInTheDocument();

    await act(async () => {
      gate.resolve();
    });
    expect(await screen.findByText('Automatic reboots waiting for a window')).toBeInTheDocument();
    expect(screen.getByText('Hosts')).toBeInTheDocument();
    expect(pageSpinner()).not.toBeInTheDocument();
  });

  test('a failed fetch does not hold the page', async () => {
    const hosts = deferred<typeof SUMMARY>();
    vi.mocked(doGetHostsSummary).mockReturnValue(hosts.promise);
    server.use(
      http.get('/api/v1/auto-updates/settings', () => new HttpResponse(null, { status: 500 })),
    );
    await renderHome();
    expect(pageSpinner()).toBeInTheDocument();

    await act(async () => {
      hosts.reject(new Error('down'));
    });
    expect(await screen.findByText('Hosts')).toBeInTheDocument();
    expect(pageSpinner()).not.toBeInTheDocument();
    // No engine: the automatic-update cards are not shown, as before.
    expect(screen.queryByText('Automatic update problems')).not.toBeInTheDocument();
  });

  test('the timeout draws the grid with the slow cards still loading', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    vi.mocked(doGetHostsSummary).mockReturnValue(new Promise(() => {}));
    await renderHome();
    expect(pageSpinner()).toBeInTheDocument();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(FIRST_LOAD_TIMEOUT_MS);
    });
    expect(pageSpinner()).not.toBeInTheDocument();
    // Each card shows its own spinner (the per-card loading state).
    expect(screen.getAllByRole('progressbar').length).toBeGreaterThan(1);
  });

  test('a refresh never brings the full-page spinner back', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    await renderHome();
    expect(await screen.findByText('Hosts')).toBeInTheDocument();
    expect(pageSpinner()).not.toBeInTheDocument();

    // The next poll hangs: the cards stay drawn, no spinner of any kind.
    vi.mocked(doGetHostsSummary).mockReturnValue(new Promise(() => {}));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30000);
    });
    expect(vi.mocked(doGetHostsSummary).mock.calls.length).toBeGreaterThan(1);
    expect(pageSpinner()).not.toBeInTheDocument();
    expect(screen.queryAllByRole('progressbar')).toHaveLength(0);
    expect(screen.getByText('Hosts')).toBeInTheDocument();
  });
});
