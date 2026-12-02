// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * Unit tests for commercialAntivirusService API service
 */

import { describe, it, expect, beforeEach, vi } from 'vitest';
import { getCommercialAntivirusProducts, getCommercialAntivirusStatus } from '../commercialAntivirusService';
import axiosInstance from '../api';

vi.mock('../api', () => ({
    default: {
        get: vi.fn(),
    },
}));

describe('Commercial Antivirus Service', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    it('fetches commercial antivirus status for a host', async () => {
        const data = { id: 'a1', host_id: 'h1', product_name: 'Defender' };
        vi.mocked(axiosInstance.get).mockResolvedValueOnce({ data } as never);

        const result = await getCommercialAntivirusStatus('h1');

        expect(result).toEqual(data);
        expect(axiosInstance.get).toHaveBeenCalledWith(
            '/api/v1/hosts/h1/commercial-antivirus-status',
        );
    });

    it('returns null when none present', async () => {
        vi.mocked(axiosInstance.get).mockResolvedValueOnce({ data: null } as never);
        const result = await getCommercialAntivirusStatus('h1');
        expect(result).toBeNull();
    });

    it('rethrows on error', async () => {
        vi.mocked(axiosInstance.get).mockRejectedValueOnce(new Error('boom'));
        await expect(getCommercialAntivirusStatus('h1')).rejects.toThrow('boom');
    });

    it('lists every product a host reported', async () => {
        const data = [{ id: 'a1', host_id: 'h1', product_name: 'CrowdStrike Falcon' }];
        vi.mocked(axiosInstance.get).mockResolvedValueOnce({ data } as never);
        expect(await getCommercialAntivirusProducts('h1')).toEqual(data);
        expect(axiosInstance.get).toHaveBeenCalledWith(
            '/api/v1/hosts/h1/commercial-antivirus-products',
        );
    });

    it('reads anything but a list as no products', async () => {
        vi.mocked(axiosInstance.get).mockResolvedValueOnce({ data: null } as never);
        expect(await getCommercialAntivirusProducts('h1')).toEqual([]);
    });
});
