// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// On an Apple Silicon Mac's page: whether its volume owner password is set
// (needed to install macOS updates and upgrades), with Set / Replace / Remove
// in a dialog (2026-12-20).  Renders nothing on any other host.

import React, { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Alert, Button } from '@mui/material';

import { SysManageHost } from '../../Services/hosts';
import { VolumeOwnerStatus, volumeOwnerService } from '../../Services/volumeOwner';
import { familyOf } from '../../utils/osFamily';
import VolumeOwnerDialog, { volumeOwnerKeyProblem, volumeOwnerSetLine } from '../VolumeOwnerDialog';

const VolumeOwnerNotice: React.FC<{ host?: SysManageHost | null }> = ({ host }) => {
    const { t } = useTranslation();
    const [status, setStatus] = useState<VolumeOwnerStatus | null>(null);
    const [open, setOpen] = useState(false);
    const isMac = familyOf(host) === 'macos';
    const hostId = host?.id ? String(host.id) : '';

    useEffect(() => {
        if (!isMac || !hostId) return;
        let live = true;
        volumeOwnerService
            .get(hostId)
            .then((answer) => {
                if (live) setStatus(answer);
            })
            .catch(() => {
                if (live) setStatus(null);
            });
        return () => {
            live = false;
        };
    }, [isMac, hostId]);

    if (!isMac || !status?.needed) return null;
    const keyProblem = status.set ? volumeOwnerKeyProblem(t, status.key_problem) : null;
    const line = status.set
        ? volumeOwnerSetLine(t, status)
        : t(
              'volumeOwner.needed',
              "This Mac needs a volume owner's password to install macOS updates and upgrades from SysManage.",
          );
    return (
        <>
            <Alert
                severity={status.set && !keyProblem ? 'info' : 'warning'}
                sx={{ mb: 2 }}
                action={
                    <Button color="inherit" size="small" onClick={() => setOpen(true)}>
                        {status.set
                            ? t('volumeOwner.manage', 'Volume owner password')
                            : t('volumeOwner.setAction', 'Set volume owner password')}
                    </Button>
                }
            >
                {line}
                {keyProblem ? ` ${keyProblem}` : ''}
            </Alert>
            <VolumeOwnerDialog
                open={open}
                hostId={hostId}
                hostName={host?.fqdn || ''}
                status={status}
                onClose={() => setOpen(false)}
                onChanged={setStatus}
            />
        </>
    );
};

export default VolumeOwnerNotice;
