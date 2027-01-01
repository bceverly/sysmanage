// Copyright (c) 2024-2027 Bryan Everly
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
    CLOUD_KINDS, connectCloudAccount, connectCloudKind, deleteCloudAccount, getCloudOverview,
    listCloudLibraries, runCloudAccountNow, runCloudKindNow,
} from '../../Services/cloudBackup';
import type { CloudAccount, CloudOverview } from '../../Services/cloudBackup';
import { hasPermission, SecurityRoles } from '../../Services/permissions';
import { useVisiblePolling } from '../../hooks/useVisiblePolling';
import { apiDetail, formatBytes, formatCount, formatTime } from '../Backups/backupLabels';
import AttentionCard from '../Backups/AttentionCard';
import type { AttentionItem } from '../Backups/AttentionCard';
import { useFirstLoad } from '../Backups/backupAttention';
import CloudAccountDialog from './CloudAccountDialog';
import CloudCodeDialog from './CloudCodeDialog';
import CloudEnablePanel from './CloudEnablePanel';
import CloudKindsPanel, { ServiceHead } from './CloudKindsPanel';
import {
    accountStatusColor, accountStatusLabel, actionLabel, reasonText, signInBusy, signInBusyText, signInTooSoon,
} from './cloudBackupLabels';
import { cloudProblems, serviceLabel } from './cloudProblems';
import type { CloudProblem, CloudService } from './cloudProblems';

const photosBusy = (account: CloudAccount): boolean =>
    account.status === 'running' || account.status === 'waiting_code';

// Anything of the account's running: the page then refreshes faster.
const busyStatus = (account: CloudAccount): boolean =>
    photosBusy(account)
    || Object.values(account.kinds ?? {}).some(kind => kind?.status === 'running' || kind?.status === 'waiting_code');

const SERVICES: CloudService[] = ['photos', ...CLOUD_KINDS];

/** The run a two-factor code answers, for Photos or one of the kinds. */
const codeRun = (account: CloudAccount, service: CloudService): string | null =>
    (service === 'photos' ? account.current_run : account.kinds?.[service]?.current_run)?.id ?? null;

