// Copyright (c) 2024-2027 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * Restore drills (ROADMAP 27.2, Enterprise): on a schedule, the host's
 * newest snapshot is cloned into a sandbox VM; once it boots and enrolls,
 * its agent runs the checks below; the verdict is the host's restore
 * evidence, and the VM is destroyed whatever it was.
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
import IconButton from '@mui/material/IconButton';
import MenuItem from '@mui/material/MenuItem';
import Stack from '@mui/material/Stack';
import TextField from '@mui/material/TextField';
import Typography from '@mui/material/Typography';
import DeleteIcon from '@mui/icons-material/Delete';

import { useModuleLicensed } from '../../hooks/useModuleLicensed';
import { DrillInfo, DrillProbe, getDrill, putDrill, runDrill } from '../../Services/backupRecovery';
import { apiDetail } from './backupLabels';
import { recoveryState } from './BackupRecoveriesCard';

const ProbeRow: React.FC<{ probe: DrillProbe; onChange: (p: DrillProbe) => void; onRemove: () => void }> = ({
  probe, onChange, onRemove,
}) => {
  const { t } = useTranslation();
  return (
    <Stack direction="row" spacing={1} sx={{ alignItems: 'center' }}>
      <TextField select size="small" value={probe.kind} sx={{ minWidth: 120 }}
        onChange={(e) => onChange({ kind: e.target.value as DrillProbe['kind'] })}>
        <MenuItem value="service">{t('backups.drill.service', 'Service')}</MenuItem>
        <MenuItem value="port">{t('backups.drill.port', 'Port')}</MenuItem>
        <MenuItem value="file">{t('backups.drill.file', 'File')}</MenuItem>
      </TextField>
      {probe.kind === 'service' && (
        <TextField size="small" label={t('backups.drill.unit', 'systemd unit')} value={probe.unit ?? ''}
          onChange={(e) => onChange({ ...probe, unit: e.target.value })} sx={{ flex: 1 }} />
      )}
      {probe.kind === 'port' && (
        <TextField size="small" type="number" label={t('backups.drill.portNumber', 'TCP port')}
          value={probe.port ?? ''} onChange={(e) => onChange({ ...probe, port: Number(e.target.value) })} sx={{ flex: 1 }} />
      )}
      {probe.kind === 'file' && (
        <>
          <TextField size="small" label={t('backups.drill.path', 'Path')} value={probe.path ?? ''}
            onChange={(e) => onChange({ ...probe, path: e.target.value })} sx={{ flex: 1 }} />
          <TextField size="small" label="SHA-256" value={probe.sha256 ?? ''}
            onChange={(e) => onChange({ ...probe, sha256: e.target.value.trim().toLowerCase() })} sx={{ flex: 1 }} />
        </>
      )}
      <IconButton size="small" aria-label={t('common.remove', 'Remove')} onClick={onRemove}><DeleteIcon /></IconButton>
    </Stack>
  );
};

// Each check row's own key: the list is edited in place, so an index would
// move a row's state onto its neighbor when one above it is removed.
interface ProbeEntry {
  uid: string;
  probe: DrillProbe;
}

let nextProbeUid = 0;
const probeEntry = (probe: DrillProbe): ProbeEntry => {
  nextProbeUid += 1;
  return { uid: `probe-${nextProbeUid}`, probe };
};

