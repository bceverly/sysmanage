// Copyright (c) 2024-2027 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * Entitled Pro+ engines the license server has no build of for this server's
 * platform and Python version (2026-12-26): before, an old build from months
 * earlier was served, or the feature was silently missing.
 */

import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import EngineUnavailableNotice, {
  UnavailableEngineEntry,
} from '../../Components/EngineUnavailableNotice';

vi.mock('react-i18next', () => {
  const t = (key: string, opts?: unknown) => (typeof opts === 'string' ? opts : key);
  return { useTranslation: () => ({ t }) };
});

const missing: UnavailableEngineEntry = {
  code: 'vuln_engine',
  message: 'No build of vuln_engine for freebsd/x86_64 on Python 3.13 yet.',
  platform: 'freebsd',
  architecture: 'x86_64',
  python_version: '3.13',
  installed: false,
};

describe('EngineUnavailableNotice', () => {
  beforeEach(() => localStorage.clear());

  it('names the engine, the platform and what it means', () => {
    render(<EngineUnavailableNotice engines={[missing]} />);
    expect(screen.getByTestId('engine-unavailable-banner')).toBeInTheDocument();
    expect(screen.getByText('vuln_engine')).toBeInTheDocument();
    expect(screen.getByText(/freebsd\/x86_64, Python 3\.13/)).toBeInTheDocument();
    expect(screen.getByText(/not installed, so its features/)).toBeInTheDocument();
  });

  it('says an installed version stays in use', () => {
    render(<EngineUnavailableNotice engines={[{ ...missing, installed: true }]} />);
    expect(screen.getByText(/the installed version stays in use/)).toBeInTheDocument();
  });

  it('renders nothing with nothing unavailable', () => {
    const { container } = render(<EngineUnavailableNotice engines={[]} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('stays dismissed for the same engine and platform', () => {
    const onDismiss = vi.fn();
    const { unmount } = render(
      <EngineUnavailableNotice engines={[missing]} onDismiss={onDismiss} />,
    );
    fireEvent.click(screen.getByRole('button', { name: /close/i }));
    expect(onDismiss).toHaveBeenCalled();
    expect(screen.queryByTestId('engine-unavailable-banner')).not.toBeInTheDocument();
    unmount();
    render(<EngineUnavailableNotice engines={[missing]} />);
    expect(screen.queryByTestId('engine-unavailable-banner')).not.toBeInTheDocument();
    render(<EngineUnavailableNotice engines={[{ ...missing, python_version: '3.14' }]} />);
    expect(screen.getByTestId('engine-unavailable-banner')).toBeInTheDocument();
  });
});
