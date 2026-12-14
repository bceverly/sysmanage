// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import React from 'react';
import { Tooltip } from '@mui/material';

import type { HostAbility } from '../utils/hostAbility';

interface AbilityTooltipProps {
    ability: Pick<HostAbility, 'allowed' | 'reason'>;
    children: React.ReactElement;
    // A tooltip the action shows when it IS allowed (its usual hint).
    title?: React.ReactNode;
}

/**
 * Wraps a host action so a refusal reads as its tooltip (ROADMAP 28.16, G1).
 * The child is expected to be disabled by the caller when
 * ``ability.allowed`` is false; a disabled button fires no pointer events,
 * hence the ``span`` the tooltip actually listens on.
 */
const AbilityTooltip: React.FC<AbilityTooltipProps> = ({ ability, children, title }) => {
    const text = ability.allowed ? (title ?? '') : (ability.reason ?? '');
    if (!text) {
        return children;
    }
    return (
        <Tooltip title={text}>
            <span style={{ display: 'inline-flex' }}>{children}</span>
        </Tooltip>
    );
};

export default AbilityTooltip;
