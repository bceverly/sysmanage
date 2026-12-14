// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// ROADMAP 28.16 (G1): handlers show the server's refusal, not a generic error.

import { describe, expect, test } from 'vitest';
import { apiErrorText, serverErrorDetail } from '../../utils/apiErrorText';
import { failureLines, settleEach } from '../../utils/bulkResults';

const axiosError = (data: unknown) => ({ response: { status: 409, data } });

describe('apiErrorText', () => {
    test('a string detail (the 409 capability refusal) is shown', () => {
        const err = axiosError({ detail: "The agent on h does not support 'update_agent'.", reason: 'unsupported_capability' });
        expect(apiErrorText(err, 'Failed')).toBe("The agent on h does not support 'update_agent'.");
    });

    test('an object detail with a message is shown', () => {
        expect(apiErrorText(axiosError({ detail: { code: 'x', message: 'Not on macOS' } }), 'Failed')).toBe('Not on macOS');
    });

    test('validation errors are joined', () => {
        expect(serverErrorDetail(axiosError({ detail: [{ msg: 'a' }, { msg: 'b' }] }))).toBe('a; b');
    });

    test('no detail falls back', () => {
        expect(apiErrorText(new Error('network'), 'Failed')).toBe('Failed');
        expect(apiErrorText(axiosError({}), 'Failed')).toBe('Failed');
        expect(apiErrorText(undefined, 'Failed')).toBe('Failed');
    });
});

describe('settleEach', () => {
    test('one refused host does not fail the batch, and keeps its reason', async () => {
        const outcome = await settleEach(
            ['a', 'b', 'c'],
            async (id) => {
                if (id === 'b') throw axiosError({ detail: 'refused on b' });
                return id;
            },
            (id) => `host-${id}`,
            'Failed',
        );
        expect(outcome.succeeded).toBe(2);
        expect(outcome.failures).toEqual([{ id: 'b', name: 'host-b', reason: 'refused on b' }]);
        expect(failureLines(outcome.failures)).toBe('host-b: refused on b');
    });
});
