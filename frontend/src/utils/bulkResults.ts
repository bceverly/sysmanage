// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import { apiErrorText } from './apiErrorText';

// A bulk host action, one request per host (ROADMAP 28.16, G1/G26).  With
// Promise.all one refused host reported the whole batch failed -- or, where
// the error went only to the console, nothing at all.  Each host is settled
// on its own and every refusal keeps the server's reason.

export interface BulkFailure {
    id: string;
    name: string;
    reason: string;
}

export interface BulkOutcome {
    succeeded: number;
    failures: BulkFailure[];
}

export const settleEach = async <T extends string | number>(
    ids: readonly T[],
    action: (id: string) => Promise<unknown>,
    nameOf: (id: T) => string,
    fallback: string,
): Promise<BulkOutcome> => {
    const results = await Promise.allSettled(ids.map((id) => action(String(id))));
    const failures: BulkFailure[] = [];
    results.forEach((result, index) => {
        if (result.status === 'rejected') {
            failures.push({
                id: String(ids[index]),
                name: nameOf(ids[index]),
                reason: apiErrorText(result.reason, fallback),
            });
        }
    });
    return { succeeded: results.length - failures.length, failures };
};

/** "host: reason" lines, one per refused host. */
export const failureLines = (failures: readonly BulkFailure[]): string =>
    failures.map((failure) => `${failure.name}: ${failure.reason}`).join('\n');
