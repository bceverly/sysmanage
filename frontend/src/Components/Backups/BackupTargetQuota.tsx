// Copyright (c) 2024-2027 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// A target on the operator's backup storage pool (multi-tenancy): the
// tenant's usage against its quota, its state, and the plan's minimum
// retention.  Over the quota past the grace period only NEW backups stop;
// restores, browsing, key export and existing snapshots never do.

import React from 'react';
import { Box, Chip, LinearProgress, Stack, Typography } from '@mui/material';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import type { BackupTarget, TargetQuota } from '../../Services/backups';
import { formatBytes } from './backupLabels';

type ChipColor = 'success' | 'warning' | 'error' | 'default';

const STATE_COLOR: Record<string, ChipColor> = {
    ok: 'success',
    near: 'warning',
    over: 'warning',
    blocked: 'error',
};

const quotaBarColor = (state: TargetQuota['state']): 'error' | 'primary' | 'warning' => {
    if (state === 'blocked') return 'error';
    if (state === 'ok') return 'primary';
    return 'warning';
};

const day = (iso: string | null): string => (iso ? iso.slice(0, 10) : '');

export const quotaStateLabel = (t: TFunction, quota: TargetQuota): string => {
    switch (quota.state) {
        case 'ok':
            return t('backups.quota.state.ok', 'Within quota');
        case 'near':
            return t('backups.quota.state.near', 'Near quota');
        case 'over':
            return t('backups.quota.state.over', 'Over quota: new backups stop on {{date}}',
                { date: day(quota.blocks_at) });
        case 'blocked':
            return t('backups.quota.state.blocked', 'Over quota: new backups are blocked');
        default:
            return t('backups.quota.state.unknown', 'Usage not reported yet');
    }
};

const BackupTargetQuota: React.FC<{ target: BackupTarget }> = ({ target }) => {
    const { t } = useTranslation();
    if (!target.pool_id) return null;
    const quota = target.quota ?? null;
    const percent = quota?.percent ?? null;
    return (
        <Box sx={{ mt: 1 }} data-testid="backup-target-quota">
            <Typography variant="body2" sx={{ color: 'text.secondary' }}>
                {t('backups.quota.provided', "Storage from your provider's pool")}
            </Typography>
            {quota && (
                <>
                    <Stack direction="row" spacing={1} useFlexGap sx={{ alignItems: 'center', flexWrap: 'wrap' }}>
                        <Typography variant="body2">
                            {quota.quota_bytes
                                ? t('backups.quota.usage', '{{used}} of {{quota}} ({{percent}}%)', {
                                    used: formatBytes(quota.used_bytes),
                                    quota: formatBytes(quota.quota_bytes),
                                    percent: percent ?? 0,
                                })
                                : t('backups.quota.noQuota', '{{used}} used, no quota',
                                    { used: formatBytes(quota.used_bytes) })}
                        </Typography>
                        <Chip size="small" variant="outlined" label={quotaStateLabel(t, quota)}
                            color={STATE_COLOR[quota.state ?? ''] ?? 'default'} />
                    </Stack>
                    {percent !== null && (
                        <LinearProgress variant="determinate" value={Math.min(100, percent)}
                            color={quotaBarColor(quota.state)}
                            sx={{ my: 0.5, maxWidth: 360 }}
                            aria-label={t('backups.quota.provided', "Storage from your provider's pool")} />
                    )}
                    {quota.min_keep_last ? (
                        <Typography variant="body2" sx={{ color: 'text.secondary' }}>
                            {t('backups.quota.minKeep', 'Your plan keeps at least {{n}} snapshots of each host',
                                { n: quota.min_keep_last })}
                        </Typography>
                    ) : null}
                    {(quota.state === 'over' || quota.state === 'blocked') && (
                        <Typography variant="caption" sx={{ color: 'text.secondary' }}>
                            {t('backups.quota.safety',
                                'Restores, browsing, key export and existing snapshots are never blocked.')}
                        </Typography>
                    )}
                </>
            )}
        </Box>
    );
};

export default BackupTargetQuota;
