// Copyright (c) 2024-2027 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * The storage host's datasets the cloud copy does not take yet, each with its
 * size and what one full copy of it would cost a month -- shown BEFORE it is
 * added (ROADMAP 27.3: nas also holds about 4.8 TB of case data and archives).
 */

import React from 'react';
import { Box, Button, Stack, Typography } from '@mui/material';
import { useTranslation } from 'react-i18next';

import { CloudCopyHostDatasets } from '../../Services/backupCloudCopy';
import { formatBytes, formatTime } from './backupLabels';

const CloudCopyOtherDatasets: React.FC<{
    listed: CloudCopyHostDatasets | null | undefined;
    include: string[];
    exclude: string[];
    onAdd: (name: string) => void;
}> = ({ listed, include, exclude, onAdd }) => {
    const { t } = useTranslation();
    if (!listed) {
        return (
            <Typography variant="body2" sx={{ color: 'text.secondary' }}>
                {t('backups.cloudCopy.others.none', "Check the bucket to list the storage host's other datasets and what each would cost.")}
            </Typography>
        );
    }
    const left = listed.datasets
        .filter(d => !d.in_copy && !include.includes(d.name) && !exclude.includes(d.name))
        .filter(d => d.name !== listed.storage_dataset)
        .sort((a, b) => b.send_bytes - a.send_bytes);
    return (
        <Box>
            <Typography variant="subtitle2">{t('backups.cloudCopy.others.title', 'Other datasets on the storage host')}</Typography>
            <Typography variant="body2" sx={{ color: 'text.secondary', mb: 1 }}>
                {t('backups.cloudCopy.others.reported', 'As the storage host reported them {{when}}. Each full copy kept is billed again.', {
                    when: listed.reported_at ? formatTime(listed.reported_at) : '-',
                })}
            </Typography>
            {left.length === 0 && (
                <Typography variant="body2">{t('backups.cloudCopy.others.allIn', 'Every dataset on the storage host is already in the copy.')}</Typography>
            )}
            {left.map(d => (
                <Stack key={d.name} direction="row" spacing={1} sx={{ alignItems: 'center', py: 0.25 }}>
                    <Typography variant="body2" sx={{ fontFamily: 'monospace', flexGrow: 1, wordBreak: 'break-all' }}>{d.name}</Typography>
                    <Typography variant="body2" sx={{ whiteSpace: 'nowrap' }}>
                        {d.monthly_usd === undefined
                            ? formatBytes(d.send_bytes)
                            : t('backups.cloudCopy.others.cost', '{{size}}, about {{usd}} a month for each full copy', {
                                size: formatBytes(d.send_bytes), usd: '$' + d.monthly_usd.toFixed(2),
                            })}
                    </Typography>
                    <Button size="small" sx={{ whiteSpace: 'nowrap', flexShrink: 0 }} onClick={() => onAdd(d.name)}>
                        {t('backups.cloudCopy.others.add', 'Add')}
                    </Button>
                </Stack>
            ))}
        </Box>
    );
};

export default CloudCopyOtherDatasets;
