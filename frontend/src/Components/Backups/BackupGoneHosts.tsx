// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * Backups of hosts that are gone (ROADMAP 28.24, every edition): what is
 * still on storage although its host was deleted, has not been seen for
 * longer than the threshold, or was never known (found by a scan) -- with
 * its size, newest snapshot and off-site status, and Remove.  Settings: the
 * silence threshold and what a safe removal needs off-site.
 */

import React, { useCallback, useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import {
  Alert, Button, Dialog, DialogActions, DialogContent, DialogTitle, MenuItem, Stack, Table, TableBody,
  TableCell, TableHead, TableRow, TextField, Tooltip, Typography,
} from '@mui/material';

import {
  GoneEntry, GoneOverview, getGoneBackups, saveGoneSettings, scanTargetRepositories,
} from '../../Services/backupGone';
import AttentionCard from './AttentionCard';
import type { AttentionItem } from './AttentionCard';
import { useFirstLoad } from './backupAttention';
import { apiDetail, formatBytes, formatTime } from './backupLabels';
import GoneRemoveDialog, { offsiteText } from './GoneRemoveDialog';

const ON_STORAGE = new Set(['kept', 'awaiting_approval', 'confirming', 'removing', 'failed']);

export const whyText = (t: TFunction, e: GoneEntry): string => {
  switch (e.reason) {
    case 'silent':
      return e.last_seen
        ? t('backups.gone.why.silent', 'Not seen since {{date}}', { date: formatTime(e.last_seen) })
        : t('backups.gone.why.never', 'Never seen');
    case 'policy':
      return t('backups.gone.why.policy', 'Backup policy deleted {{date}}', { date: formatTime(e.since) });
    case 'found':
      return t('backups.gone.why.found', 'Found on storage, owned by no host');
    default:
      return t('backups.gone.why.deleted', 'Host deleted {{date}}', { date: formatTime(e.since) });
  }
};

/** Why a removal failed, in words where the storage host said why. */
export const failedText = (t: TFunction, message: string | null | undefined): string => {
  switch (message) {
    case 'busy':
      return t('backups.gone.status.busy', 'Not removed: a backup, restore or prune was using the repository. Try again.');
    case 'partly_removed':
      return t('backups.gone.status.partly', 'Partly removed: remove it again to finish.');
    case 'not_listed':
      return t('backups.gone.status.notListed', 'Not removed: the storage host did not find the repository.');
    default:
      return t('backups.gone.status.failed', 'Removal failed: {{message}}', { message: message ?? '' });
  }
};

export const statusText = (t: TFunction, e: GoneEntry): string => {
  switch (e.status) {
    case 'awaiting_approval':
      return t('backups.gone.status.awaiting', 'Waiting for a second approver');
    case 'confirming':
      return t('backups.gone.status.confirming', 'Looking up the repository');
    case 'removing':
      return t('backups.gone.status.removing', 'Being removed by the storage host');
    case 'removed':
      return t('backups.gone.status.removed', 'Removed {{date}}', { date: formatTime(e.removal?.finished_at) });
    case 'failed':
      return failedText(t, e.removal?.message);
    case 'absent':
      return t('backups.gone.status.absent', 'No longer on storage');
    default:
      if (e.allowed.blocked === 'held') return t('backups.gone.status.held', 'On legal hold');
      return t('backups.gone.status.kept', 'On storage');
  }
};

const needsText = (t: TFunction, data: GoneOverview): string =>
  data.needs.restate && data.needs.agent
    ? t('backups.gone.needsVersions', 'The storage host needs restate {{restate}} and SysManage agent {{agent}} or later to do this.',
      { restate: data.needs.restate, agent: data.needs.agent })
    : t('backups.gone.needsNewer', 'The storage host needs a newer restate and SysManage agent to do this.');

const SettingsDialog: React.FC<{ data: GoneOverview; onClose: () => void; onSaved: () => void }> = ({
  data, onClose, onSaved,
}) => {
  const { t } = useTranslation();
  const [days, setDays] = useState(String(data.threshold_days));
  const [expiry, setExpiry] = useState(String(data.expiry_days));
  const [rule, setRule] = useState<'all' | 'newest'>(data.safe_rule);
  const [error, setError] = useState<string | null>(null);
  const value = Number(days);
  const expiryValue = Number(expiry);
  const inRange = (n: number) => Number.isInteger(n) && n >= 1 && n <= 3650;
  const valid = inRange(value) && inRange(expiryValue);
  const save = async () => {
    try {
      await saveGoneSettings(value, rule, expiryValue);
      onSaved();
    } catch (err) {
      setError(apiDetail(err, t('backups.gone.settingsFailed', 'The settings could not be saved.')));
    }
  };
  return (
    <Dialog open onClose={onClose} fullWidth maxWidth="xs">
      <DialogTitle>{t('backups.gone.settingsTitle', 'Backups of hosts that are gone')}</DialogTitle>
      <DialogContent>
        <Stack spacing={2} sx={{ mt: 1 }}>
          <TextField type="number" label={t('backups.gone.thresholdLabel', 'Days without a word from a host')}
            value={days} onChange={(e) => setDays(e.target.value)} error={!inRange(value)}
            slotProps={{ htmlInput: { min: 1, max: 3650 } }} />
          <TextField type="number" label={t('backups.gone.expiryLabel', 'Days of warning before a cloud copy expires')}
            value={expiry} onChange={(e) => setExpiry(e.target.value)} error={!inRange(expiryValue)}
            slotProps={{ htmlInput: { min: 1, max: 3650, 'data-testid': 'gone-expiry-days' } }} />
          <TextField select label={t('backups.gone.ruleLabel', 'A safe removal needs off-site')} value={rule}
            onChange={(e) => setRule(e.target.value as 'all' | 'newest')}>
            <MenuItem value="all">{t('backups.gone.ruleAll', 'Every snapshot')}</MenuItem>
            <MenuItem value="newest">{t('backups.gone.ruleNewest', 'The newest snapshot')}</MenuItem>
          </TextField>
          {error && <Alert severity="error">{error}</Alert>}
        </Stack>
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose}>{t('common.cancel', 'Cancel')}</Button>
        <Button variant="contained" onClick={save} disabled={!valid}>{t('common.save', 'Save')}</Button>
      </DialogActions>
    </Dialog>
  );
};

