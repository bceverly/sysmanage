// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// On a Mac's page: "Full Disk Access not granted", with the steps, before
// the first capture rather than after one ends incomplete (ROADMAP 28.17).
// The agent reports it in its capability report (a read-only probe of a
// protected file).  Renders nothing on any other host, when it is granted,
// or when the agent is too old to say.

import React, { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Alert, AlertTitle, Box, Button, Stack, Typography } from '@mui/material';

import { SysManageHost } from '../../Services/hosts';
import { recheckBackup } from '../../Services/backups';
import { saveFullDiskAccessProfile } from '../../Services/macFullDiskAccess';
import { familyOf } from '../../utils/osFamily';

/** Where the agent's interpreter is when the agent does not say. */
export const DEFAULT_AGENT_PYTHON = '/opt/sysmanage-agent/python/bin/python3.12';
export const RESTATE_PATH = '/usr/local/sbin/restate';

/** The grant steps, shared with the Backups page card. */
export const FullDiskAccessSteps: React.FC<{ program?: string | null }> = ({ program }) => {
    const { t } = useTranslation();
    return (
        <Box component="ol" sx={{ my: 1, pl: 3 }}>
            <li>
                <Typography variant="body2">
                    {t(
                        'fullDiskAccess.stepMdm',
                        'With an MDM (Jamf, Intune, Kandji, Mosyle): download the Full Disk Access profile and deploy it to the Mac. macOS installs privacy profiles only from an MDM.',
                    )}
                </Typography>
            </li>
            <li>
                <Typography variant="body2">
                    {t(
                        'fullDiskAccess.stepManual',
                        'Without an MDM: on the Mac, open System Settings, Privacy & Security, Full Disk Access; click +, press Command-Shift-G, enter {{program}} and turn it on. Do the same for {{restate}}. The grant lasts across upgrades.',
                        { program: program || DEFAULT_AGENT_PYTHON, restate: RESTATE_PATH },
                    )}
                </Typography>
            </li>
        </Box>
    );
};

const FullDiskAccessNotice: React.FC<{ host?: SysManageHost | null }> = ({ host }) => {
    const { t } = useTranslation();
    const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null);
    const [busy, setBusy] = useState(false);
    const report = host?.agent_capabilities?.full_disk_access;
    if (familyOf(host) !== 'macos' || !report || report.state === 'granted') return null;
    const hostId = host?.id ? String(host.id) : '';

    const download = async () => {
        try {
            await saveFullDiskAccessProfile();
        } catch {
            setNote({ ok: false, text: t('fullDiskAccess.downloadFailed', 'The profile could not be downloaded.') });
        }
    };
    const checkAgain = async () => {
        setBusy(true);
        try {
            await recheckBackup(hostId);
            setNote({ ok: true, text: t('fullDiskAccess.checkSent', 'Asked the agent to check again; reload this page in a minute.') });
        } catch {
            setNote({ ok: false, text: t('fullDiskAccess.checkFailed', 'The agent could not be asked to check again.') });
        } finally {
            setBusy(false);
        }
    };

    const denied = report.state === 'denied';
    return (
        <Alert severity={denied ? 'warning' : 'info'} sx={{ mb: 2 }} data-testid="full-disk-access-notice">
            <AlertTitle>
                {denied
                    ? t('fullDiskAccess.notGranted', 'Full Disk Access not granted')
                    : t('fullDiskAccess.unknownTitle', 'Full Disk Access not known')}
            </AlertTitle>
            <Typography variant="body2">
                {denied
                    ? t(
                          'fullDiskAccess.notGrantedWhy',
                          'The agent on this Mac does not have Full Disk Access. A backup would skip the protected files (Mail, Messages, Safari and other apps\' data) and end incomplete, and the Notes export cannot run. Grant it before the first backup:',
                      )
                    : t(
                          'fullDiskAccess.unknownWhy',
                          'The agent on this Mac could not tell whether it has Full Disk Access. If backups end incomplete, grant it:',
                      )}
            </Typography>
            <FullDiskAccessSteps program={report.program} />
            <Stack direction="row" spacing={1} sx={{ mt: 1 }}>
                <Button size="small" variant="outlined" color="inherit" onClick={() => void download()}>
                    {t('fullDiskAccess.download', 'Download Full Disk Access profile')}
                </Button>
                <Button size="small" color="inherit" disabled={busy || !hostId} onClick={() => void checkAgain()}>
                    {t('fullDiskAccess.checkAgain', 'Check again')}
                </Button>
            </Stack>
            {note && (
                <Typography variant="body2" color={note.ok ? 'text.secondary' : 'error'} sx={{ mt: 1 }}>
                    {note.text}
                </Typography>
            )}
        </Alert>
    );
};

export default FullDiskAccessNotice;