const RestoreDrillDialog: React.FC<{ hostId: string; fqdn: string; onClose: () => void }> = ({ hostId, fqdn, onClose }) => {
  const { t } = useTranslation();
  const [info, setInfo] = useState<DrillInfo | null>(null);
  const [enabled, setEnabled] = useState(true);
  const [days, setDays] = useState('30');
  const [hypervisor, setHypervisor] = useState('');
  // Empty: the hypervisor's isolated drill network (the default).
  const [network, setNetwork] = useState('');
  const [probes, setProbes] = useState<ProbeEntry[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);

  const load = React.useCallback(() => getDrill(hostId).then((found) => {
    setInfo(found);
    const drill = found.drill;
    setEnabled(drill?.enabled ?? true);
    setDays(String(drill?.interval_days ?? 30));
    setHypervisor(drill?.hypervisor_host_id ?? found.hypervisors[0]?.id ?? '');
    setNetwork(drill?.network ?? '');
    setProbes((drill?.probes ?? []).map(probeEntry));
  }).catch((err) => setError(apiDetail(err, t('backups.drill.loadFailed', 'The drill could not be loaded.')))), [hostId, t]);
  useEffect(() => { void load(); }, [load]);

  const save = async () => {
    setError(null);
    try {
      await putDrill(hostId, {
        enabled, interval_days: Number(days), hypervisor_host_id: hypervisor, network: network.trim() || null,
        probes: probes.map((entry) => entry.probe),
      });
      setNote(t('backups.drill.saved', 'Saved.'));
      await load();
    } catch (err) {
      setError(apiDetail(err, t('backups.drill.saveFailed', 'The drill could not be saved.')));
    }
  };
  const runNow = async () => {
    setError(null);
    try {
      await runDrill(hostId);
      setNote(t('backups.drill.started', 'A drill has started; follow it under Recoveries on the Backups page.'));
      await load();
    } catch (err) {
      setError(apiDetail(err, t('backups.drill.runFailed', 'The drill could not be started.')));
    }
  };
  return (
    <Dialog open onClose={onClose} fullWidth maxWidth="md">
      <DialogTitle>{t('backups.drill.title', 'Restore drills for {{host}}', { host: fqdn })}</DialogTitle>
      <DialogContent>
        <Typography variant="body2" sx={{ mb: 2 }}>
          {t('backups.drill.help', 'On this schedule the newest snapshot is cloned into a sandbox virtual machine with a name and identity of its own. Once it boots and enrolls, its agent runs the checks below; the result is this host\'s restore evidence, and the virtual machine is destroyed afterwards.')}
        </Typography>
        <Stack spacing={2}>
          <FormControlLabel control={<Checkbox checked={enabled} onChange={(e) => setEnabled(e.target.checked)} />}
            label={t('backups.drill.enabled', 'Run drills on a schedule')} />
          <Stack direction="row" spacing={2}>
            <TextField label={t('backups.drill.every', 'Every (days)')} type="number" value={days}
              onChange={(e) => setDays(e.target.value)} sx={{ width: 160 }} />
            <TextField select label={t('backups.clone.hypervisor', 'Hypervisor host (KVM)')} value={hypervisor}
              onChange={(e) => setHypervisor(e.target.value)} sx={{ flex: 1 }}>
              {(info?.hypervisors ?? []).map((h) => <MenuItem key={h.id} value={h.id}>{h.fqdn}</MenuItem>)}
            </TextField>
            <TextField label={t('backups.clone.network', 'Network')} value={network}
              onChange={(e) => setNetwork(e.target.value)} sx={{ flex: 1 }}
              placeholder={t('backups.drill.isolatedPlaceholder', 'Isolated drill network')} />
          </Stack>
          {network.trim()
            ? <Alert severity="warning">{t('backups.drill.notIsolated', 'This drill is not isolated: the copy joins {{network}}, where it can reach the services of the host it was copied from. Leave the network empty to use the isolated drill network.', { network: network.trim() })}</Alert>
            : <Typography variant="caption" sx={{
            color: "text.secondary"
          }}>{t('backups.drill.isolatedHelp', 'The copy runs on a network of its own that SysManage makes on the hypervisor host, fenced so it can reach only the storage host\'s restate-proxy, the package sources the copied host itself uses and SysManage, over IPv4 and IPv6: never the LAN or the live services of the host it was copied from. If the fence cannot be put up, the drill does not run.')}</Typography>}
          <Typography variant="subtitle2">{t('backups.drill.checks', 'Checks (booting and enrolling is always the first)')}</Typography>
          {probes.map((entry) => (
            <ProbeRow key={entry.uid} probe={entry.probe}
              onChange={(next) => setProbes(probes.map((q) => (q.uid === entry.uid ? { ...q, probe: next } : q)))}
              onRemove={() => setProbes(probes.filter((q) => q.uid !== entry.uid))} />
          ))}
          <Button size="small" sx={{ alignSelf: 'flex-start' }}
            onClick={() => setProbes([...probes, probeEntry({ kind: 'service', unit: '' })])}>
            {t('backups.drill.addCheck', 'Add a check')}
          </Button>
          {(info?.drills ?? []).map((d) => (
            <Typography key={d.id} variant="body2">
              {`${d.created_at?.slice(0, 16).replace('T', ' ') ?? ''} - ${recoveryState(t, d.state)}`}
              {d.result && ` - ${d.result.checks.filter((c) => c.passed).length}/${d.result.checks.length}`}
            </Typography>
          ))}
        </Stack>
        {error && <Alert severity="error" sx={{ mt: 2 }}>{error}</Alert>}
        {note && <Alert severity="success" sx={{ mt: 2 }}>{note}</Alert>}
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose}>{t('common.close', 'Close')}</Button>
        <Button onClick={runNow} disabled={!info?.drill}>{t('backups.drill.runNow', 'Run a drill now')}</Button>
        <Button variant="contained" onClick={save} disabled={!hypervisor}>{t('common.save', 'Save')}</Button>
      </DialogActions>
    </Dialog>
  );
};

/** "Restore drills" on a host's backup card (Enterprise). */
export const RestoreDrillButton: React.FC<{ hostId: string; fqdn: string }> = (props) => {
  const { t } = useTranslation();
  const ops = useModuleLicensed('backup_ops_engine');
  const virt = useModuleLicensed('virtualization_engine');
  const [open, setOpen] = useState(false);
  if (!ops || !virt) return null;
  return (
    <>
      <Button size="small" onClick={() => setOpen(true)}>{t('backups.drill.button', 'Restore drills')}</Button>
      {open && <RestoreDrillDialog {...props} onClose={() => setOpen(false)} />}
    </>
  );
};

export default RestoreDrillDialog;
