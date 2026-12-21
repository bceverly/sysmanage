// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * The plugin loader retries a failed discovery (the server restarting) instead
 * of leaving the page without its Pro+ screens until a full reload (found on
 * prod 2026-12-21), and never runs a bundle twice.
 */
import { render, act } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { PluginProvider } from '../../plugins/PluginContext';

const ok = (body: unknown) => ({ ok: true, status: 200, json: async () => body, text: async () => body as string });
const fail = (status: number) => ({ ok: false, status, json: async () => ({}), text: async () => '' });

describe('PluginProvider loading', () => {
    const RUN = "document.body.setAttribute('data-runs', String(Number(document.body.getAttribute('data-runs') || 0) + 1))";
    const runs = () => Number(document.body.getAttribute('data-runs') || 0);

    beforeEach(() => {
        vi.useFakeTimers();
        localStorage.setItem('bearer_token', 'tok');
        document.body.removeAttribute('data-runs');
    });

    afterEach(() => {
        vi.useRealTimers();
        vi.unstubAllGlobals();
        localStorage.clear();
    });

    const settle = async (ms = 0) => {
        await act(async () => {
            await vi.advanceTimersByTimeAsync(ms);
        });
    };

    it('retries discovery after a 502 and then runs the bundle once', async () => {
        const fetchMock = vi.fn()
            .mockResolvedValueOnce(fail(502))
            .mockResolvedValueOnce(ok({ bundles: ['/api/v1/plugins/bundle/a.js'] }))
            .mockResolvedValueOnce(ok(RUN));
        vi.stubGlobal('fetch', fetchMock);
        render(<PluginProvider><div /></PluginProvider>);
        await settle();
        expect(runs()).toBe(0);
        await settle(2000);
        expect(runs()).toBe(1);
        await settle(120000);
        expect(fetchMock).toHaveBeenCalledTimes(3);
    });

    it('retries after a network error', async () => {
        const fetchMock = vi.fn()
            .mockRejectedValueOnce(new TypeError('Failed to fetch'))
            .mockResolvedValueOnce(ok({ bundles: ['/b.js'] }))
            .mockResolvedValueOnce(ok(RUN));
        vi.stubGlobal('fetch', fetchMock);
        render(<PluginProvider><div /></PluginProvider>);
        await settle(2000);
        expect(runs()).toBe(1);
    });

    it('fetches only the bundle that failed, not the ones already run', async () => {
        const fetchMock = vi.fn((url: string) => {
            if (url.endsWith('/plugins/bundles')) return Promise.resolve(ok({ bundles: ['/a.js', '/b.js'] }));
            if (url === '/b.js' && fetchMock.mock.calls.filter(c => c[0] === '/b.js').length === 1) {
                return Promise.resolve(fail(503));
            }
            return Promise.resolve(ok(RUN));
        });
        vi.stubGlobal('fetch', fetchMock);
        render(<PluginProvider><div /></PluginProvider>);
        await settle();
        expect(runs()).toBe(1);
        await settle(2000);
        expect(runs()).toBe(2);
        expect(fetchMock.mock.calls.filter(c => c[0] === '/a.js')).toHaveLength(1);
    });

    it('does not retry a 4xx answer', async () => {
        const fetchMock = vi.fn().mockResolvedValue(fail(403));
        vi.stubGlobal('fetch', fetchMock);
        render(<PluginProvider><div /></PluginProvider>);
        await settle(120000);
        expect(fetchMock).toHaveBeenCalledTimes(1);
    });

    it('gives up after the last try', async () => {
        const fetchMock = vi.fn().mockResolvedValue(fail(502));
        vi.stubGlobal('fetch', fetchMock);
        render(<PluginProvider><div /></PluginProvider>);
        await settle(3600000);
        expect(fetchMock).toHaveBeenCalledTimes(25);
    });
});
