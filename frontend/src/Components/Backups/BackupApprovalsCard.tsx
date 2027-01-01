// Copyright (c) 2024-2027 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * Four-eyes approval (ROADMAP 27.2, Enterprise backup_ops_engine): the
 * settings (off by default) and the requests waiting for a second person --
 * restores, with the restore role, and fleet-wide commands (28.5), with the
 * role the command itself needs.  The requester can withdraw their own
 * request but never approve it.  Shown only where the engine is licensed.
 */

import React, { useCallback, useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';

import Alert from '@mui/material/Alert';
import Button from '@mui/material/Button';
import Chip from '@mui/material/Chip';
import FormControlLabel from '@mui/material/FormControlLabel';
import Stack from '@mui/material/Stack';
import Switch from '@mui/material/Switch';
import Table from '@mui/material/Table';
import TableBody from '@mui/material/TableBody';
import TableCell from '@mui/material/TableCell';
import TableHead from '@mui/material/TableHead';
import TableRow from '@mui/material/TableRow';
import Typography from '@mui/material/Typography';

import { useModuleLicensed } from '../../hooks/useModuleLicensed';
import {
  FourEyes, RestoreRequest, approveRestore, getFourEyes, rejectRestore, setFleetFourEyes, setFourEyes,
  withdrawRestore,
} from '../../Services/backupFourEyes';
import FleetFourEyesSetting, { fleetWhat } from './FleetFourEyesSetting';
import { apiDetail, formatTime } from './backupLabels';
import AttentionCard from './AttentionCard';
import { useFirstLoad } from './backupAttention';

export const requestStatusLabel = (t: TFunction, status: string): string => {
  const labels: Record<string, string> = {
    pending: t('backups.approvals.pending', 'Waiting for approval'),
    approved: t('backups.approvals.approved', 'Approved and sent'),
    rejected: t('backups.approvals.rejected', 'Rejected'),
    withdrawn: t('backups.approvals.withdrawn', 'Withdrawn'),
    expired: t('backups.approvals.expired', 'Expired'),
  };
  return labels[status] ?? status;
};

const BackupApprovalsCard: React.FC<{
  canManage: boolean; canRestore: boolean; onChanged?: () => void;
}> = ({ canManage, canRestore, onChanged }) => {
  const { t } = useTranslation();
  const licensed = useModuleLicensed('backup_ops_engine');
  const [data, setData] = useState<FourEyes | null>(null);
  const [error, setError] = useState<string | null>(null);
  const me = localStorage.getItem('userid') ?? '';
  const loaded = useFirstLoad('approvals', licensed);

  const load = useCallback(async () => {
    try {
      setData(await getFourEyes());
    } catch {
      setData(null);
    } finally {
      loaded();
    }
  }, [loaded]);
  useEffect(() => { if (licensed) void load(); }, [licensed, load]);

  const act = async (action: () => Promise<unknown>, failure: string) => {
    setError(null);
    try {
      await action();
      await load();
      onChanged?.();
    } catch (err) {
      setError(apiDetail(err, failure));
    }
  };

  if (!licensed || !data) return null;
  const shown = data.requests.filter((r) => r.status === 'pending' || data.enabled
    || (r.fleet && data.fleet?.enabled));
  // What a request restores: a fleet job's name, host count and paths, or one
  // host's paths and snapshot.
  const whatText = (r: RestoreRequest): string => {
    if (r.fleet) return fleetWhat(t, r);
    const where = r.target as { name?: string; fqdn?: string; mac?: string; source_action?: string } | null | undefined;
    let then = '';
    if (where?.source_action === 'wipe') {
      then = ' ' + t('backups.approvals.thenWipe', '(then the old host is wiped over PXE)');
    } else if (where?.source_action && where.source_action !== 'leave') {
      then = ' ' + t('backups.approvals.thenShutdown', '(then the old host is shut down)');
    }
    if (r.kind === 'gone_remove') {
      const gone = r.target as { fqdn?: string; path?: string } | null | undefined;
      return t('backups.approvals.goneWhat', 'Delete the only copy of the backups of {{host}} ({{path}})',
        { host: gone?.fqdn ?? '', path: gone?.path ?? '' });
    }
    if (r.kind === 'clone' || (r.kind === 'migrate' && !where?.mac)) {
      return t('backups.approvals.cloneWhat', 'A clone, {{name}}, on {{hypervisor}} from {{snapshot}}',
        { name: where?.name ?? '', hypervisor: where?.fqdn ?? '', snapshot: r.snapshot }) + then;
    }
    if (r.kind === 'restore_to') {
      return t('backups.approvals.restoreToWhat', 'The whole of {{snapshot}} over every file of {{target}}',
        { snapshot: r.snapshot, target: where?.fqdn ?? '' }) + then;
    }
    if (r.kind === 'rebuild' || r.kind === 'migrate') {
      return t('backups.approvals.rebuildWhat', '{{snapshot}} installed over PXE onto {{mac}} as {{name}}',
        { snapshot: r.snapshot, mac: where?.mac ?? '', name: where?.name ?? '' }) + then;
    }
    if (r.kind === 'fleet_rebuild') {
      return t('backups.approvals.fleetRebuildWhat', '"{{name}}": {{count}} hosts rebuilt over PXE', { name: r.name ?? '', count: r.hosts ?? 0 });
    }
    if (r.kind !== 'fleet_restore') {
      return t('backups.approvals.paths', '{{paths}} from {{snapshot}}', { paths: r.include.join(', '), snapshot: r.snapshot });
    }
    const what = t('backups.approvals.fleetWhat', '"{{name}}" over the files of {{count}} hosts', { name: r.name ?? '', count: r.hosts ?? 0 });
    return r.include.length ? what + ': ' + r.include.join(', ') : what;
  };
  // A removal names the gone host it removes, not the storage host it runs on.
  const hostCell = (r: RestoreRequest): string | null => {
    if (r.fleet && r.hosts === null) return t('backups.approvals.fleetHostsUnknown', 'Every host at a site (count not reported yet)');
    if (r.fleet) return t('backups.approvals.fleetHosts', '{{count}} hosts', { count: r.hosts ?? 0 });
    if (r.kind === 'fleet_restore' || r.kind === 'fleet_rebuild') return t('backups.approvals.fleet', 'Fleet restore');
    if (r.kind === 'gone_remove') return (r.target as { fqdn?: string } | null | undefined)?.fqdn ?? r.fqdn;
    return r.fqdn;
  };
  const approveLabel = (request: RestoreRequest): string => {
    if (request.fleet) return t('backups.approvals.approveSend', 'Approve and send');
    return request.kind === 'gone_remove'
      ? t('backups.approvals.approveRemove', 'Approve and remove')
      : t('backups.approvals.approve', 'Approve and restore');
  };
  const decide = (request: RestoreRequest) => {
    if (request.status !== 'pending') return null;
    if (request.requested_by === me) {
      return (
        <Button size="small" onClick={() => act(() => withdrawRestore(request.id),
          t('backups.approvals.withdrawFailed', 'The request could not be withdrawn.'))}>
          {t('backups.approvals.withdraw', 'Withdraw')}
        </Button>
      );
    }
    // A removal is approved by a backup manager, a fleet-wide command by
    // someone with its own role; everything else by a restorer.
    let mayApprove = request.can_approve;
    if (!request.fleet) mayApprove = request.kind === 'gone_remove' ? canManage : canRestore;
    if (!mayApprove) return null;
    return (
      <Stack direction="row" spacing={1}>
        <Button size="small" variant="contained" color="warning"
          onClick={() => act(() => approveRestore(request.id),
            t('backups.approvals.approveFailed', 'The restore could not be approved.'))}>
          {approveLabel(request)}
        </Button>
        <Button size="small" onClick={() => act(() => rejectRestore(request.id, null),
          t('backups.approvals.rejectFailed', 'The request could not be rejected.'))}>
          {t('backups.approvals.reject', 'Reject')}
        </Button>
      </Stack>
    );
  };

  const table = (rows: RestoreRequest[]) => (
    <Table size="small">
      <TableHead>
        <TableRow>
          <TableCell>{t('backups.approvals.host', 'Host')}</TableCell>
          <TableCell>{t('backups.approvals.what', 'What')}</TableCell>
          <TableCell>{t('backups.approvals.requested', 'Asked for by')}</TableCell>
          <TableCell>{t('backups.approvals.status', 'Status')}</TableCell>
          <TableCell />
        </TableRow>
      </TableHead>
      <TableBody>
        {rows.map((r) => (
          <TableRow key={r.id}>
            <TableCell>{hostCell(r)}</TableCell>
            <TableCell>
              {whatText(r)}
              {r.packages && <Chip size="small" sx={{ ml: 1 }} label={t('backups.approvals.packages', 'with packages')} />}
            </TableCell>
            <TableCell>{r.requested_by} ({formatTime(r.requested_at)})</TableCell>
            <TableCell>
              {requestStatusLabel(t, r.status)}
              {r.decided_by && r.status !== 'pending' ? ` (${r.decided_by})` : ''}
            </TableCell>
            <TableCell>{decide(r)}</TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
  // Waiting restores need someone: always in view.  The setting and the
  // decided ones fold away.
  const pending = shown.filter((r) => r.status === 'pending');
  const decided = shown.filter((r) => r.status !== 'pending');
  const summary = (data.enabled
    ? t('backups.approvals.summaryOn', 'A second approver is required for restores over a host\'s own files.')
    : t('backups.approvals.summaryOff', 'Restores do not need a second approver.'))
    + ' ' + (pending.length
      ? t('backups.approvals.summaryWaiting', '{{count}} waiting.', { count: pending.length })
      : t('backups.approvals.none', 'No restore is waiting.'));

  return (
    <div data-testid="backup-approvals">
      <AttentionCard id="approvals" title={t('backups.approvals.titleRequests', 'Requests awaiting approval')}
        summary={summary} flag={{ count: pending.length, severity: 'warning' }}
        attention={(
          <>
            {error && <Alert severity="error" sx={{ mb: 1 }}>{error}</Alert>}
            {pending.length > 0 && table(pending)}
          </>
        )}>
        <FormControlLabel
          control={<Switch checked={data.enabled} disabled={!canManage}
            onChange={(e) => act(() => setFourEyes(e.target.checked),
              t('backups.approvals.settingFailed', 'The setting could not be saved.'))} />}
          label={t('backups.approvals.setting', 'Restores over a host\'s own files need a second approver')} />
        <Typography variant="body2" sx={{ color: 'text.secondary', mb: 1 }}>
          {t('backups.approvals.help', 'A request no one approves within {{hours}} hours expires. Restores into staging and previews never wait.', { hours: data.ttl_hours })}
        </Typography>
        {data.fleet && (
          <FleetFourEyesSetting fleet={data.fleet}
            onSave={(on, hosts, window) => act(() => setFleetFourEyes(on, hosts, window),
              t('backups.approvals.settingFailed', 'The setting could not be saved.'))} />
        )}
        {data.fleet && (
          <Typography variant="body2" sx={{ color: 'text.secondary', mb: 1 }}>
            {data.fleet.enabled
              ? t('backups.approvals.fleetSummaryOn', 'A command aimed at more than {{count}} hosts at once waits for a second person with the role the command needs. One host is never held.', { count: data.fleet.hosts })
              : t('backups.approvals.fleetSummaryOff', 'Commands aimed at many hosts at once do not need a second approver.')}
            {data.fleet.enabled && ' ' + t('backups.approvals.fleetSummaryWindow', 'Commands sent to single hosts count too: once one person or API key has sent commands to more than {{count}} hosts within {{minutes}} minutes, the next ones wait as well.', { count: data.fleet.hosts, minutes: data.fleet.window ?? 10 })}
          </Typography>
        )}
        {decided.length > 0 && table(decided)}
      </AttentionCard>
    </div>
  );
};

export default BackupApprovalsCard;
