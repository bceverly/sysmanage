// Copyright (c) 2024-2027 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// OpenBAO, the secret store, needs attention (ROADMAP 28.5, 2026-12-21):
// every page says so to users who can manage OpenBAO, with what cannot be
// used until it is back; nobody else polls; it clears on recovery, cannot be
// dismissed, and polls once a minute (backing off on errors).

import { act, fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';

vi.mock('react-i18next', () => {
  const t = (_key: string, fallback: string, opts?: Record<string, unknown>) =>
    Object.entries(opts ?? {}).reduce(
      (text, [name, value]) => text.split(`{{${name}}}`).join(String(value)),
      fallback,
    );
  return { useTranslation: () => ({ t, i18n: { language: 'en' } }) };
});
vi.mock('../../Services/openBAOService', () => ({
  openBAOService: { getHealth: vi.fn() },
}));
vi.mock('../../Services/permissions', () => ({
  hasPermission: vi.fn(),
  SecurityRoles: { START_VAULT: 'Start Vault', STOP_VAULT: 'Stop Vault' },
}));

import { openBAOService } from '../../Services/openBAOService';
import { hasPermission } from '../../Services/permissions';
import OpenBAOBanner, {
  backoff,
  MAX_BACKOFF_MS,
  POLL_MS,
} from '../../Components/OpenBAOBanner';

const getHealth = vi.mocked(openBAOService.getHealth);
const permitted = vi.mocked(hasPermission);

const AFFECTED = ['stored_secrets', 'automation_secrets', 'volume_owner_passwords'];

const page = () =>
  render(
    <MemoryRouter initialEntries={['/hosts']}>
      <OpenBAOBanner />
      <Routes>
        <Route path="/hosts" element={<div>hosts page</div>} />
        <Route path="/settings" element={<div>settings page</div>} />
      </Routes>
    </MemoryRouter>,
  );

const flush = async () => {
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
  });
};

