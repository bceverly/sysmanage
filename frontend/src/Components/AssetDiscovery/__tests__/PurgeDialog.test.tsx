// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Purge old devices / sweeps (2026-12-13): days from the retention window
// down to 0, which purges them all.

import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, test, vi } from 'vitest';

vi.mock('react-i18next', () => {
    const t = (key: string, fallback?: string, opts?: Record<string, unknown>) => {
        let s = typeof fallback === 'string' ? fallback : key;
        for (const [k, v] of Object.entries(opts ?? {})) {
            s = s.replace(new RegExp(`{{${k}}}`, 'g'), String(v));
        }
        return s;
    };
    return { useTranslation: () => ({ t, i18n: { language: 'en' } }) };
});

import PurgeDialog, { purgeChoices } from '../PurgeDialog';

describe('PurgeDialog', () => {
    test('offers the retention window down to 0', () => {
        expect(purgeChoices(30)).toEqual([30, 14, 7, 3, 1, 0]);
        expect(purgeChoices(7)).toEqual([7, 3, 1, 0]);
        expect(purgeChoices(365)[0]).toBe(365);
    });

    test('purges with the days chosen, 0 being all of them', async () => {
        const onPurge = vi.fn().mockResolvedValue(4);
        const onClose = vi.fn();
        render(<PurgeDialog open kind="devices" limit={30} onClose={onClose} onPurge={onPurge} />);
        expect(screen.getByText('Purge old devices')).toBeInTheDocument();
        fireEvent.mouseDown(screen.getByRole('combobox'));
        const options = within(screen.getByRole('listbox')).getAllByRole('option').map(o => o.textContent);
        expect(options).toEqual(['30 days', '14 days', '7 days', '3 days', '1 days', 'Any age (purge them all)']);
        fireEvent.click(screen.getByText('Any age (purge them all)'));
        fireEvent.click(screen.getByRole('button', { name: 'Purge' }));
        await waitFor(() => expect(onPurge).toHaveBeenCalledWith(0));
        expect(onClose).toHaveBeenCalled();
    });

    test('a failed purge says nothing was deleted and stays open', async () => {
        const onClose = vi.fn();
        render(<PurgeDialog open kind="sweeps" limit={7} onClose={onClose}
            onPurge={vi.fn().mockRejectedValue(new Error('x'))} />);
        fireEvent.click(screen.getByRole('button', { name: 'Purge' }));
        expect(await screen.findByText('The purge failed. Nothing was deleted.')).toBeInTheDocument();
        expect(onClose).not.toHaveBeenCalled();
    });
});
