// Copyright (c) 2024-2027 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// What Equip for backup did about antivirus scanning (2026-12-02).  On
// Windows, Microsoft Defender scanned every file restate opened: on x13s an
// estimate walked about 3,700 paths a minute, and about 90,000 once restate's
// process was excluded.  Equip adds that process exclusion where Defender
// runs; tamper protection or a policy may block it.  Other products are
// never changed: the host says which need their vendor's console, and for
// CrowdStrike, SentinelOne, Sophos, Trellix and Symantec (on Windows, Linux
// and macOS alike, 2026-12-02) which file to exclude and where.

import React from 'react';
import { Stack, Tooltip, Typography } from '@mui/material';
import InfoOutlinedIcon from '@mui/icons-material/InfoOutlined';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import type { BackupEquipState } from '../../Services/backups';

interface Line {
    text: string;
    warn: boolean;
}

/** The lines to show; [] when Equip reported nothing (or no Defender). */
export const exclusionLines = (t: TFunction, equip?: BackupEquipState | null): Line[] => {
    if (equip?.status !== 'ok') return [];
    const lines: Line[] = [];
    switch (equip.defender_exclusion) {
        case 'added':
        case 'present':
            lines.push({ warn: false, text: t('backups.equip.exclusion.added',
                'Microsoft Defender: restate is excluded from real-time scanning (a process exclusion)') });
            break;
        case 'blocked':
            lines.push({ warn: true, text: t('backups.equip.exclusion.blocked',
                'Microsoft Defender: tamper protection or a policy blocked the exclusion for restate, so backups run slower') });
            break;
        case 'failed':
            lines.push({ warn: true, text: t('backups.equip.exclusion.failed',
                'Microsoft Defender: the exclusion for restate could not be added') });
            break;
        default:
            break;
    }
    for (const other of equip.antivirus_exclusions ?? []) {
        if (other.status !== 'manual') {
            lines.push({ warn: false, text: t('backups.equip.exclusion.notSupported',
                '{{product}}: SysManage cannot add an exclusion for restate to this product',
                { product: other.product }) });
        } else if (other.vendor && other.exclude) {
            lines.push({ warn: true, text: consoleLine(t, other.vendor, other.product, other.exclude) });
        } else {
            lines.push({ warn: true, text: t('backups.equip.exclusion.manual',
                '{{product}}: add a process exclusion for restate in its management console',
                { product: other.product }) });
        }
    }
    return lines;
};

/** Where in a vendor's console an operator excludes restate's executable. */
export const consoleLine = (t: TFunction, vendor: string, product: string, path: string): string => {
    const values = { product, path };
    switch (vendor) {
        case 'crowdstrike':
            return t('backups.equip.exclusion.console.crowdstrike',
                '{{product}}: in the Falcon console, add a Sensor Visibility exclusion for {{path}} (exclusions are set there, not on the host)', values);
        case 'sentinelone':
            return t('backups.equip.exclusion.console.sentinelone',
                '{{product}}: in the SentinelOne management console, add a path exclusion for {{path}} in Interoperability or Performance Focus mode (exclusions are set there, not on the host)', values);
        case 'sophos':
            return t('backups.equip.exclusion.console.sophos',
                '{{product}}: in Sophos Central, add a global exclusion for {{path}} (exclusions are set there, not on the host)', values);
        case 'trellix':
            return t('backups.equip.exclusion.console.trellix',
                '{{product}}: in Trellix ePO, add {{path}} as a low-risk process in the Threat Prevention On-Access Scan policy (exclusions are set there, not on the host)', values);
        default:
            return t('backups.equip.exclusion.console.symantec',
                '{{product}}: in Symantec Endpoint Protection Manager, add an application exception for {{path}} in the Exceptions policy (exclusions are set there, not on the host)', values);
    }
};

const AntivirusExclusionNote: React.FC<{ equip?: BackupEquipState | null }> = ({ equip }) => {
    const { t } = useTranslation();
    const lines = exclusionLines(t, equip);
    if (!lines.length) return null;
    const help = t('backups.equip.exclusion.help',
        'A process exclusion stops real-time scanning of the files restate itself opens, so scanning does not slow backups. It adds no folder or file exclusions: the same files are still scanned when any other program opens them, and by scheduled scans.');
    const blocked = equip?.defender_exclusion === 'blocked' || equip?.defender_exclusion === 'failed';
    return (
        <Tooltip title={blocked && equip?.detail ? `${help} (${equip.detail})` : help} placement="bottom-start">
            <Stack direction="row" spacing={0.5} sx={{ alignItems: 'flex-start', mt: 0.5 }}>
                <InfoOutlinedIcon fontSize="inherit" color="action" sx={{ mt: '2px' }} />
                <Stack spacing={0.25}>
                    {lines.map(line => (
                        <Typography key={line.text} variant="caption" color={line.warn ? 'warning.main' : 'text.secondary'}
                            sx={{ display: 'block' }}>
                            {line.text}
                        </Typography>
                    ))}
                </Stack>
            </Stack>
        </Tooltip>
    );
};

export default AntivirusExclusionNote;
