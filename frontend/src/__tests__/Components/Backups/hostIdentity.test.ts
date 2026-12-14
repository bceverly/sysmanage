// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import { describe, test, expect } from 'vitest';

import { isHostLabel, isMacAddress } from '../../../Components/Backups/hostIdentity';

// The same answers as the regular expressions these replaced:
//   /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/ and
//   /^[0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5}$/
describe('isHostLabel', () => {
    test.each(['a', '0', 'web-01', 'a'.repeat(63), 'x1-y2-z3'])('accepts %s', (name) => {
        expect(isHostLabel(name)).toBe(true);
    });

    test.each(['', '-a', 'a-', 'A', 'web_01', 'a.b', 'a'.repeat(64), 'web 01', '-'])('refuses %j', (name) => {
        expect(isHostLabel(name)).toBe(false);
    });
});

describe('isMacAddress', () => {
    test.each(['aa:bb:cc:dd:ee:ff', '00:11:22:33:44:55', 'AA:bB:0c:Dd:9E:f0'])('accepts %s', (mac) => {
        expect(isMacAddress(mac)).toBe(true);
    });

    test.each([
        '',
        'aa:bb:cc:dd:ee',
        'aa:bb:cc:dd:ee:ff:00',
        'aa-bb-cc-dd-ee-ff',
        'aabb.ccdd.eeff',
        'aa:bb:cc:dd:ee:fg',
        'a:bb:cc:dd:ee:ff',
        'aaa:bb:cc:dd:ee:ff',
        'aa:bb:cc:dd:ee:ff:',
    ])('refuses %j', (mac) => {
        expect(isMacAddress(mac)).toBe(false);
    });
});
