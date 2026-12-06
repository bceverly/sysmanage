// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import { render } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import React from 'react';

import { NAVBAR_HEIGHT_VAR, useNavbarHeight } from '../../Components/useNavbarHeight';

const Header: React.FC<{ show: boolean }> = ({ show }) => {
    const ref = useNavbarHeight();
    return show ? <header ref={ref} data-testid="hdr" /> : null;
};

describe('useNavbarHeight', () => {
    afterEach(() => document.documentElement.style.removeProperty(NAVBAR_HEIGHT_VAR));

    it('publishes the navbar\'s measured height, and clears it when there is none', () => {
        Object.defineProperty(HTMLElement.prototype, 'offsetHeight', { configurable: true, get: () => 132 });
        const { rerender } = render(<Header show />);
        expect(document.documentElement.style.getPropertyValue(NAVBAR_HEIGHT_VAR)).toBe('132px');
        rerender(<Header show={false} />);
        expect(document.documentElement.style.getPropertyValue(NAVBAR_HEIGHT_VAR)).toBe('');
    });
});
