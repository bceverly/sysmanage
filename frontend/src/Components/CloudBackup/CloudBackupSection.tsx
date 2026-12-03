// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Cloud backup on the Backups page (ROADMAP 24.12, Community): iCloud Photos
// downloaded to the backup storage by the target's storage host.  Enable it
// once, then add accounts, sign each in (Connect, then the two-factor code)
// and let the schedule run.  Hidden on an air-gapped server.  Since 27.5 each
// account also brings home iCloud Drive, Contacts, Calendars and Notes, each
// turned on on its own (CloudKindsPanel).

import React, { useCallback, useEffect, useState } from 'react';
import {
    Button, Chip, Dialog, DialogActions, DialogContent, DialogContentText, DialogTitle,
    Stack, Table, TableBody, TableCell, TableHead, TableRow, Typography,
} from '@mui/material';
import { useTranslation } from 'react-i18next';
import {
    connectCloudAccount, deleteCloudAccount, getCloudOverview, listCloudLibraries, runCloudAccountNow,
} from '../../Services/cloudBackup';
import type { CloudAccount, CloudOverview } from '../../Services/cloudBackup';
import { hasPermission, SecurityRoles } from '../../Services/permissions';
import { useVisiblePolling } from '../../hooks/useVisiblePolling';
import { apiDetail, formatBytes, formatTime } from '../Backups/backupLabels';
import AttentionCard from '../Backups/AttentionCard';
import CloudAccountDialog from './CloudAccountDialog';
import CloudCodeDialog from './CloudCodeDialog';
import CloudEnablePanel from './CloudEnablePanel';
import CloudKindsPanel from './CloudKindsPanel';
import { accountStatusColor, accountStatusLabel, actionLabel, reasonText } from './cloudBackupLabels';

const photosBusy = (account: CloudAccount): boolean =>
    account.status === 'running' || account.status === 'waiting_code';

const TROUBLE = new Set(['needs_sign_in', 'failed', 'waiting_code']);

/** The account, or one of its kinds, needs someone: a sign-in, a code, a
 * failure, or a sign-in about to end. */
const needsLook = (account: CloudAccount): boolean =>
    TROUBLE.has(account.status)
    || Boolean(account.session_expiring)
    || Object.values(account.kinds ?? {}).some(kind => !!kind && TROUBLE.has(kind.status));

// Anything of the account's running: the page then refreshes faster.
const busyStatus = (account: CloudAccount): boolean =>
    photosBusy(account)
    || Object.values(account.kinds ?? {}).some(kind => kind?.status === 'running' || kind?.status === 'waiting_code');