describe('OpenBAOBanner', () => {
  beforeEach(() => {
    localStorage.setItem('bearer_token', 't');
    getHealth.mockReset();
    permitted.mockReset();
    permitted.mockResolvedValue(true);
  });
  afterEach(() => {
    localStorage.removeItem('bearer_token');
    vi.useRealTimers();
  });

  test('unreachable: an error naming what cannot be used, linked to the card', async () => {
    getHealth.mockResolvedValue({
      configured: true, problem: 'unreachable', reachable: false,
      pending_secret_deletes: 0, affected: AFFECTED,
    });
    page();
    expect(await screen.findByText('OpenBAO, the secret store, cannot be reached')).toBeInTheDocument();
    expect(screen.getByText(
      'Until it is back, SysManage cannot read or store stored SSH keys and certificates, automation script secrets, and Mac volume owner passwords for macOS updates.',
    )).toBeInTheDocument();
    expect(screen.getByTestId('openbao-banner').querySelector('.MuiAlert-filled.MuiAlert-colorError')).not.toBeNull();
    // A safety warning: no close button.
    expect(screen.queryByRole('button', { name: /close/i })).toBeNull();
    fireEvent.click(screen.getByText('OpenBAO settings'));
    expect(await screen.findByText('settings page')).toBeInTheDocument();
  });

  test('sealed: an error, and pending deletes are mentioned too', async () => {
    getHealth.mockResolvedValue({
      configured: true, problem: 'sealed', reachable: true, sealed: true,
      pending_secret_deletes: 2, affected: ['backup_keys'],
    });
    page();
    expect(await screen.findByText('OpenBAO, the secret store, is sealed')).toBeInTheDocument();
    expect(screen.getByText(/backup encryption keys and off-site copy credentials/)).toBeInTheDocument();
    expect(screen.getByText(/2 secrets are waiting to be deleted from OpenBAO/)).toBeInTheDocument();
  });

  test('pending deletes alone: a warning', async () => {
    getHealth.mockResolvedValue({
      configured: true, problem: 'pending_deletes', reachable: true, sealed: false,
      pending_secret_deletes: 3, affected: AFFECTED,
    });
    page();
    expect(await screen.findByText(
      '3 secrets are waiting to be deleted from OpenBAO; they will be removed automatically when it accepts.',
    )).toBeInTheDocument();
    const banner = screen.getByTestId('openbao-banner');
    expect(banner.querySelector('.MuiAlert-filled.MuiAlert-colorWarning')).not.toBeNull();
    expect(screen.queryByText(/cannot read or store/)).toBeNull();
  });

  test('nothing for a user who cannot manage OpenBAO, and no polling', async () => {
    permitted.mockResolvedValue(false);
    getHealth.mockResolvedValue({ configured: true, problem: 'sealed', affected: [] });
    page();
    await flush();
    expect(screen.queryByTestId('openbao-banner')).toBeNull();
    expect(getHealth).not.toHaveBeenCalled();
  });

  test('either vault role is enough', async () => {
    permitted.mockImplementation(async (role: string) => role === 'Stop Vault');
    getHealth.mockResolvedValue({ configured: true, problem: 'sealed', affected: [] });
    page();
    expect(await screen.findByText('OpenBAO, the secret store, is sealed')).toBeInTheDocument();
  });

  test('nothing when signed out', async () => {
    localStorage.removeItem('bearer_token');
    page();
    await flush();
    expect(getHealth).not.toHaveBeenCalled();
    expect(screen.queryByTestId('openbao-banner')).toBeNull();
  });

  test('nothing without OpenBAO configured', async () => {
    getHealth.mockResolvedValue({ configured: false, problem: null });
    page();
    await flush();
    expect(getHealth).toHaveBeenCalled();
    expect(screen.queryByTestId('openbao-banner')).toBeNull();
  });

  test('nothing when the server does not answer', async () => {
    getHealth.mockRejectedValue(new Error('404'));
    page();
    await flush();
    expect(screen.queryByTestId('openbao-banner')).toBeNull();
  });

  test('polls once a minute and clears itself on recovery', async () => {
    vi.useFakeTimers();
    getHealth.mockResolvedValue({ configured: true, problem: 'sealed', affected: [] });
    page();
    await flush();
    expect(screen.getByText('OpenBAO, the secret store, is sealed')).toBeInTheDocument();
    expect(getHealth).toHaveBeenCalledTimes(1);

    getHealth.mockResolvedValue({ configured: true, problem: null, affected: [] });
    await act(async () => {
      vi.advanceTimersByTime(POLL_MS - 1000);
    });
    expect(getHealth).toHaveBeenCalledTimes(1);
    await act(async () => {
      vi.advanceTimersByTime(1000);
    });
    await flush();
    expect(getHealth).toHaveBeenCalledTimes(2);
    expect(screen.queryByTestId('openbao-banner')).toBeNull();
  });

  test('backs off while the server does not answer', async () => {
    vi.useFakeTimers();
    getHealth.mockRejectedValue(new Error('down'));
    page();
    await flush();
    expect(getHealth).toHaveBeenCalledTimes(1);
    // After an error the next poll waits two minutes, not one.
    await act(async () => {
      vi.advanceTimersByTime(POLL_MS);
    });
    await flush();
    expect(getHealth).toHaveBeenCalledTimes(1);
    await act(async () => {
      vi.advanceTimersByTime(POLL_MS);
    });
    await flush();
    expect(getHealth).toHaveBeenCalledTimes(2);
  });
});

describe('backoff', () => {
  test('doubles up to the cap', () => {
    expect(backoff(POLL_MS)).toBe(2 * POLL_MS);
    expect(backoff(4 * POLL_MS)).toBe(8 * POLL_MS);
    expect(backoff(MAX_BACKOFF_MS)).toBe(MAX_BACKOFF_MS);
    expect(backoff(0)).toBe(2 * POLL_MS);
  });
});
