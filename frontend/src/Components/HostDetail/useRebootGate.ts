// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import { useEffect, useMemo, useRef } from 'react';
import { useTranslation } from 'react-i18next';
import { useSearchParams } from 'react-router';

import { useHostAbility } from '../../hooks/useHostAbility';
import { hasPermissionSync, SecurityRoles } from '../../Services/permissions';
import { SysManageHost } from '../../Services/hosts';
import type { PluginHostActions } from '../../plugins/types';

export interface RebootGate {
    allowed: boolean;
    reason: string | null;
}

/**
 * Whether the host page's Reboot may be clicked, and why not: the agent's
 * ability (28.16 G1), the server's unsafe-reboot refusal (2026-11-19) and the
 * host being online.  The header's button and every other place that offers
 * the same reboot (a plugin tab's "Fixed on reboot", 2026-12-18) use this.
 */
export const useRebootGate = (host: SysManageHost | null | undefined): RebootGate => {
    const ability = useHostAbility(host, 'reboot_system');
    return useMemo(() => {
        if (host?.reboot_unsafe && ability.allowed) {
            return { allowed: false, reason: host.reboot_unsafe_reason ?? null };
        }
        return { allowed: ability.allowed && Boolean(host?.active), reason: ability.reason ?? null };
    }, [host?.reboot_unsafe, host?.reboot_unsafe_reason, host?.active, ability.allowed, ability.reason]);
};

/**
 * The host page's actions as a plugin tab receives them.  The reboot is the
 * page's own (its confirmation dialog, the orchestrated reboot of a host
 * with child hosts), refused without the REBOOT_HOST role.
 */
export const usePluginHostActions = (
    host: SysManageHost | null | undefined,
    onReboot: (() => void) | undefined,
): PluginHostActions => {
    const { t } = useTranslation();
    const gate = useRebootGate(host);
    return useMemo(() => {
        if (!onReboot) return {};
        if (!hasPermissionSync(SecurityRoles.REBOOT_HOST)) {
            return {
                reboot: {
                    onClick: onReboot,
                    allowed: false,
                    reason: t('hosts.noRebootRole', 'You do not have the Reboot Host role.'),
                },
            };
        }
        return { reboot: { onClick: onReboot, allowed: gate.allowed, reason: gate.reason } };
    }, [onReboot, gate.allowed, gate.reason, t]);
};

/**
 * ``/hosts/<id>?reboot=1`` (the vulnerability page's "Reboot") opens the
 * page's reboot confirmation once the host is loaded, when the reboot is
 * allowed; the parameter is removed either way.
 */
export const useRebootFromQuery = (
    host: SysManageHost | null | undefined,
    onReboot: () => void,
): void => {
    const [params, setParams] = useSearchParams();
    const gate = useRebootGate(host);
    const done = useRef(false);
    useEffect(() => {
        if (done.current || !host?.id || params.get('reboot') !== '1') return;
        done.current = true;
        const next = new URLSearchParams(params);
        next.delete('reboot');
        setParams(next, { replace: true });
        if (gate.allowed && hasPermissionSync(SecurityRoles.REBOOT_HOST)) onReboot();
    }, [host?.id, params, setParams, gate.allowed, onReboot]);
};
