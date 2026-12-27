// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// A failed update shows the agent's reason on the row (netbsd, 2026-12-26:
// restate's upgrade never applied and only the agent's log said why).

import { render, screen, fireEvent } from '@testing-library/react';
import { describe, it, expect, vi } from 'vitest';

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    i18n: { language: 'en' },
    t: (_k: string, fallback?: string | { defaultValue?: string; [k: string]: unknown }) => {
      if (typeof fallback === 'string') return fallback;
      if (fallback && typeof fallback === 'object' && fallback.defaultValue) {
        return fallback.defaultValue.replace(/\{\{(\w+)\}\}/g, (_m, name) => String(fallback[name]));
      }
      return _k;
    },
  }),
}));

import UpdateFailedPill from '../../Components/UpdateFailedPill';

const REASON = 'install_failed: The root helper refused this because its rules file has no "package_installs" section';

describe('UpdateFailedPill', () => {
  it('shows the reason and, on hover, the version and when', async () => {
    render(<UpdateFailedPill failure={{ error: REASON, at: '2026-12-26T10:15:00', to_version: '6.0.0.7' }} />);
    expect(screen.getByText('Last update failed')).toBeInTheDocument();
    expect(screen.getByTestId('update-failed-reason').textContent).toBe(REASON);
    fireEvent.mouseOver(screen.getByTestId('update-failed-pill'));
    const hint = (await screen.findByRole('tooltip')).textContent;
    expect(hint).toContain('6.0.0.7');
    expect(hint).toContain('2026');
  });

  it('says it without a time or a reason when there is none', async () => {
    render(<UpdateFailedPill failure={{ error: '', at: '', to_version: '6.0.0.7' }} />);
    expect(screen.queryByTestId('update-failed-reason')).toBeNull();
    fireEvent.mouseOver(screen.getByTestId('update-failed-pill'));
    const hint = (await screen.findByRole('tooltip')).textContent;
    expect(hint).toBe('The last update to 6.0.0.7 failed. Request it again once the cause is fixed.');
  });

  it('keeps a time that already has a zone', async () => {
    render(<UpdateFailedPill failure={{ error: 'x', at: '2026-12-26T10:15:00+00:00', to_version: '1' }} />);
    fireEvent.mouseOver(screen.getByTestId('update-failed-pill'));
    expect((await screen.findByRole('tooltip')).textContent).not.toContain('Invalid');
  });
});
