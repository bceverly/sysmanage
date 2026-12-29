// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * Clone to a virtual machine (ROADMAP 27.2, Enterprise): one of a host's
 * snapshots becomes a NEW host on a KVM hypervisor host.  The storage host
 * writes an installer seed that reads the snapshot through restate-proxy; the
 * VM is installed from it with an identity of its own (host name, machine-id,
 * SSH host keys) and enrolls as a new host.  The source is never touched.
 * Held for a second approver when four-eyes approval is on.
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
import { CloneOptions, cloneToVm, getCloneOptions } from '../../Services/backupClone';
import { apiDetail } from './backupLabels';
import { isHostLabel } from './hostIdentity';
import KeepNetworkField from './KeepNetworkField';
import SourceActionFields, { SourceAction } from './SourceActionFields';

const optionalNumber = (text: string): number | null => (text.trim() ? Number(text) : null);

/** "Clone to a virtual machine" on a host's backup card. */
export const CloneToVmButton: React.FC<{ hostId: string; fqdn: string; onStarted?: () => void }> = ({
  hostId, fqdn, onStarted,
}) => {
  const { t } = useTranslation();
  const licensed = useModuleLicensed('backup_ops_engine');
  const [open, setOpen] = useState(false);
  const [options, setOptions] = useState<CloneOptions | null>(null);
  const [snapshot, setSnapshot] = useState('');
  const [hypervisor, setHypervisor] = useState('');
  const [name, setName] = useState('');
  const [memory, setMemory] = useState('');
  const [vcpus, setVcpus] = useState('');
  const [network, setNetwork] = useState('default');
  const [after, setAfter] = useState<SourceAction>({ action: 'leave', wipeSourceId: '' });
  const [fresh, setFresh] = useState(false);
  // A new machine: the network its installer gives it, unless chosen.
  const [keepNetwork, setKeepNetwork] = useState(true);
  // Like a restore, a snapshot that is not signed is cloned only when asked.
  const [unsigned, setUnsigned] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setError(null);
    setDone(null);
    getCloneOptions(hostId).then((found) => {
      setOptions(found);
      setSnapshot(found.snapshots?.[0] ?? '');
      setHypervisor(found.hypervisors?.[0]?.id ?? '');
      setName(found.defaults?.name ?? '');
      setNetwork(found.defaults?.network ?? 'default');
    }).catch((err) => {
      setOptions(null);
      setError(apiDetail(err, t('backups.clone.loadFailed', 'What can be cloned could not be loaded.')));
    });
  }, [open, hostId, t]);

  if (!licensed) return null;
  const start = async () => {
    setError(null);
    try {
      const answer = await cloneToVm(hostId, {
        snapshot, hypervisor_host_id: hypervisor, name: name.trim(), network: network.trim() || null,
        memory_mib: optionalNumber(memory), vcpus: optionalNumber(vcpus),
        source_action: after.action, wipe_source_id: after.wipeSourceId || null, fresh_capture: fresh,
        keep_network: keepNetwork, acknowledge_unsigned: unsigned,
      });
      setDone(answer.status === 'awaiting_approval'
        ? t('backups.clone.held', 'The clone waits for a second person with the Restore Files role to approve it.')
        : t('backups.clone.started', 'The storage host is writing the installer seed. {{name}} then installs on the hypervisor host and enrolls as a new host; follow it under that host\'s virtual machines.', { name: name.trim() }));
      onStarted?.();
    } catch (err) {
      setError(apiDetail(err, t('backups.clone.failed', 'The clone could not be started.')));
    }
  };
  const nameOk = isHostLabel(name.trim());
  const ready = !!options?.available && !!snapshot && !!hypervisor && nameOk && !done
    && (after.action !== 'wipe' || !!after.wipeSourceId);
  return (
    <>
      <Button size="small" onClick={() => setOpen(true)}>{t('backups.clone.button', 'Clone to a virtual machine')}</Button>
      {open && (
        <Dialog open onClose={() => setOpen(false)} fullWidth maxWidth="sm">
          <DialogTitle>{t('backups.clone.title', 'Clone {{host}} to a virtual machine', { host: fqdn })}</DialogTitle>
          <DialogContent>
            <Typography variant="body2" sx={{ mb: 2 }}>
              {t('backups.clone.help', 'The snapshot is installed into a new virtual machine with a name, machine-id and SSH host keys of its own, and it enrolls as a new host. The host it was taken from is not touched.')}
            </Typography>
            {options && !options.available && (
              <Alert severity="info" sx={{ mb: 2 }}>{options.refusal_text ?? options.refusal}</Alert>
            )}
            {options?.available && (
              <Stack spacing={2}>
                <TextField select label={t('backups.clone.snapshot', 'Snapshot')} value={snapshot}
                  onChange={(e) => setSnapshot(e.target.value)}>
                  {(options.snapshots ?? []).map((s) => <MenuItem key={s} value={s}>{s}</MenuItem>)}
                </TextField>
                <TextField select label={t('backups.clone.hypervisor', 'Hypervisor host (KVM)')} value={hypervisor}
                  onChange={(e) => setHypervisor(e.target.value)}
                  helperText={(options.hypervisors ?? []).length === 0
                    ? t('backups.clone.noHypervisor', 'No host has reported that it can run KVM virtual machines.')
                    : undefined}>
                  {(options.hypervisors ?? []).map((h) => <MenuItem key={h.id} value={h.id}>{h.fqdn}</MenuItem>)}
                </TextField>
                <TextField label={t('backups.clone.name', 'Name of the new host')} value={name}
                  onChange={(e) => setName(e.target.value)} error={!!name && !nameOk}
                  helperText={t('backups.clone.nameHelp', 'Lowercase letters, digits and hyphens.')}
                  slotProps={{ htmlInput: { maxLength: 63 } }} />
                <Stack direction="row" spacing={2}>
                  <TextField label={t('backups.clone.memory', 'Memory (MiB)')} value={memory} type="number"
                    onChange={(e) => setMemory(e.target.value)} sx={{ flex: 1 }} />
                  <TextField label={t('backups.clone.vcpus', 'vCPUs')} value={vcpus} type="number"
                    onChange={(e) => setVcpus(e.target.value)} sx={{ flex: 1 }} />
                </Stack>
                <Typography variant="caption" sx={{ color: 'text.secondary' }}>
                  {t('backups.clone.sizeHelp', 'Leave memory and vCPUs empty for the snapshot\'s own share: at most 8 GiB and 4 vCPUs, never more than the host had. The disks are sized from what the snapshot holds.')}
                  {' '}
                  {t('backups.clone.hypervisorCap', 'Whatever is asked, the copy gets at most half the hypervisor host\'s memory and no more vCPUs than it has.')}
                </Typography>
                <TextField label={t('backups.clone.network', 'Network')} value={network}
                  onChange={(e) => setNetwork(e.target.value)}
                  helperText={t('backups.clone.networkHelp', 'A libvirt network on the hypervisor host, or bridge:NAME. The new host must reach the storage host and SysManage from it.')} />
                <KeepNetworkField checked={keepNetwork} onChange={setKeepNetwork} installed />
                <FormControlLabel control={<Checkbox checked={fresh} onChange={(e) => setFresh(e.target.checked)} />}
                  label={t('backups.clone.fresh', 'Migrate: take a fresh backup of {{host}} first and clone that', { host: fqdn })} />
                <FormControlLabel control={<Checkbox checked={unsigned} onChange={(e) => setUnsigned(e.target.checked)} />}
                  label={t('backups.clone.unsigned', 'Clone it even if the snapshot is not signed')} />
                <SourceActionFields hostId={hostId} fqdn={fqdn} value={after} onChange={setAfter} />
              </Stack>
            )}
            {error && <Alert severity="error" sx={{ mt: 2 }}>{error}</Alert>}
            {done && <Alert severity="success" sx={{ mt: 2 }}>{done}</Alert>}
          </DialogContent>
          <DialogActions>
            <Button onClick={() => setOpen(false)}>{done ? t('common.close', 'Close') : t('common.cancel', 'Cancel')}</Button>
            <Button variant="contained" onClick={start} disabled={!ready}>
              {t('backups.clone.start', 'Clone')}
            </Button>
          </DialogActions>
        </Dialog>
      )}
    </>
  );
};

export default CloneToVmButton;