const CloudBackupSection: React.FC<{ onError: (message: string) => void }> = ({ onError }) => {
    const { t } = useTranslation();
    const [data, setData] = useState<CloudOverview | null>(null);
    const [canManage, setCanManage] = useState(false);
    const [editing, setEditing] = useState<CloudAccount | null | undefined>(undefined);
    const [codeFor, setCodeFor] = useState<CloudAccount | null>(null);
    const [deleting, setDeleting] = useState<CloudAccount | null>(null);

    const load = useCallback(async () => {
        try {
            setData(await getCloudOverview());
        } catch {
            setData(null);
        }
    }, []);
    useEffect(() => {
        void load();
        hasPermission(SecurityRoles.MANAGE_CLOUD_BACKUPS).then(setCanManage).catch(() => undefined);
    }, [load]);
    const active = Boolean(data?.enable?.status === 'running' || data?.accounts?.some(busyStatus));
    useVisiblePolling(load, active ? 4000 : 20000, true);

    if (!data?.available) return null;  // an air-gapped server: no internet, no iCloud

    const act = async (job: () => Promise<unknown>, failed: string) => {
        try {
            await job();
            await load();
        } catch (err) {
            onError(apiDetail(err, failed));
        }
    };
    const remove = async () => {
        if (!deleting) return;
        const account = deleting;
        setDeleting(null);
        await act(() => deleteCloudAccount(account.id), t('cloudBackup.account.deleteFailed', 'The account could not be deleted.'));
    };
    const host = data.storage_host?.fqdn ?? '';

    const table = (accounts: CloudAccount[]) => (
        <Table size="small">
            <TableHead>
                <TableRow>
                    <TableCell>{t('cloudBackup.table.account', 'Account')}</TableCell>
                    <TableCell>{t('cloudBackup.table.status', 'Status')}</TableCell>
                    <TableCell>{t('cloudBackup.table.lastGood', 'Last download')}</TableCell>
                    <TableCell>{t('cloudBackup.table.stored', 'Stored')}</TableCell>
                    <TableCell>{t('cloudBackup.table.signIn', 'Sign-in ends')}</TableCell>
                    <TableCell align="right">{t('cloudBackup.table.actions', 'Actions')}</TableCell>
                </TableRow>
            </TableHead>
            <TableBody>
                {accounts.map(account => (
                    <React.Fragment key={account.id}>
                    <CloudAccountRow account={account} canManage={canManage}
                        onConnect={() => void act(() => connectCloudAccount(account.id),
                            t('cloudBackup.account.connectFailed', 'The sign-in could not be started.'))}
                        onRun={() => void act(() => runCloudAccountNow(account.id),
                            t('cloudBackup.account.runFailed', 'The download could not be started.'))}
                        onLibraries={() => void act(() => listCloudLibraries(account.id),
                            t('cloudBackup.account.librariesFailed', 'The libraries could not be listed.'))}
                        onCode={() => setCodeFor(account)} onEdit={() => setEditing(account)}
                        onDelete={() => setDeleting(account)} />
                    <TableRow>
                        <TableCell colSpan={6} sx={{ pt: 0 }}>
                            <CloudKindsPanel account={account} data={data} canManage={canManage}
                                act={act} onChanged={() => void load()} />
                        </TableCell>
                    </TableRow>
                    </React.Fragment>
                ))}
            </TableBody>
        </Table>
    );
    const ready = Boolean(data.target && data.storage_host);
    // Accounts that need someone (a sign-in, a code, a failure) stay in view;
    // the ones downloading as they should fold away.
    const trouble = data.accounts.filter(needsLook);
    const fine = data.accounts.filter(account => !needsLook(account));
    const newest = data.accounts.map(a => a.last_good_at).filter((w): w is string => !!w).sort().pop();
    let summary: string | undefined;
    if (ready && data.accounts.length > 0) {
        summary = t('cloudBackup.summary', '{{count}} iCloud accounts; newest download {{when}}.', {
            count: data.accounts.length, when: newest ? formatTime(newest) : t('cloudBackup.never', 'never') });
    } else if (ready && data.enabled) {
        summary = t('cloudBackup.noAccounts', 'No iCloud accounts yet.');
    }

    return (
        <>
        <AttentionCard id="cloud-backup" title={t('cloudBackup.title', 'Cloud backup')}
            actions={canManage && data.enabled ? (
                <Button size="small" variant="outlined" onClick={() => setEditing(null)} data-testid="cloud-add">
                    {t('cloudBackup.account.add', 'Add iCloud account')}
                </Button>
            ) : undefined}
            summary={summary}
            items={ready ? [] : [{ key: 'no-target', severity: 'info',
                text: t('cloudBackup.noTarget', 'iCloud Photos are downloaded by the backup storage host. Set up the backup target with a storage host first.') }]}
            flag={{ count: trouble.length, severity: 'warning' }}
            attention={ready && trouble.length > 0 ? table(trouble) : undefined}
            autoOpen={ready && !data.enabled}>
            {ready && (
                <>
                    <CloudEnablePanel data={data} canManage={canManage} onChanged={() => void load()} />
                    {fine.length > 0 && table(fine)}
                </>
            )}
        </AttentionCard>
            <CloudAccountDialog open={editing !== undefined} account={editing ?? null} storageHost={host}
                onClose={() => setEditing(undefined)} onSaved={() => { setEditing(undefined); void load(); }} />
            <CloudCodeDialog runId={codeFor?.current_run?.id ?? null} accountName={codeFor?.display_name ?? ''}
                onClose={() => setCodeFor(null)} onSent={() => { setCodeFor(null); void load(); }} />
            <Dialog open={deleting !== null} onClose={() => setDeleting(null)}>
                <DialogTitle>{t('cloudBackup.account.deleteTitle', 'Delete this iCloud account?')}</DialogTitle>
                <DialogContent>
                    <DialogContentText>
                        {t('cloudBackup.account.deleteHelp',
                            'SysManage forgets the password and the sign-in for {{account}}. The photos already downloaded stay on the backup storage.',
                            { account: deleting?.display_name ?? '' })}
                    </DialogContentText>
                </DialogContent>
                <DialogActions>
                    <Button onClick={() => setDeleting(null)}>{t('common.cancel', 'Cancel')}</Button>
                    <Button color="error" variant="contained" onClick={() => void remove()}>{t('common.delete', 'Delete')}</Button>
                </DialogActions>
            </Dialog>
        </>
    );
};

interface RowProps {
    account: CloudAccount;
    canManage: boolean;
    onConnect: () => void;
    onRun: () => void;
    onLibraries: () => void;
    onCode: () => void;
    onEdit: () => void;
    onDelete: () => void;
}

