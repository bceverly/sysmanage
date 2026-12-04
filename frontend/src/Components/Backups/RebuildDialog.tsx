// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * Rebuild over PXE (ROADMAP 27.2, Enterprise): a host's snapshot installed
 * onto a machine that boots from the network -- the host itself on new or
 * repaired hardware (it takes over its own record), or a migration to new
 * hardware with a name of its own, picked from the machines waiting in the
 * discovery list.  Held for a second approver when four-eyes approval is on.
 */

import React, { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';

import Alert from '@mui/material/Alert';
import Button from '@mui/material/Button';
import Dialog from '@mui/material/Dialog';
import DialogActions from '@mui/material/DialogActions';
import DialogContent from '@mui/material/DialogContent';
import DialogTitle from '@mui/material/DialogTitle';
import MenuItem from '@mui/material/MenuItem';
import Stack from '@mui/material/Stack';
import TextField from '@mui/material/TextField';
import Typography from '@mui/material/Typography';

import { useModuleLicensed } from '../../hooks/useModuleLicensed';
import { getRebuildOptions, rebuildHost, RebuildOptions } from '../../Services/backupRecovery';
import { apiDetail } from './backupLabels';
import KeepNetworkField from './KeepNetworkField';
import RecoverySheet, { sheetColumn } from './RecoverySheet';
import SourceActionFields, { SourceAction } from './SourceActionFields';

const MAC = /^[0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5}$/;
const NAME = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/;

const RebuildDialog: React.FC<{ hostId: string; fqdn: string; onClose: () => void; onStarted?: () => void }> = ({
  hostId, fqdn, onClose, onStarted,
}) => {
  const { t } = useTranslation();
  const [options, setOptions] = useState<RebuildOptions | null>(null);
  const [identity, setIdentity] = useState<'keep' | 'new'>('keep');
  const [snapshot, setSnapshot] = useState('');
  const [source, setSource] = useState('');
  const [mac, setMac] = useState('');
  const [name, setName] = useState('');
  const [after, setAfter] = useState<SourceAction>({ action: 'leave', wipeSourceId: '' });
  // Unless the operator chose: the snapshot's own network for the host
  // rebuilt as itself onto its own machine, the installer's anywhere else.
  const [keepChoice, setKeepChoice] = useState<boolean | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);

  useEffect(() => {
    getRebuildOptions(hostId).then((found) => {
      setOptions(found);
      setSnapshot(found.snapshots?.[0] ?? '');
      setSource(found.install_sources?.[0]?.id ?? '');
      setMac(found.own_mac ?? '');
      setIdentity(found.alive ? 'new' : 'keep');
      setName(`${fqdn.split('.')[0].toLowerCase().replace(/[^a-z0-9-]+/g, '-')}-new`);
    }).catch((err) => setError(apiDetail(err, t('backups.rebuild.loadFailed', 'What can be rebuilt could not be loaded.'))));
  }, [hostId, fqdn, t]);

  const machine = options?.machines?.find((m) => m.mac === mac.toLowerCase());
  const ownMachine = !!options?.own_mac && mac.toLowerCase() === options.own_mac.toLowerCase();
  const keepNetwork = keepChoice ?? !(identity === 'keep' && ownMachine);
  const start = async () => {
    setError(null);
    try {
      const answer = await rebuildHost(hostId, {
        snapshot, install_source_id: source, mac: mac.toLowerCase(), identity,
        name: identity === 'new' ? name : null, source_action: identity === 'new' ? after.action : 'leave',
        wipe_source_id: after.wipeSourceId || null, keep_network: keepNetwork,
      });
      setDone(answer.status === 'awaiting_approval'
        ? t('backups.rebuild.held', 'The rebuild waits for a second person with the Restore Files role to approve it.')
        : t('backups.rebuild.started', 'The storage host is writing the installer seed. Then boot {{mac}} from the network; follow it under Recoveries on the Backups page.', { mac }));
      onStarted?.();
    } catch (err) {
      setError(apiDetail(err, t('backups.rebuild.failed', 'The rebuild could not be started.')));
    }
  };
  const ready = !!options?.available && !!snapshot && !!source && MAC.test(mac) && !done
    && (identity === 'keep' || NAME.test(name)) && (after.action !== 'wipe' || !!after.wipeSourceId);
  return (
    <Dialog open onClose={onClose} fullWidth maxWidth="md">
      <DialogTitle>{t('backups.rebuild.title', 'Rebuild {{host}} over PXE', { host: fqdn })}</DialogTitle>
      <DialogContent>
        <Typography variant="body2" sx={{ mb: 2 }}>
          {t('backups.rebuild.help', 'The snapshot is installed onto a machine that boots from the network: the storage host writes an installer seed that reads the snapshot through restate-proxy, and SysManage serves it to that one machine by its MAC address. Ubuntu hosts only for now.')}
        </Typography>
        {options && !options.available && (
          <Alert severity="info" sx={{ mb: 2 }}>{options.refusal_text ?? options.refusal}</Alert>
        )}
        {options?.available && (
          <Stack spacing={2}>
            <TextField select label={t('backups.rebuild.identity', 'Rebuild as')} value={identity}
              onChange={(e) => setIdentity(e.target.value as 'keep' | 'new')}
              helperText={identity === 'keep'
                ? t('backups.rebuild.keepHelp', '{{host}} itself, with its own identity: it takes over its own record when it first starts. Not while it still reports in, unless it is rebuilt onto its own machine.', { host: fqdn })
                : t('backups.rebuild.newHelp', 'A new host with a name of its own (a migration to new hardware); {{host}} is untouched until it has reported in.', { host: fqdn })}>
              <MenuItem value="keep">{t('backups.rebuild.keep', 'This host, on new or repaired hardware')}</MenuItem>
              <MenuItem value="new">{t('backups.rebuild.new', 'A new host: migrate to new hardware')}</MenuItem>
            </TextField>
            <TextField select label={t('backups.clone.snapshot', 'Snapshot')} value={snapshot}
              onChange={(e) => setSnapshot(e.target.value)}>
              {(options.snapshots ?? []).map((s) => <MenuItem key={s} value={s}>{s}</MenuItem>)}
            </TextField>
            <TextField select label={t('backups.rebuild.machine', 'Machine')} value={mac}
              onChange={(e) => setMac(e.target.value)}>
              {options.own_mac && (
                <MenuItem value={options.own_mac}>{t('backups.rebuild.ownMachine', 'Its own machine ({{mac}})', { mac: options.own_mac })}</MenuItem>
              )}
              {(options.machines ?? []).map((m) => (
                <MenuItem key={m.mac} value={m.mac}>{[m.mac, m.product, m.hostname].filter(Boolean).join(' - ')}</MenuItem>
              ))}
            </TextField>
            <TextField label={t('backups.rebuild.mac', 'Or its MAC address')} value={mac}
              onChange={(e) => setMac(e.target.value.trim())} error={!!mac && !MAC.test(mac)} />
            {options.source && (
              <RecoverySheet source={sheetColumn(fqdn, options.source)}
                onto={machine ? { title: machine.mac, cpus: machine.cpus, memory_mib: machine.memory_mib,
                  disks: machine.disk_bytes ? `${Math.round(machine.disk_bytes / 2 ** 30)} GiB` : undefined } : null} />
            )}
            <TextField select label={t('backups.rebuild.installSource', 'Installer the machine boots')} value={source}
              onChange={(e) => setSource(e.target.value)}
              helperText={(options.install_sources ?? []).length === 0
                ? t('backups.rebuild.noSource', 'Add an enabled Ubuntu autoinstall install source under Provisioning first.')
                : t('backups.rebuild.sourceHelp', 'The Ubuntu Server release the snapshot was taken on.')}>
              {(options.install_sources ?? []).map((s) => <MenuItem key={s.id} value={s.id}>{s.name}</MenuItem>)}
            </TextField>
            <KeepNetworkField checked={keepNetwork} onChange={setKeepChoice} installed />
            {identity === 'new' && (
              <>
                <TextField label={t('backups.clone.name', 'Name of the new host')} value={name}
                  onChange={(e) => setName(e.target.value)} error={!!name && !NAME.test(name)}
                  helperText={t('backups.clone.nameHelp', 'Lowercase letters, digits and hyphens.')} />
                <SourceActionFields hostId={hostId} fqdn={fqdn} value={after} onChange={setAfter} />
              </>
            )}
          </Stack>
        )}
        {error && <Alert severity="error" sx={{ mt: 2 }}>{error}</Alert>}
        {done && <Alert severity="success" sx={{ mt: 2 }}>{done}</Alert>}
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose}>{done ? t('common.close', 'Close') : t('common.cancel', 'Cancel')}</Button>
        <Button variant="contained" color="warning" onClick={start} disabled={!ready}>
          {t('backups.rebuild.start', 'Rebuild')}
        </Button>
      </DialogActions>
    </Dialog>
  );
};

/** "Rebuild over PXE" on a host's backup card (Enterprise, Restore Files). */
export const RebuildButton: React.FC<{ hostId: string; fqdn: string; onStarted?: () => void }> = (props) => {
  const { t } = useTranslation();
  const ops = useModuleLicensed('backup_ops_engine');
  const pxe = useModuleLicensed('provisioning_engine');
  const [open, setOpen] = useState(false);
  if (!ops || !pxe) return null;
  return (
    <>
      <Button size="small" onClick={() => setOpen(true)}>{t('backups.rebuild.button', 'Rebuild over PXE')}</Button>
      {open && <RebuildDialog {...props} onClose={() => setOpen(false)} />}
    </>
  );
};

export default RebuildDialog;