const CloudBackupSection: React.FC<{ onError: (message: string) => void }> = ({ onError }) => {
    const { t } = useTranslation();
    const [data, setData] = useState<CloudOverview | null>(null);
    const [canManage, setCanManage] = useState(false);
    const [editing, setEditing] = useState<CloudAccount | null | undefined>(undefined);
    const [codeFor, setCodeFor] = useState<{ runId: string | null; name: string } | null>(null);
    const [deleting, setDeleting] = useState<CloudAccount | null>(null);
    const loaded = useFirstLoad('cloud-backup', true);

    const load = useCallback(async () => {
        try {
            setData(await getCloudOverview());
        } catch {
            setData(null);
        } finally {
            loaded();
        }
    }, [loaded]);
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
    const connect = (account: CloudAccount, service: CloudService) => void act(
        () => (service === 'photos' ? connectCloudAccount(account.id) : connectCloudKind(account.id, service)),
        service === 'photos'
            ? t('cloudBackup.account.connectFailed', 'The sign-in could not be started.')
            : t('cloudBackup.kind.connectFailed', 'The sign-in or check could not be started.'));
    const runNow = (account: CloudAccount, service: CloudService) => void act(
        () => (service === 'photos' ? runCloudAccountNow(account.id) : runCloudKindNow(account.id, service)),
        t('cloudBackup.account.runFailed', 'The download could not be started.'));
    const host = data.storage_host?.fqdn ?? '';
    const ready = Boolean(data.target && data.storage_host);

    const fixButton = (problem: CloudProblem): React.ReactNode => {
        if (!canManage) return undefined;
        const { account, service, fix } = problem;
        if (fix === 'code') {
            return (
                <Button size="small" color="inherit" onClick={() => setCodeFor({ runId: codeRun(account, service), name: account.display_name })}>
                    {t('cloudBackup.account.enterCode', 'Enter code')}
                </Button>
            );
        }
        if (fix === 'connect') {
            // Notes from iCloud signs in with the account's Photos sign-in:
            // its own Connect is only a check, which never asks for a code.
            const signIn: CloudService = service === 'notes' ? 'photos' : service;
            return (
                <Button size="small" color="inherit" onClick={() => connect(account, signIn)}>
                    {t('cloudBackup.account.connect', 'Connect')}
                </Button>
            );
        }
        return (
            <Button size="small" color="inherit" onClick={() => runNow(account, service)}>
                {t('cloudBackup.account.runNow', 'Run now')}
            </Button>
        );
    };
    // One line per account and service that needs someone; the rest of the
    // card is the details by service, never folded.
    const items: AttentionItem[] = ready
        ? cloudProblems(t, data.accounts).map(problem => ({
            key: problem.key, severity: problem.severity, action: fixButton(problem),
            text: t('cloudBackup.problem.line', '{{account}}, {{service}}: {{problem}}', {
                account: problem.account.display_name, service: serviceLabel(t, problem.service), problem: problem.text }),
        }))
        : [{ key: 'no-target', severity: 'info',
             text: t('cloudBackup.noTarget', 'iCloud Photos are downloaded by the backup storage host. Set up the backup target with a storage host first.') }];  // fmt: skip
    const newest = data.accounts.map(a => a.last_good_at).filter((w): w is string => !!w).sort((a, b) => a.localeCompare(b)).pop();
    let summary: string | undefined;
    if (ready && data.accounts.length > 0) {
        summary = t('cloudBackup.summary', '{{count}} iCloud accounts; newest download {{when}}.', {
            count: data.accounts.length, when: newest ? formatTime(newest) : t('cloudBackup.never', 'never') });
    } else if (ready && data.enabled) {
        summary = t('cloudBackup.noAccounts', 'No iCloud accounts yet.');
    }
    const accounts = data.accounts;

    return (
        <>
        <AttentionCard id="cloud-backup" title={t('cloudBackup.title', 'Cloud backup')}
            actions={canManage && data.enabled ? (
                <Button size="small" variant="outlined" onClick={() => setEditing(null)} data-testid="cloud-add">
                    {t('cloudBackup.account.add', 'Add iCloud account')}
                </Button>
            ) : undefined}
            summary={summary} items={items} autoOpen={ready && !data.enabled} alwaysOpen={ready}>
            {ready && (
                <>
                    <CloudEnablePanel data={data} canManage={canManage} onChanged={() => void load()} />
                    {accounts.length > 0 && (
                        <>
                            <AccountsTable accounts={accounts} canManage={canManage}
                                onEdit={setEditing} onDelete={setDeleting} />
                            <Typography variant="subtitle1" sx={{ fontWeight: 600 }}>{serviceLabel(t, 'photos')}</Typography>
                            <Table size="small" aria-label={serviceLabel(t, 'photos')} sx={{ mb: 2 }} data-testid="cloud-service-photos">
                                <ServiceHead />
                                <TableBody>
                                    {accounts.map(account => (
                                        <CloudAccountRow key={account.id} account={account} canManage={canManage}
                                            onConnect={() => connect(account, 'photos')}
                                            onRun={() => runNow(account, 'photos')}
                                            onLibraries={() => void act(() => listCloudLibraries(account.id),
                                                t('cloudBackup.account.librariesFailed', 'The libraries could not be listed.'))}
                                            onCode={() => setCodeFor({ runId: codeRun(account, 'photos'), name: account.display_name })} />
                                    ))}
                                </TableBody>
                            </Table>
                            {CLOUD_KINDS.map(kind => (
                                <CloudKindsPanel key={kind} kind={kind} accounts={accounts} data={data}
                                    canManage={canManage} act={act} onChanged={() => void load()} />
                            ))}
                        </>
                    )}
                </>
            )}
        </AttentionCard>
            <CloudAccountDialog open={editing !== undefined} account={editing ?? null} storageHost={host}
                onClose={() => setEditing(undefined)} onSaved={() => { setEditing(undefined); void load(); }} />
            <CloudCodeDialog runId={codeFor?.runId ?? null} accountName={codeFor?.name ?? ''}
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

/** One row per account: who it is, how each service stands, Edit and Delete. */
const AccountsTable: React.FC<{
    accounts: CloudAccount[];
    canManage: boolean;
    onEdit: (account: CloudAccount) => void;
    onDelete: (account: CloudAccount) => void;
}> = ({ accounts, canManage, onEdit, onDelete }) => {
    const { t } = useTranslation();
    return (
        <Table size="small" sx={{ mb: 2 }} data-testid="cloud-accounts"
            aria-label={t('cloudBackup.table.accounts', 'Accounts')}>
            <TableHead>
                <TableRow>
                    <TableCell sx={{ width: 220 }}>{t('cloudBackup.table.account', 'Account')}</TableCell>
                    <TableCell>{t('cloudBackup.table.services', 'Services')}</TableCell>
                    <TableCell align="right">{t('cloudBackup.table.actions', 'Actions')}</TableCell>
                </TableRow>
            </TableHead>
            <TableBody>
                {accounts.map(account => (
                    <TableRow key={account.id}>
                        <TableCell>
                            <Typography variant="body2">{account.display_name}</Typography>
                            <Typography variant="caption" sx={{ color: 'text.secondary' }}>{account.apple_id}</Typography>
                        </TableCell>
                        <TableCell>
                            <Stack direction="row" spacing={1} sx={{ flexWrap: 'wrap', rowGap: 1 }}>
                                {SERVICES.map(service => {
                                    const status = service === 'photos' ? account.status : account.kinds?.[service]?.status;
                                    if (!status) return null;  // turned off
                                    return (
                                        <Chip key={service} size="small" variant="outlined" color={accountStatusColor(status)}
                                            label={`${serviceLabel(t, service)}: ${accountStatusLabel(t, status)}`} />
                                    );
                                })}
                            </Stack>
                        </TableCell>
                        <TableCell align="right">
                            {canManage && (
                                <Stack direction="row" spacing={1} sx={{ justifyContent: 'flex-end' }}>
                                    <Button size="small" onClick={() => onEdit(account)}>{t('common.edit', 'Edit')}</Button>
                                    <Button size="small" color="error" onClick={() => onDelete(account)}>{t('common.delete', 'Delete')}</Button>
                                </Stack>
                            )}
                        </TableCell>
                    </TableRow>
                ))}
            </TableBody>
        </Table>
    );
};

interface RowProps {
    account: CloudAccount;
    canManage: boolean;
    onConnect: () => void;
    onRun: () => void;
    onLibraries: () => void;
    onCode: () => void;
}

const CloudAccountRow: React.FC<RowProps> = ({ account, canManage, onConnect, onRun, onLibraries, onCode }) => {
    const { t } = useTranslation();
    const run = account.current_run ?? account.last_run;
    const busy = photosBusy(account);
    const signedIn = account.session_created_at !== null;
    const problem = account.status === 'needs_sign_in' || account.status === 'failed';
    // A kind (Notes, Drive...) that needs a sign-in tells the user to press
    // Connect on this row, so the button must stand out then too (2026-12-29:
    // a faint text button beside "Waiting for Apple" was not found).
    const kindNeedsSignIn = Object.values(account.kinds ?? {}).some(kind => kind?.status === 'needs_sign_in');
    // Apple wants a new sign-in but refuses sign-ins until retry_at: Connect
    // still works (the user decides), but does not invite a press too soon.
    const tooSoon = signInTooSoon(account);
    let connectVariant: 'text' | 'outlined' | 'contained' = 'contained';
    if (tooSoon) connectVariant = 'outlined';
    else if (signedIn && !problem && !kindNeedsSignIn) connectVariant = 'text';
    const progress = account.current_run?.progress;
    return (
        <TableRow>
            <TableCell>
                <Typography variant="body2">{account.display_name}</Typography>
                <Typography variant="caption" sx={{ color: 'text.secondary' }}>
                    {t('cloudBackup.table.library', 'photo library {{library}}', { library: account.library })}
                </Typography>
            </TableCell>
            <TableCell>
                <Chip size="small" color={accountStatusColor(account.status)} label={accountStatusLabel(t, account.status)} />
                {busy && account.current_run && (
                    <Typography variant="caption" sx={{ display: 'block' }}>
                        {t('cloudBackup.table.progress', '{{action}}: {{n}} downloaded',
                            { action: actionLabel(t, account.current_run.action), n: formatCount(progress?.downloaded ?? 0) })}
                    </Typography>
                )}
                {account.status === 'cooling_down' && (
                    <Typography variant="caption" sx={{ color: 'warning.main', display: 'block', maxWidth: 360 }}>
                        {run?.reason === 'apple_indexing'
                            ? t('cloudBackup.table.indexingRetryAt',
                                "Apple is still preparing this library for download, which it does the first time a library is reached from outside Apple's own devices. Nothing is wrong: SysManage tries again at {{time}}.",
                                { time: formatTime(account.retry_at) })
                            : t('cloudBackup.table.retryAt',
                                'Apple is limiting downloads for this account. Nothing is lost: SysManage tries again at {{time}}.',
                                { time: formatTime(account.retry_at) })}
                    </Typography>
                )}
                {problem && signInBusy(account) && (
                    <Typography variant="caption" data-testid="cloud-sign-in-busy" sx={{ color: 'warning.main', display: 'block', maxWidth: 360 }}>
                        {signInBusyText(t, 'photos', account)}
                    </Typography>
                )}
                {problem && !signInBusy(account) && (
                    <Typography variant="caption" color="error" sx={{ display: 'block', maxWidth: 360 }}>
                        {reasonText(t, run?.reason ?? null, account.state_message)}
                    </Typography>
                )}
                {!busy && run?.status === 'ok' && run.action === 'libraries' && (
                    <Typography variant="caption" sx={{ color: 'text.secondary', display: 'block', maxWidth: 360 }}>
                        {account.libraries.length > 1
                            ? t('cloudBackup.table.librariesFound', 'Libraries found: {{names}}. Choose one with Edit.',
                                { names: account.libraries.join(', ') })
                            : t('cloudBackup.table.librariesOnlyPersonal', 'Only the personal library was found: there is no shared library to choose.')}
                    </Typography>
                )}
                {!busy && run?.status === 'ok' && run.action !== 'connect' && run.action !== 'libraries' && (
                    <Typography variant="caption" sx={{ color: 'text.secondary', display: 'block' }}>
                        {t('cloudBackup.table.lastRun', 'Last run: {{downloaded}} new, {{present}} already present, {{failed}} failed',
                            { downloaded: formatCount(run.downloaded ?? 0), present: formatCount(run.present ?? 0), failed: formatCount(run.failed ?? 0) })}
                    </Typography>
                )}
            </TableCell>
            <TableCell>{formatTime(account.last_good_at)}</TableCell>
            <TableCell>
                {account.photos_local == null ? '--' : t('cloudBackup.table.storedValue', '{{n}} items, {{size}}',
                    { n: formatCount(account.photos_local), size: formatBytes(account.bytes_local) })}
            </TableCell>
            <TableCell>
                {signedIn ? formatTime(account.session_expires_at) : '--'}
                {account.session_expiring && account.status !== 'needs_sign_in' && (
                    <Typography variant="caption" sx={{ color: 'warning.main', display: 'block' }}>
                        {t('cloudBackup.table.expiring', 'Ends soon: press Connect')}
                    </Typography>
                )}
            </TableCell>
            <TableCell align="right">
                {canManage && (
                    <Stack direction="row" spacing={1} sx={{ justifyContent: 'flex-end', flexWrap: 'wrap', rowGap: 1 }}>
                        {account.status === 'waiting_code' && (
                            <Button size="small" variant="contained" onClick={onCode} data-testid="cloud-enter-code">
                                {t('cloudBackup.account.enterCode', 'Enter code')}
                            </Button>
                        )}
                        <Button size="small" variant={connectVariant} disabled={busy} onClick={onConnect}
                            data-testid="cloud-photos-connect">
                            {t('cloudBackup.account.connect', 'Connect')}
                        </Button>
                        {/* A session that needs a new sign-in cannot download, and every run
                            is one more sign-in attempt Apple may refuse (2026-12-29). */}
                        <Button size="small" disabled={busy || !signedIn || account.status === 'needs_sign_in'} onClick={onRun}
                            data-testid="cloud-photos-run-now">{t('cloudBackup.account.runNow', 'Run now')}</Button>
                        <Button size="small" disabled={busy || !signedIn} onClick={onLibraries}>
                            {t('cloudBackup.account.libraries', 'List libraries')}
                        </Button>
                    </Stack>
                )}
            </TableCell>
        </TableRow>
    );
};

export default CloudBackupSection;