const BackupGoneHosts: React.FC<{ canManage: boolean; refreshKey?: number }> = ({ canManage, refreshKey }) => {
  const { t } = useTranslation();
  const [data, setData] = useState<GoneOverview | null>(null);
  const [removing, setRemoving] = useState<GoneEntry | null>(null);
  const [settings, setSettings] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const loaded = useFirstLoad('gone-hosts', true);

  const load = useCallback(async () => {
    try {
      setData(await getGoneBackups());
    } catch {
      setData(null);
    } finally {
      loaded();
    }
  }, [loaded]);
  useEffect(() => { void load(); }, [load, refreshKey]);

  if (!data) return null;
  const all = [...data.silent, ...data.repositories];
  const shown = all.filter((e) => ON_STORAGE.has(e.status));
  const done = all.filter((e) => !ON_STORAGE.has(e.status));
  const cannotScan = data.targets.some((target) => !target.abilities.list);
  const partial = data.targets.filter((target) => target.scan?.status === 'ok' && target.scan.partial);
  if (shown.length === 0 && done.length === 0 && !canManage) return null;

  const scan = async (targetId: string) => {
    setError(null);
    try {
      await scanTargetRepositories(targetId);
      setMessage(t('backups.gone.scanSent', 'The storage host has been asked to list its repositories.'));
      await load();
    } catch (err) {
      setError(apiDetail(err, t('backups.gone.scanFailed', 'The storage could not be scanned.')));
    }
  };

  const items: AttentionItem[] = [];
  if (shown.length > 0) {
    items.push({
      key: 'gone', severity: 'warning',
      text: t('backups.gone.attention', 'Hosts that are gone with backups still on storage: {{n}}', { n: shown.length }),
    });
  }
  partial.forEach((target) => items.push({
    key: `partial-${target.id}`, severity: 'warning',
    text: t('backups.gone.scanPartial', 'The last scan of {{target}} could not read some directories, so its list may be incomplete.',
      { target: target.name }),
  }));
  if (message) items.push({ key: 'message', severity: 'info', text: message });
  if (error) items.push({ key: 'error', severity: 'error', text: error });

  const actionFor = (e: GoneEntry) => {
    if (!canManage || (e.status !== 'kept' && e.status !== 'failed')) return null;
    if (!e.allowed.anyway) {
      return (
        <Tooltip title={e.allowed.blocked === 'needs_agent' ? needsText(t, data) : ''}>
          <span><Button size="small" disabled>{t('backups.gone.remove', 'Remove')}</Button></span>
        </Tooltip>
      );
    }
    return (
      <Button size="small" color={e.allowed.safe ? 'primary' : 'error'} onClick={() => setRemoving(e)}>
        {e.allowed.safe ? t('backups.gone.remove', 'Remove') : t('backups.gone.removeAnywayButton', 'Remove anyway')}
      </Button>
    );
  };

  const table = (rows: GoneEntry[]) => (
    <Table size="small" data-testid="gone-table">
      <TableHead>
        <TableRow>
          <TableCell>{t('backups.gone.host', 'Host')}</TableCell>
          <TableCell>{t('backups.gone.reasonColumn', 'Reason')}</TableCell>
          <TableCell>{t('backups.gone.size', 'Size')}</TableCell>
          <TableCell>{t('backups.gone.newest', 'Newest snapshot')}</TableCell>
          <TableCell>{t('backups.gone.offsiteColumn', 'Off-site copy')}</TableCell>
          <TableCell>{t('backups.gone.statusColumn', 'Status')}</TableCell>
          <TableCell />
        </TableRow>
      </TableHead>
      <TableBody>
        {rows.map((e) => (
          <TableRow key={`${e.kind}-${e.id}`}>
            <TableCell>
              {e.fqdn ?? e.repo_dir}
              {e.target && (
                <Typography variant="caption" sx={{ display: 'block', color: 'text.secondary' }}>
                  {e.copy_of ? t('backups.gone.copyOn', 'Off-site copy on {{target}}', { target: e.target }) : e.target}
                </Typography>
              )}
            </TableCell>
            <TableCell>{whyText(t, e)}</TableCell>
            <TableCell>{formatBytes(e.bytes)}</TableCell>
            <TableCell>{formatTime(e.newest_at)}</TableCell>
            <TableCell>{offsiteText(t, e.offsite)}</TableCell>
            <TableCell>{statusText(t, e)}</TableCell>
            <TableCell>{actionFor(e)}</TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );

  const actions = canManage ? (
    <>
      {data.targets.map((target) => (
        <Tooltip key={target.id} title={target.abilities.list ? '' : needsText(t, data)}>
          <span>
            <Button size="small" disabled={!target.abilities.list || target.scan?.status === 'queued'}
              onClick={() => scan(target.id)}>
              {data.targets.length > 1
                ? t('backups.gone.scanNamed', 'Scan {{target}}', { target: target.name })
                : t('backups.gone.scan', 'Scan storage')}
            </Button>
          </span>
        </Tooltip>
      ))}
      <Button size="small" onClick={() => setSettings(true)}>{t('backups.gone.settings', 'Settings')}</Button>
    </>
  ) : undefined;

  return (
    <div data-testid="backup-gone-hosts">
      <AttentionCard id="gone-hosts" title={t('backups.gone.title', 'Backups of hosts that are gone')}
        actions={actions} items={items}
        summary={shown.length > 0
          ? t('backups.gone.summary', 'Hosts deleted, or not seen for more than {{days}} days, whose backups are still on storage.', { days: data.threshold_days })
          : t('backups.gone.summaryNone', 'No backups are left on storage by hosts that are gone.')}
        attention={shown.length > 0 ? table(shown) : undefined}>
        {cannotScan && (
          <Typography variant="body2" sx={{ mb: 1 }}>
            {t('backups.gone.scanHelp', 'A scan finds repositories left by hosts deleted before SysManage kept their record.')}{' '}
            {needsText(t, data)}
          </Typography>
        )}
        {done.length > 0 && table(done)}
      </AttentionCard>
      {removing && (
        <GoneRemoveDialog entry={removing} fourEyes={data.four_eyes} onClose={() => setRemoving(null)}
          onDone={(text) => { setRemoving(null); setMessage(text); void load(); }} />
      )}
      {settings && (
        <SettingsDialog data={data} onClose={() => setSettings(false)}
          onSaved={() => { setSettings(false); void load(); }} />
      )}
    </div>
  );
};

export default BackupGoneHosts;
