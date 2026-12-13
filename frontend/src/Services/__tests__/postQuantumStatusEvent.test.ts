// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Every status the server returns is announced, so the banner follows a
// change made on the settings card at once ("Clear the list" left the
// banner up until a reload, 2026-12-13).
import { describe, expect, it, vi } from 'vitest';

const axios = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock('../api', () => ({ default: axios }));

import { POST_QUANTUM_STATUS_EVENT, postQuantumService } from '../postQuantum';

describe('post-quantum status event', () => {
    it('announces the status a change returns', async () => {
        const cleared = { hosts: { post_quantum: 15, classical: 0, unknown: 0 }, refused: [] };
        axios.post.mockResolvedValue({ data: cleared, headers: {} });
        const seen = vi.fn();
        const listen = (event: Event) => seen((event as CustomEvent).detail);
        globalThis.addEventListener(POST_QUANTUM_STATUS_EVENT, listen);
        try {
            await postQuantumService.clearRefused();
        } finally {
            globalThis.removeEventListener(POST_QUANTUM_STATUS_EVENT, listen);
        }
        expect(seen).toHaveBeenCalledWith(cleared);
    });

    it('announces nothing for a reply that is not a status', async () => {
        axios.get.mockResolvedValue({ data: '<html>', headers: {} });
        const seen = vi.fn();
        globalThis.addEventListener(POST_QUANTUM_STATUS_EVENT, seen);
        try {
            await postQuantumService.get();
        } finally {
            globalThis.removeEventListener(POST_QUANTUM_STATUS_EVENT, seen);
        }
        expect(seen).not.toHaveBeenCalled();
    });
});
