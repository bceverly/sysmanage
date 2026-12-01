// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// An update waiting on its host says what it waits behind (t14, 2026-11-30).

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

import UpdateWaitingPill from '../../Components/UpdateWaitingPill';

const hover = async () => {
  fireEvent.mouseOver(screen.getByTestId('update-waiting-pill'));
  return (await screen.findByRole('tooltip')).textContent;
};

describe('UpdateWaitingPill', () => {
  it('names the scan it waits behind and when it started', async () => {
    render(<UpdateWaitingPill waiting={{ reported: true, running: {
      command_type: 'run_malware_scan', command_id: 'c1', started_at: '2026-11-30T22:15:39Z',
    } }} />);
    expect(screen.getByText('Waiting')).toBeInTheDocument();
    const hint = await hover();
    expect(hint).toContain('a malware scan');
    expect(hint).toContain('running since');
  });

  it('says Installing when the updates are being installed', () => {
    render(<UpdateWaitingPill waiting={{ reported: true, running: {
      command_type: 'apply_updates', command_id: null, started_at: null,
    } }} />);
    expect(screen.getByText('Installing')).toBeInTheDocument();
  });

  it('an idle agent means it is queued; no report means unknown', async () => {
    const { unmount } = render(<UpdateWaitingPill waiting={{ reported: true, running: null }} />);
    expect(await hover()).toContain('will start it next');
    unmount();
    render(<UpdateWaitingPill waiting={{ reported: false, running: null }} />);
    expect(await hover()).toContain('has not said');
  });

  it('an unfamiliar task still reads', async () => {
    render(<UpdateWaitingPill waiting={{ reported: true, running: {
      command_type: 'something_new', command_id: null, started_at: null,
    } }} />);
    expect(await hover()).toContain('Waiting for another task to finish');
  });
});
