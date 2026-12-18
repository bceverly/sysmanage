// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import { render, screen, act, waitFor } from '@testing-library/react';
import { BrowserRouter } from 'react-router';
import { vi } from 'vitest';
import ApiKeys from '../../Pages/ApiKeys';

// Mock the apiKeys service so the page can render without a backend.
vi.mock('../../Services/apiKeys', () => ({
  listApiKeys: vi.fn(() =>
    Promise.resolve([
      {
        id: 'k1',
        user_id: 'u1',
        name: 'ci-pipeline',
        key_prefix: 'smk_abcd1234',
        is_active: true,
        created_at: '2026-06-28T00:00:00Z',
      },
      {
        id: 'k2',
        user_id: 'u1',
        name: 'old-dashboard',
        key_prefix: 'smk_efgh5678',
        is_active: true,
        created_at: '2025-01-01T00:00:00Z',
        expires_at: '2027-12-18T00:00:00Z',
        expiry_backfilled: true,
      },
    ]),
  ),
  createApiKey: vi.fn(),
  getApiKey: vi.fn(),
  revokeApiKey: vi.fn(),
}));

const ApiKeysWithRouter = () => (
  <BrowserRouter>
    <ApiKeys />
  </BrowserRouter>
);

describe('ApiKeys Page', () => {
  test('renders the heading and loads keys', async () => {
    await act(async () => {
      render(<ApiKeysWithRouter />);
    });
    // The i18n fallback text is used in tests (no i18n provider configured).
    await waitFor(() => {
      expect(screen.getAllByText('API Keys').length).toBeGreaterThan(0);
    });
  });

  test('marks an expiry the upgrade gave, and only that one', async () => {
    await act(async () => {
      render(<ApiKeysWithRouter />);
    });
    await waitFor(() => {
      expect(screen.getAllByText('Set by upgrade')).toHaveLength(1);
    });
  });

  test('refuses an expiry more than a year away before asking the server', async () => {
    const { createApiKey } = await import('../../Services/apiKeys');
    await act(async () => {
      render(<ApiKeysWithRouter />);
    });
    await act(async () => {
      screen.getByText('Create API Key').click();
    });
    const name = (await screen.findAllByRole('textbox'))[0] as HTMLInputElement;
    const { fireEvent } = await import('@testing-library/react');
    fireEvent.change(name, { target: { value: 'too-long' } });
    const expiry = document.querySelector(
      'input[type="datetime-local"]',
    ) as HTMLInputElement;
    expect(expiry.max).not.toBe('');
    fireEvent.change(expiry, { target: { value: '2099-01-01T00:00' } });
    await act(async () => {
      screen.getByText('Create').click();
    });
    expect(
      await screen.findByText(
        'An API key can live at most one year. Choose an earlier expiry.',
      ),
    ).toBeTruthy();
    expect(createApiKey).not.toHaveBeenCalled();
  });
});
