// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import { useMemo } from 'react';
import { useTranslation } from 'react-i18next';

import {
    AbilityHost,
    HostAbility,
    ServerEligibility,
    hostAbility,
} from '../utils/hostAbility';

/**
 * Can this host do ``command``?  ``{allowed, code, reason}`` from the agent's
 * capability report and, for plan-based features, the server's eligibility
 * (ROADMAP 28.16, G1).  An action that is not allowed is DISABLED with
 * ``reason`` as its tooltip (see AbilityTooltip), never hidden.
 *
 * ``command`` may be null for a feature gated by eligibility alone.
 */
export const useHostAbility = (
    host: AbilityHost | null | undefined,
    command: string | readonly string[] | null,
    eligibility?: ServerEligibility | null,
): HostAbility => {
    const { t } = useTranslation();
    const key = Array.isArray(command) ? command.join(',') : command;
    return useMemo(
        () => hostAbility(t, host, command, { eligibility }),
        // ``command`` is folded into ``key`` so an inline array literal does
        // not recompute on every render.
        // eslint-disable-next-line react-hooks/exhaustive-deps
        [t, host?.agent_capabilities, host?.platform, key, eligibility?.eligible, eligibility?.reason, eligibility?.detail],
    );
};

export default useHostAbility;