const CloudAccountRow: React.FC<RowProps> = ({ account, canManage, onConnect, onRun, onLibraries, onCode, onEdit, onDelete }) => {
    const { t } = useTranslation();
    const run = account.current_run ?? account.last_run;
    const busy = photosBusy(account);
    const signedIn = account.session_created_at !== null;
    const problem = account.status === 'needs_sign_in' || account.status === 'failed';
    const progress = account.current_run?.progress;
    return (
        <TableRow>
            <TableCell>
                <Typography variant="body2">{account.display_name}</Typography>
                <Typography variant="caption" color="text.secondary">
                    {t('cloudBackup.table.identity', '{{appleId}}, library {{library}}', { appleId: account.apple_id, library: account.library })}
                </Typography>
                {account.kinds && (
                    <Typography variant="caption" color="text.secondary" sx={{ display: 'block' }}>
                        {t('cloudBackup.kind.photosLine', 'Photos')}
                    </Typography>
                )}
            </TableCell>
            <TableCell>
                <Chip size="small" color={accountStatusColor(account.status)} label={accountStatusLabel(t, account.status)} />
                {busy && account.current_run && (
                    <Typography variant="caption" sx={{ display: 'block' }}>
                        {t('cloudBackup.table.progress', '{{action}}: {{n}} downloaded',
                            { action: actionLabel(t, account.current_run.action), n: progress?.downloaded ?? 0 })}
                    </Typography>
                )}
                {account.status === 'cooling_down' && (
                    <Typography variant="caption" color="warning.main" sx={{ display: 'block', maxWidth: 360 }}>
                        {run?.reason === 'apple_indexing'
                            ? t('cloudBackup.table.indexingRetryAt',
                                "Apple is still preparing this library for download, which it does the first time a library is reached from outside Apple's own devices. Nothing is wrong: SysManage tries again at {{time}}.",
                                { time: formatTime(account.retry_at) })
                            : t('cloudBackup.table.retryAt',
                                'Apple is limiting downloads for this account. Nothing is lost: SysManage tries again at {{time}}.',
                                { time: formatTime(account.retry_at) })}
                    </Typography>
                )}
                {problem && (
                    <Typography variant="caption" color="error" sx={{ display: 'block', maxWidth: 360 }}>
                        {reasonText(t, run?.reason ?? null, account.state_message)}
                    </Typography>
                )}
                {!busy && run?.status === 'ok' && run.action === 'libraries' && (
                    <Typography variant="caption" color="text.secondary" sx={{ display: 'block', maxWidth: 360 }}>
                        {account.libraries.length > 1
                            ? t('cloudBackup.table.librariesFound', 'Libraries found: {{names}}. Choose one with Edit.',
                                { names: account.libraries.join(', ') })
                            : t('cloudBackup.table.librariesOnlyPersonal', 'Only the personal library was found: there is no shared library to choose.')}
                    </Typography>
                )}
                {!busy && run?.status === 'ok' && run.action !== 'connect' && run.action !== 'libraries' && (
                    <Typography variant="caption" color="text.secondary" sx={{ display: 'block' }}>
                        {t('cloudBackup.table.lastRun', 'Last run: {{downloaded}} new, {{present}} already present, {{failed}} failed',
                            { downloaded: run.downloaded ?? 0, present: run.present ?? 0, failed: run.failed ?? 0 })}
                    </Typography>
                )}
            </TableCell>
            <TableCell>{formatTime(account.last_good_at)}</TableCell>
            <TableCell>
                {account.photos_local == null ? '--' : t('cloudBackup.table.storedValue', '{{n}} items, {{size}}',
                    { n: account.photos_local, size: formatBytes(account.bytes_local) })}
            </TableCell>
            <TableCell>
                {signedIn ? formatTime(account.session_expires_at) : '--'}
                {account.session_expiring && account.status !== 'needs_sign_in' && (
                    <Typography variant="caption" color="warning.main" sx={{ display: 'block' }}>
                        {t('cloudBackup.table.expiring', 'Ends soon: press Connect')}
                    </Typography>
                )}
            </TableCell>
            <TableCell align="right">
                {canManage && (
                    <Stack direction="row" spacing={1} justifyContent="flex-end" sx={{ flexWrap: 'wrap', rowGap: 1 }}>
                        {account.status === 'waiting_code' && (
                            <Button size="small" variant="contained" onClick={onCode} data-testid="cloud-enter-code">
                                {t('cloudBackup.account.enterCode', 'Enter code')}
                            </Button>
                        )}
                        <Button size="small" variant={signedIn && !problem ? 'text' : 'contained'} disabled={busy} onClick={onConnect}>
                            {t('cloudBackup.account.connect', 'Connect')}
                        </Button>
                        <Button size="small" disabled={busy || !signedIn} onClick={onRun}>{t('cloudBackup.account.runNow', 'Run now')}</Button>
                        <Button size="small" disabled={busy || !signedIn} onClick={onLibraries}>
                            {t('cloudBackup.account.libraries', 'List libraries')}
                        </Button>
                        <Button size="small" onClick={onEdit}>{t('common.edit', 'Edit')}</Button>
                        <Button size="small" color="error" onClick={onDelete}>{t('common.delete', 'Delete')}</Button>
                    </Stack>
                )}
            </TableCell>
        </TableRow>
    );
};

export default CloudBackupSection;
