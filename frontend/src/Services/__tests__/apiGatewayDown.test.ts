// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// The server down behind a running nginx shows the "reconnecting" dialog
// (2026-12-12): an upgrade left it stopped, nginx answered 502 to everything,
// and the console only showed "Could not load" on every page.

import { describe, expect, it, vi } from 'vitest';

const failed = vi.fn();
vi.mock('../connectionMonitor', () => ({
    connectionMonitor: { markConnectionFailed: failed, markConnectionRestored: vi.fn() },
}));

import { handleResponseError } from '../api';

const answer = (status: number) => ({
    message: `Request failed with status code ${status}`,
    config: { url: '/api/v1/hosts' },
    response: { status, data: {}, headers: {} },
});

describe('a server down behind nginx', () => {
    it.each([502, 503, 504])('%i shows the reconnecting dialog', async (status) => {
        failed.mockClear();
        await expect(handleResponseError(answer(status))).rejects.toBeTruthy();
        await vi.waitFor(() => expect(failed).toHaveBeenCalledTimes(1));
    });

    it('a 500 is one endpoint failing, not a down server', async () => {
        failed.mockClear();
        await expect(handleResponseError(answer(500))).rejects.toBeTruthy();
        await new Promise((resolve) => setTimeout(resolve, 20));
        expect(failed).not.toHaveBeenCalled();
    });
});
