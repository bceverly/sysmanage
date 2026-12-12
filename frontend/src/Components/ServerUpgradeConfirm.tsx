// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * Asked before an update batch that upgrades the SysManage server itself
 * (2026-12-12: a fleet-wide patch run upgraded the server package on the
 * server's own host, and the console went dark with no warning).  The
 * upgrade migrates the databases and starts the server again by itself; this
 * says the console will drop for a while and reconnect, so nobody mistakes
 * that for a failure, and lets the user hold the server back.
 */

import React from 'react';
import { useTranslation } from 'react-i18next';
import {
  Button, Dialog, DialogActions, DialogContent, DialogContentText, DialogTitle,
} from '@mui/material';

/** The packages that are the SysManage server (and its own nginx). */
export const SERVER_PACKAGES: ReadonlySet<string> = new Set(['sysmanage', 'sysmanage-nginx']);

export const isServerPackage = (name: string): boolean => SERVER_PACKAGES.has(name);

const ServerUpgradeConfirm: React.FC<{
  hosts: number;
  onCancel: () => void;
  onConfirm: () => void;
}> = ({ hosts, onCancel, onConfirm }) => {
  const { t } = useTranslation();
  return (
    <Dialog open={hosts > 0} onClose={onCancel} data-testid="server-upgrade-confirm">
      <DialogTitle>{t('updates.serverUpgrade.title', 'Upgrade the SysManage server?')}</DialogTitle>
      <DialogContent>
        <DialogContentText sx={{ mb: 2 }}>
          {t('updates.serverUpgrade.selected', 'The SysManage server itself is among the selected updates, on {{count}} hosts.', { count: hosts })}
        </DialogContentText>
        <DialogContentText sx={{ mb: 2 }}>
          {t('updates.serverUpgrade.what', 'While it upgrades, the server stops, migrates its databases and starts again. This console loses its connection for a few minutes and reconnects by itself.')}
        </DialogContentText>
        <DialogContentText>
          {t('updates.serverUpgrade.ifStuck', 'If the console does not come back, sign in to the server and run sudo sysmanage-migrate, then sudo systemctl start sysmanage.')}
        </DialogContentText>
      </DialogContent>
      <DialogActions>
        <Button onClick={onCancel}>{t('common.cancel', 'Cancel')}</Button>
        <Button variant="contained" onClick={onConfirm} data-testid="server-upgrade-confirm-go">
          {t('updates.serverUpgrade.go', 'Upgrade the server too')}
        </Button>
      </DialogActions>
    </Dialog>
  );
};

export default ServerUpgradeConfirm;
