// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import { useEffect, useState } from 'react';

import { hasPermission } from './permissions';

/**
 * Whether the signed-in user holds ``role``: false until the permissions
 * load, and false when they cannot be loaded, so an action the server would
 * refuse is never offered.
 */
export const usePermission = (role: string): boolean => {
    const [allowed, setAllowed] = useState(false);
    useEffect(() => {
        let live = true;
        hasPermission(role)
            .then((value) => {
                if (live) setAllowed(value);
            })
            .catch(() => {
                if (live) setAllowed(false);
            });
        return () => {
            live = false;
        };
    }, [role]);
    return allowed;
};
