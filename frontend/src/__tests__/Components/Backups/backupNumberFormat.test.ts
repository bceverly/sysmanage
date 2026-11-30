// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Backup sizes and counts follow the user's chosen language: a running
// backup showed "2032692 paths, 276.28 GB read" (Bryan, 2026-11-30).

import { afterEach, describe, expect, it, vi } from 'vitest';
import * as locale from '../../../utils/locale';
import { formatBytes, formatCount } from '../../../Components/Backups/backupLabels';

afterEach(() => vi.restoreAllMocks());

describe('backup number formatting', () => {
    it('groups counts in English', () => {
        vi.spyOn(locale, 'appLocale').mockReturnValue('en');
        expect(formatCount(2032692)).toBe('2,032,692');
        expect(formatBytes(276.28 * 1024 ** 3)).toBe('276.28 GB');
    });

    it('uses German separators', () => {
        vi.spyOn(locale, 'appLocale').mockReturnValue('de');
        expect(formatCount(2032692)).toBe('2.032.692');
        expect(formatBytes(276.28 * 1024 ** 3)).toBe('276,28 GB');
    });

    it('treats a missing count as zero', () => {
        expect(formatCount(undefined)).toBe('0');
    });
});
