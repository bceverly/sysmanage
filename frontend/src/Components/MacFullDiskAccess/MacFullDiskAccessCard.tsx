// Copyright (c) 2024-2027 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// The Backups page's Full Disk Access card (ROADMAP 28.17): shown when a Mac
// is among the hosts.  What the profile grants, whether this server serves
// it signed, the download, and the steps without an MDM.

import React, { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Alert, Button, Paper, Typography } from '@mui/material';

import {
    FullDiskAccessProfileInfo,
    getFullDiskAccessProfileInfo,
    saveFullDiskAccessProfile,
} from '../../Services/macFullDiskAccess';
import { FullDiskAccessSteps } from './FullDiskAccessNotice';

const MacFullDiskAccessCard: React.FC<{ show: boolean }> = ({ show }) => {
    const { t } = useTranslation();
    const [info, setInfo] = useState<FullDiskAccessProfileInfo | null>(null);
    const [failed, setFailed] = useState(false);

    useEffect(() => {
        if (!show) return;
        let live = true;
        getFullDiskAccessProfileInfo()
            .then((answer) => {
                if (live) setInfo(answer);
            })
            .catch(() => undefined);
        return () => {
            live = false;
        };
    }, [show]);

    if (!show) return null;
    const download = async () => {
        setFailed(false);
        try {
            await saveFullDiskAccessProfile();
        } catch {
            setFailed(true);
        }
    };
    return (
        <Paper variant="outlined" sx={{ p: 2, mb: 3 }} data-testid="mac-full-disk-access-card">
            <Typography variant="h6" sx={{ mb: 1 }}>
                {t('fullDiskAccess.cardTitle', 'Full Disk Access on Macs')}
            </Typography>
            <Typography variant="body2" sx={{ mb: 1 }}>
                {t(
                    'fullDiskAccess.cardIntro',
                    'macOS lets a program read protected files (Mail, Messages, Safari and other apps\' data) only with Full Disk Access, even as root. The profile grants it to restate and the SysManage agent, each by its identifier and the Team ID {{team}}, so the grant lasts across upgrades.',
                    { team: info?.team_id ?? 'M2M9W5M6KG' },
                )}
            </Typography>
            <FullDiskAccessSteps />
            {info && (
                <Typography variant="body2" sx={{ color: 'text.secondary', mb: 1 }}>
                    {info.signed
                        ? t('fullDiskAccess.servedSigned', 'This server serves the profile signed with the Developer ID.')
                        : t(
                              'fullDiskAccess.servedUnsigned',
                              'This server serves the profile unsigned; an MDM signs what it deploys. Each release carries a signed copy: put it at {{path}} on this server to serve that one.',
                              { path: info.signed_path },
                          )}
                </Typography>
            )}
            <Button size="small" variant="outlined" onClick={() => void download()}>
                {t('fullDiskAccess.download', 'Download Full Disk Access profile')}
            </Button>
            {failed && (
                <Alert severity="error" sx={{ mt: 1 }}>
                    {t('fullDiskAccess.downloadFailed', 'The profile could not be downloaded.')}
                </Alert>
            )}
        </Paper>
    );
};

export default MacFullDiskAccessCard;
