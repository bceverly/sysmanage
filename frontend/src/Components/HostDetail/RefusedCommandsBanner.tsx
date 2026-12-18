// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import React, { useCallback, useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import Alert from '@mui/material/Alert';
import AlertTitle from '@mui/material/AlertTitle';

import { commandPolicyService, RefusedCommands } from '../../Services/commandPolicy';
import { formatUTCTimestamp } from '../../utils/dateUtils';

const POLL_MS = 60000;
const SHOWN = 5;

/** A command class (the agent's command_policy classes) in the reader's language. */
export const commandClassLabel = (t: TFunction, name: string): string => {
    const known: Record<string, string> = {
        inventory: t('commandPolicy.class.inventory', 'Inventory'),
        updates: t('commandPolicy.class.updates', 'Software updates'),
        system: t('commandPolicy.class.system', 'System changes'),
        security: t('commandPolicy.class.security', 'Security scans'),
        scripts: t('commandPolicy.class.scripts', 'Scripts and code'),
        backups: t('commandPolicy.class.backups', 'Backups'),
        unclassified: t('commandPolicy.class.unclassified', 'Unclassified commands'),
    };
    return known[name] || name;
};

interface Props {
    hostId: string;
}

/**
 * Shown on the host page when the host refused commands by its own command
 * policy: the action did not fail and did not run, the host does not accept
 * that kind of command.  Only the host's administrator can change that.
 */
const RefusedCommandsBanner: React.FC<Props> = ({ hostId }) => {
    const { t } = useTranslation();
    const [data, setData] = useState<RefusedCommands | null>(null);

    const refresh = useCallback(async () => {
        if (!hostId) {
            return;
        }
        try {
            setData(await commandPolicyService.refusedCommands(hostId));
        } catch {
            // No banner rather than a wrong one (e.g. a viewer without rights).
            setData(null);
        }
    }, [hostId]);

    useEffect(() => {
        void refresh();
        const timer = setInterval(() => { void refresh(); }, POLL_MS);
        return () => clearInterval(timer);
    }, [refresh]);

    const refusals = data?.refusals ?? [];
    if (refusals.length === 0) {
        return null;
    }
    const accepted = refusals[0].allowed_classes.map((name) => commandClassLabel(t, name)).join(', ');
    return (
        <Alert severity="info" sx={{ mb: 2 }} data-testid="refused-commands-banner">
            <AlertTitle>
                {t('hostDetail.refusedCommands.title', "Refused by this host's command policy")}
            </AlertTitle>
            {t(
                'hostDetail.refusedCommands.help',
                "This host's agent configuration file (command_policy.allow) decides which kinds of command the host accepts. SysManage cannot change it: only the host's administrator can.",
            )}
            {accepted && (
                <div>
                    {t('hostDetail.refusedCommands.accepts', 'Accepted here: {{classes}}', { classes: accepted })}
                </div>
            )}
            <ul style={{ margin: '4px 0 0', paddingLeft: 20 }}>
                {refusals.slice(0, SHOWN).map((refusal, index) => (
                    <li key={`${refusal.timestamp ?? ''}-${refusal.command_type}-${index}`}>
                        {t(
                            'hostDetail.refusedCommands.item',
                            '{{time}}: {{command}} ({{commandClass}} are not accepted)',
                            {
                                time: formatUTCTimestamp(refusal.timestamp ?? ''),
                                command: refusal.command_type,
                                commandClass: commandClassLabel(t, refusal.command_class),
                            },
                        )}
                    </li>
                ))}
            </ul>
        </Alert>
    );
};

export default RefusedCommandsBanner;
