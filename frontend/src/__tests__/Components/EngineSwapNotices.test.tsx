// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * Pro+ engines are swapped in while the server runs (2026-12-19).  Where the
 * "restart pending" notice used to stand, an administrator now sees what was
 * swapped, and why an update was not applied when a swap was refused.
 */

import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import EngineSwapNotices, { EngineSwapEntry } from '../../Components/EngineSwapNotices';

vi.mock('react-i18next', () => {
  const t = (key: string, opts?: unknown) => (typeof opts === 'string' ? opts : key);
  return { useTranslation: () => ({ t }) };
});

const now = new Date().toISOString();

const swapped: EngineSwapEntry = {
  code: 'vuln_engine',
  from_version: '2.0.63',
  to_version: '2.0.64',
  state: 'swapped',
  at: now,
};

const refused: EngineSwapEntry = {
  code: 'backup_engine',
  from_version: '1.0.1',
  to_version: '1.0.2',
  state: 'refused',
  reason: 'migration_pending',
  at: now,
};

describe('EngineSwapNotices', () => {
  beforeEach(() => localStorage.clear());

  it('shows nothing without swaps', () => {
    const { container } = render(<EngineSwapNotices swaps={[]} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('announces a swapped engine with both versions', () => {
    render(<EngineSwapNotices swaps={[swapped]} />);
    expect(screen.getByText('Pro+ engines updated without a restart')).toBeInTheDocument();
    expect(screen.getByText('vuln_engine')).toBeInTheDocument();
    expect(screen.getByText(/2\.0\.63 -> 2\.0\.64/)).toBeInTheDocument();
  });

  it('explains a refused update with its translated reason', () => {
    render(<EngineSwapNotices swaps={[refused]} />);
    expect(screen.getByTestId('engine-refused-banner')).toBeInTheDocument();
    expect(screen.getByText(/waits for the database migrations/)).toBeInTheDocument();
    expect(screen.queryByTestId('engine-swapped-banner')).toBeNull();
  });

  it('says a refused downgrade is a downgrade (engine_floor)', () => {
    render(<EngineSwapNotices swaps={[{ ...refused, to_version: '0.9.0', reason: 'downgrade' }]} />);
    expect(screen.getByText(/older than one this server already ran/)).toBeInTheDocument();
  });

  it('stops announcing a swap once dismissed, and remembers it', () => {
    const onDismiss = vi.fn();
    const { unmount } = render(<EngineSwapNotices swaps={[swapped]} onDismiss={onDismiss} />);
    fireEvent.click(screen.getByTitle('Close'));
    expect(screen.queryByTestId('engine-swapped-banner')).toBeNull();
    expect(onDismiss).toHaveBeenCalled();
    unmount();
    render(<EngineSwapNotices swaps={[swapped]} />);
    expect(screen.queryByTestId('engine-swapped-banner')).toBeNull();
  });

  it('a later build is announced again after a dismissal', () => {
    localStorage.setItem('engineSwapNoticesDismissed', JSON.stringify(['vuln_engine@2.0.64@swapped']));
    render(<EngineSwapNotices swaps={[{ ...swapped, from_version: '2.0.64', to_version: '2.0.65' }]} />);
    expect(screen.getByTestId('engine-swapped-banner')).toBeInTheDocument();
  });

  it('does not announce a swap older than a day', () => {
    const old = new Date(Date.now() - 2 * 24 * 60 * 60 * 1000).toISOString();
    render(<EngineSwapNotices swaps={[{ ...swapped, at: old }]} />);
    expect(screen.queryByTestId('engine-swapped-banner')).toBeNull();
  });

  it('survives a corrupt dismissal record', () => {
    localStorage.setItem('engineSwapNoticesDismissed', '{not json');
    render(<EngineSwapNotices swaps={[swapped]} />);
    expect(screen.getByTestId('engine-swapped-banner')).toBeInTheDocument();
  });
});
