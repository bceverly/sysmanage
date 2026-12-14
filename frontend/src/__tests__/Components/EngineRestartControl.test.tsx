// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * "Restart SysManage now" on the engine-update banner.  The server only
 * writes a request; a root-side watcher restarts it.  The page waits for the
 * server to come back without engines left to load, then reloads.
 */

import React from 'react';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import EngineRestartControl, {
  RESTART_POLL_MS,
  RESTART_TIMEOUT_MS,
} from '../../Components/EngineRestartControl';
import api from '../../Services/api';

vi.mock('react-i18next', () => {
  const t = (key: string, opts?: unknown) => (typeof opts === 'string' ? opts : key);
  return { useTranslation: () => ({ t }) };
});

vi.mock('../../Services/api', () => ({ default: { get: vi.fn(), post: vi.fn() } }));

const get = api.get as unknown as ReturnType<typeof vi.fn>;
const post = api.post as unknown as ReturnType<typeof vi.fn>;
const COMMAND = 'sudo systemctl restart sysmanage';

function renderControl(props: Partial<React.ComponentProps<typeof EngineRestartControl>> = {}) {
  return render(
    <EngineRestartControl
      helperAvailable
      requested={false}
      restartCommand={COMMAND}
      {...props}
    />,
  );
}

async function confirmRestart() {
  fireEvent.click(screen.getByText('Restart SysManage now'));
  expect(screen.getByText('Restart SysManage?')).toBeInTheDocument();
  await act(async () => {
    fireEvent.click(screen.getByText('Restart now'));
  });
}

describe('EngineRestartControl', () => {
  const reload = vi.fn();

  beforeEach(() => {
    get.mockReset();
    post.mockReset();
    reload.mockReset();
    vi.stubGlobal('location', { ...globalThis.location, reload });
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it('shows the command instead of a button when no helper is installed', () => {
    renderControl({ helperAvailable: false });
    expect(screen.queryByText('Restart SysManage now')).toBeNull();
    expect(screen.getByTestId('engine-restart-manual')).toHaveTextContent(COMMAND);
  });

  it('asks for confirmation, and canceling sends nothing', () => {
    renderControl();
    fireEvent.click(screen.getByText('Restart SysManage now'));
    expect(screen.getByText(/Agents reconnect automatically/)).toBeInTheDocument();
    fireEvent.click(screen.getByText('Cancel'));
    expect(post).not.toHaveBeenCalled();
  });

  it('requests the restart, waits for the server, then reloads', async () => {
    vi.useFakeTimers();
    post.mockResolvedValue({ data: { request_id: 'r1', message: 'ok' } });
    // First poll: still running the old engines.  Second: back and current.
    get
      .mockResolvedValueOnce({ data: { status: 'ok' } })
      .mockResolvedValueOnce({ data: { restart_pending: [{ code: 'vuln_engine' }] } })
      .mockResolvedValueOnce({ data: { status: 'ok' } })
      .mockResolvedValueOnce({ data: { restart_pending: [] } });
    renderControl();
    await confirmRestart();
    expect(post).toHaveBeenCalledWith('/api/v1/license/restart-server');
    expect(screen.getByRole('status')).toHaveTextContent('Restarting...');

    await act(async () => {
      await vi.advanceTimersByTimeAsync(RESTART_POLL_MS);
    });
    expect(reload).not.toHaveBeenCalled();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(RESTART_POLL_MS);
    });
    expect(get).toHaveBeenCalledWith('/api/health');
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it('keeps waiting while the server is down', async () => {
    vi.useFakeTimers();
    post.mockResolvedValue({ data: {} });
    get.mockRejectedValue(new Error('502'));
    renderControl();
    await confirmRestart();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(RESTART_POLL_MS * 3);
    });
    expect(reload).not.toHaveBeenCalled();
    expect(screen.getByRole('status')).toBeInTheDocument();
  });

  it('gives up with the restart command after the timeout', async () => {
    vi.useFakeTimers();
    post.mockResolvedValue({ data: {} });
    get.mockRejectedValue(new Error('down'));
    renderControl();
    await confirmRestart();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(RESTART_TIMEOUT_MS + RESTART_POLL_MS * 2);
    });
    expect(reload).not.toHaveBeenCalled();
    expect(screen.getByRole('alert')).toHaveTextContent(COMMAND);
    expect(screen.getByText('Restart SysManage now')).toBeInTheDocument();
  });

  it('shows the server refusal (for example a request already pending)', async () => {
    post.mockRejectedValue({
      response: { data: { detail: 'A restart of SysManage has already been requested.' } },
    });
    renderControl();
    await confirmRestart();
    expect(
      await screen.findByText('A restart of SysManage has already been requested.'),
    ).toBeInTheDocument();
  });

  it('shows the restarting state when a request is already waiting', () => {
    renderControl({ requested: true });
    expect(screen.getByRole('status')).toHaveTextContent('Restarting...');
    expect(screen.queryByText('Restart SysManage now')).toBeNull();
  });
});
