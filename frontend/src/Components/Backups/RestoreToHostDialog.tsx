// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * Restore to another host (ROADMAP 27.2, Community): the host's whole
 * snapshot restored onto a replacement the operator built and enrolled by
 * hand.  The replacement keeps its own name and identity, and its own
 * network unless the operator chooses the snapshot's; it reboots and reports in, and only then is this host left or shut down.
 * Building the replacement, PXE and migrations are Enterprise.
 */

import React, { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';

import Alert from '@mui/material/Alert';
import Button from '@mui/material/Button';
import Checkbox from '@mui/material/Checkbox';
import Dialog from '@mui/material/Dialog';
import DialogActions from '@mui/material/DialogActions';
import DialogContent from '@mui/material/DialogContent';
import DialogTitle from '@mui/material/DialogTitle';
import FormControlLabel from '@mui/material/FormControlLabel';
import MenuItem from '@mui/material/MenuItem';
import Stack from '@mui/material/Stack';
import TextField from '@mui/material/TextField';
import Typography from '@mui/material/Typography';

import { useModuleLicensed } from '../../hooks/useModuleLicensed';
import { getRestoreToOptions, restoreToHost, RestoreToOptions } from '../../Services/backupRecovery';
import { apiDetail } from './backupLabels';
import KeepNetworkField from './KeepNetworkField';
import RecoverySheet, { sheetColumn } from './RecoverySheet';

const RestoreToHostDialog: React.FC<{ hostId: string; fqdn: string; onClose: () => void; onStarted?: () => void }> = ({
  hostId, fqdn, onClose, onStarted,
}) => {
  const { t } = useTranslation();
  const enterprise = useModuleLicensed('backup_ops_engine');
  const [options, setOptions] = useState<RestoreToOptions | null>(null);
  const [snapshot, setSnapshot] = useState('');
  const [onto, setOnto] = useState('');
  const [packages, setPackages] = useState(true);
  const [reboot, setReboot] = useState(true);
  const [shutdown, setShutdown] = useState(false);
  const [unsigned, setUnsigned] = useState(false);
  const [overwrite, setOverwrite] = useState(false);
  // Another machine: its own network, not the snapshot's, unless chosen.
  const [keepNetwork, setKeepNetwork] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);

  useEffect(() => {
    getRestoreToOptions(hostId).then((found) => {
      setOptions(found);
      setSnapshot(found.snapshots?.[0] ?? '');
    }).catch((err) => setError(apiDetail(err, t('backups.restoreTo.loadFailed', 'What can be restored could not be loaded.'))));
  }, [hostId, t]);

  const target = options?.targets?.find((h) => h.id === onto);
  const start = async () => {
    setError(null);
    try {
      const answer = await restoreToHost(hostId, {
        snapshot, target_host_id: onto, packages, reboot: reboot && !target?.boot_unlock,
        source_action: shutdown ? 'shutdown' : 'leave', acknowledge_unsigned: unsigned,
        acknowledge_overwrite: overwrite, keep_network: keepNetwork,
      });
      setDone(answer.status === 'awaiting_approval'
        ? t('backups.restoreTo.held', 'The restore waits for a second person with the Restore Files role to approve it.')
        : t('backups.restoreTo.started', 'The restore has started. Follow it under Recoveries on the Backups page.'));
      onStarted?.();
    } catch (err) {
      setError(apiDetail(err, t('backups.restoreTo.failed', 'The restore could not be started.')));
    }
  };
  const ready = !!options?.available && !!snapshot && !!onto && overwrite && !done;
  return (
    <Dialog open onClose={onClose} fullWidth maxWidth="md">
      <DialogTitle>{t('backups.restoreTo.title', 'Restore {{host}} to another host', { host: fqdn })}</DialogTitle>
      <DialogContent>
        <Typography variant="body2" sx={{ mb: 2 }}>
          {t('backups.restoreTo.help', 'The whole snapshot is restored onto a host you built and enrolled. That host keeps its own name and identity, and the packages the snapshot had are put back at their versions. Nothing is done to this host until the other one has restored the snapshot and reported in again.')}
        </Typography>
        {!enterprise && (
          <Alert severity="info" sx={{ mb: 2 }}>
            {t('backups.restoreTo.enterpriseNote', 'Building a new host for the snapshot, rebuilding over PXE and migrations need SysManage Enterprise.')}
          </Alert>
        )}
        {options && !options.available && (
          <Alert severity="info" sx={{ mb: 2 }}>{options.refusal_text ?? options.refusal}</Alert>
        )}
        {options?.available && (
          <Stack spacing={2}>
            <TextField select label={t('backups.clone.snapshot', 'Snapshot')} value={snapshot}
              onChange={(e) => setSnapshot(e.target.value)}>
              {(options.snapshots ?? []).map((s) => <MenuItem key={s} value={s}>{s}</MenuItem>)}
            </TextField>
            <TextField select label={t('backups.restoreTo.target', 'Host to restore onto')} value={onto}
              onChange={(e) => setOnto(e.target.value)}
              helperText={(options.targets ?? []).length === 0
                ? t('backups.restoreTo.noTarget', 'No other active Linux host of the same distribution with a privileged agent is enrolled.')
                : undefined}>
              {(options.targets ?? []).map((h) => <MenuItem key={h.id} value={h.id}>{h.fqdn}</MenuItem>)}
            </TextField>
            {options.source && (
              <RecoverySheet source={sheetColumn(fqdn, options.source)}
                onto={target ? sheetColumn(target.fqdn, target.sheet) : null} />
            )}
            <FormControlLabel control={<Checkbox checked={packages} onChange={(e) => setPackages(e.target.checked)} />}
              label={t('backups.restoreTo.packages', 'Put back the snapshot\'s packages at their versions')} />
            <KeepNetworkField checked={keepNetwork} onChange={setKeepNetwork} />
            <FormControlLabel control={<Checkbox checked={reboot && !target?.boot_unlock} disabled={!!target?.boot_unlock}
              onChange={(e) => setReboot(e.target.checked)} />}
              label={target?.boot_unlock
                ? t('backups.restoreTo.noReboot', 'Reboot it afterwards (not offered: its disk asks for a passphrase at boot)')
                : t('backups.restoreTo.reboot', 'Reboot it afterwards, for every service to take up its own identity')} />
            <FormControlLabel control={<Checkbox checked={shutdown} onChange={(e) => setShutdown(e.target.checked)} />}
              label={t('backups.restoreTo.shutdown', 'Shut {{host}} down once the other host has reported in', { host: fqdn })} />
            <FormControlLabel control={<Checkbox checked={unsigned} onChange={(e) => setUnsigned(e.target.checked)} />}
              label={t('backups.restoreTo.unsigned', 'Restore it even if the snapshot is not signed')} />
            <FormControlLabel control={<Checkbox checked={overwrite} onChange={(e) => setOverwrite(e.target.checked)} />}
              label={t('backups.restoreTo.overwrite', 'I understand that every file of the host restored onto is replaced')} />
          </Stack>
        )}
        {error && <Alert severity="error" sx={{ mt: 2 }}>{error}</Alert>}
        {done && <Alert severity="success" sx={{ mt: 2 }}>{done}</Alert>}
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose}>{done ? t('common.close', 'Close') : t('common.cancel', 'Cancel')}</Button>
        <Button variant="contained" color="warning" onClick={start} disabled={!ready}>
          {t('backups.restoreTo.start', 'Restore')}
        </Button>
      </DialogActions>
    </Dialog>
  );
};

/** "Restore to another host" on a host's backup card (Restore Files). */
export const RestoreToHostButton: React.FC<{ hostId: string; fqdn: string; onStarted?: () => void }> = (props) => {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button size="small" onClick={() => setOpen(true)}>{t('backups.restoreTo.button', 'Restore to another host')}</Button>
      {open && <RestoreToHostDialog {...props} onClose={() => setOpen(false)} />}
    </>
  );
};

export default RestoreToHostDialog;
