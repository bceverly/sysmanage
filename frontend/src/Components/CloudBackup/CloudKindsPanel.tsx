// Copyright (c) 2024-2027 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// The rest of iCloud (ROADMAP 27.5, Community): iCloud Drive, Contacts,
// Calendars and Notes beside Photos, each turned on separately per account
// with its own schedule and status.  Shown one table per service, a row per
// account (Bryan, 2026-12-04: details by service, not by account).  Drive signs in with the two-factor code (about
// every 30 days); Contacts and Calendars use an app-specific password; Notes
// come from iCloud itself with the account's own sign-in, or from a Mac
// signed into the Apple ID (the fallback).

import React, { useState } from 'react';
import { Box, Button, Chip, Stack, Table, TableBody, TableCell, TableHead, TableRow, Typography } from '@mui/material';
import { useTranslation } from 'react-i18next';
import {
    connectCloudKind, runCloudKindNow, turnCloudKindOff,
} from '../../Services/cloudBackup';
import type { CloudAccount, CloudKind, CloudKindName, CloudOverview } from '../../Services/cloudBackup';
import { formatBytes, formatCount, formatTime } from '../Backups/backupLabels';
import CloudCodeDialog from './CloudCodeDialog';
import CloudKindDialog from './CloudKindDialog';
import {
    accountStatusColor, accountStatusLabel, kindLabel, kindSupportText, serviceReasonText, signInBusy, signInBusyText,
} from './cloudBackupLabels';

interface Props {
    kind: CloudKindName;
    accounts: CloudAccount[];
    data: CloudOverview;
    canManage: boolean;
    act: (job: () => Promise<unknown>, failed: string) => Promise<void>;
    onChanged: () => void;
}

const supportKey = (kind: CloudKindName): 'drive' | 'dav' | 'notes' =>
    kind === 'drive' || kind === 'notes' ? kind : 'dav';

/** Why the storage host cannot run a kind, or null.  Notes from a Mac never
 *  depend on it. */
const supportReason = (data: CloudOverview, kind: CloudKindName, row: CloudKind | null): string | null => {
    if (kind === 'notes' && row?.notes_source === 'mac') return null;
    const support = data.kind_support?.[supportKey(kind)];
    return support?.supported === false ? support.reason : null;
};

/** One service's table: a row per account. */
const CloudKindsPanel: React.FC<Props> = ({ kind, accounts, data, canManage, act, onChanged }) => {
    const { t } = useTranslation();
    const [editing, setEditing] = useState<CloudAccount | null>(null);
    const [codeFor, setCodeFor] = useState<CloudAccount | null>(null);
    const shown = accounts.filter(account => account.kinds);  // a server older than 27.5 has none
    if (shown.length === 0) return null;
    return (
        <Box sx={{ mb: 2 }} data-testid={`cloud-service-${kind}`}>
            <Typography variant="subtitle1" sx={{ fontWeight: 600 }}>{kindLabel(t, kind)}</Typography>
            <Table size="small" aria-label={kindLabel(t, kind)}>
                <ServiceHead />
                <TableBody>
                    {shown.map(account => (
                        <KindRow key={account.id} kind={kind} row={account.kinds?.[kind] ?? null} account={account}
                            unsupported={kindSupportText(t, kind, supportReason(data, kind, account.kinds?.[kind] ?? null))}
                            canManage={canManage}
                            onEdit={() => setEditing(account)}
                            onConnect={() => void act(() => connectCloudKind(account.id, kind),
                                t('cloudBackup.kind.connectFailed', 'The sign-in or check could not be started.'))}
                            onRun={() => void act(() => runCloudKindNow(account.id, kind),
                                t('cloudBackup.account.runFailed', 'The download could not be started.'))}
                            onOff={() => void act(() => turnCloudKindOff(account.id, kind),
                                t('cloudBackup.kind.offFailed', 'It could not be turned off.'))}
                            onCode={() => setCodeFor(account)} />
                    ))}
                </TableBody>
            </Table>
            {editing && (
                <CloudKindDialog open kind={kind} account={editing} data={data}
                    onClose={() => setEditing(null)} onSaved={() => { setEditing(null); onChanged(); }} />
            )}
            <CloudCodeDialog runId={codeFor?.kinds?.[kind]?.current_run?.id ?? null} accountName={codeFor?.display_name ?? ''}
                onClose={() => setCodeFor(null)} onSent={() => { setCodeFor(null); onChanged(); }} />
        </Box>
    );
};

/** The columns every service table shares (Photos' too). */
export const ServiceHead: React.FC = () => {
    const { t } = useTranslation();
    return (
        <TableHead>
            <TableRow>
                <TableCell sx={{ width: 220 }}>{t('cloudBackup.table.account', 'Account')}</TableCell>
                <TableCell>{t('cloudBackup.table.status', 'Status')}</TableCell>
                <TableCell>{t('cloudBackup.table.lastGood', 'Last download')}</TableCell>
                <TableCell>{t('cloudBackup.table.stored', 'Stored')}</TableCell>
                <TableCell>{t('cloudBackup.table.signIn', 'Sign-in ends')}</TableCell>
                <TableCell align="right">{t('cloudBackup.table.actions', 'Actions')}</TableCell>
            </TableRow>
        </TableHead>
    );
};

interface RowProps {
    kind: CloudKindName;
    row: CloudKind | null;
    account: CloudAccount;
    unsupported: string | null;
    canManage: boolean;
    onEdit: () => void;
    onConnect: () => void;
    onRun: () => void;
    onOff: () => void;
    onCode: () => void;
}

const KindNote: React.FC<{ kind: CloudKindName; row: CloudKind; account: CloudAccount }> = ({ kind, row, account }) => {
    const { t } = useTranslation();
    const run = row.current_run ?? row.last_run;
    const problem = row.status === 'needs_sign_in' || row.status === 'failed';
    if (problem && row.session_expiring && row.state_message === null) {
        return (
            <Typography variant="caption" sx={{ color: 'warning.main', display: 'block', maxWidth: 420 }}>
                {t('cloudBackup.kind.driveEndsSoon', 'The iCloud Drive sign-in ends {{time}}: press Connect and enter the two-factor code before then.',
                    { time: formatTime(row.session_expires_at) })}
            </Typography>
        );
    }
    if (problem && kind === 'notes' && row.notes_source !== 'mac' && signInBusy(account)) {
        // Notes from iCloud copy the Photos sign-in, which Apple refuses for now.
        return (
            <Typography variant="caption" sx={{ color: 'warning.main', display: 'block', maxWidth: 420 }}>
                {signInBusyText(t, kind, account)}
            </Typography>
        );
    }
    if (problem) {
        return (
            <Typography variant="caption" color="error" sx={{ display: 'block', maxWidth: 420 }}>
                {serviceReasonText(t, kind, run?.reason ?? null, row.state_message)}
            </Typography>
        );
    }
    if (kind === 'notes' && row.notes_source !== 'mac' && !account.password_set) {
        return (
            <Typography variant="caption" sx={{ color: 'text.secondary', display: 'block', maxWidth: 420 }}>
                {t('cloudBackup.kind.needsPassword', 'Add the Apple ID password to this account (Edit) first.')}
            </Typography>
        );
    }
    if ((kind === 'contacts' || kind === 'calendars') && !account.app_password_set) {
        return (
            <Typography variant="caption" sx={{ color: 'text.secondary', display: 'block', maxWidth: 420 }}>
                {t('cloudBackup.kind.needsAppPassword', 'Add an app-specific password to this account (Edit) first.')}
            </Typography>
        );
    }
    const found = row.details?.collections;
    if (found && found.length > 0) {
        return (
            <Typography variant="caption" sx={{ color: 'text.secondary', display: 'block', maxWidth: 420 }}>
                {t('cloudBackup.kind.found', 'Found: {{names}}', { names: found.join(', ') })}
            </Typography>
        );
    }
    if (kind === 'notes' && row.details?.unreadable) {
        return (
            <Typography variant="caption" sx={{ color: 'warning.main', display: 'block', maxWidth: 420 }}>
                {t('cloudBackup.kind.unreadable', 'Notes that could not be read from iCloud: {{n}}. A Mac export (Edit, From a Mac) can bring them.',
                    { n: formatCount(row.details.unreadable) })}
            </Typography>
        );
    }
    if (kind === 'notes' && row.details?.locked) {
        return (
            <Typography variant="caption" sx={{ color: 'warning.main', display: 'block', maxWidth: 420 }}>
                {t('cloudBackup.kind.locked', 'Locked notes left out: {{n}}. Unlock them in Notes to include them.', { n: formatCount(row.details.locked) })}
            </Typography>
        );
    }
    return null;
};

const KindRow: React.FC<RowProps> = ({ kind, row, account, unsupported, canManage, onEdit, onConnect, onRun, onOff, onCode }) => {
    const { t } = useTranslation();
    const busy = row?.status === 'running' || row?.status === 'waiting_code';
    const fromMac = kind === 'notes' && row?.notes_source === 'mac';
    let where = t('cloudBackup.kind.into', 'into {{dir}}/{{kind}}', { dir: account.dir_name, kind });
    if (fromMac) {
        where = row?.export_host ? t('cloudBackup.kind.onMac', 'from {{host}}', { host: row.export_host }) : '';
    }
    // Notes can always be turned on: a Mac is there when the storage host
    // cannot read them from iCloud.
    const blocked = unsupported !== null && !(kind === 'notes' && !row);
    return (
        <TableRow>
            <TableCell sx={{ width: 220 }}>
                <Typography variant="body2">{account.display_name}</Typography>
                {row && <Typography variant="caption" sx={{
                    color: "text.secondary"
                }}>{where}</Typography>}
            </TableCell>
            <TableCell>
                {row ? (
                    <>
                        <Chip size="small" color={accountStatusColor(row.status)} label={accountStatusLabel(t, row.status)} />
                        <KindNote kind={kind} row={row} account={account} />
                    </>
                ) : (
                    <Typography variant="body2" sx={{ color: 'text.secondary' }}>
                        {unsupported ?? t('cloudBackup.kind.off', 'Off')}
                    </Typography>
                )}
            </TableCell>
            <TableCell>{row ? formatTime(row.last_good_at) : ''}</TableCell>
            <TableCell>
                {row?.items_local == null ? '' : t('cloudBackup.table.storedValue', '{{n}} items, {{size}}',
                    { n: formatCount(row.items_local), size: formatBytes(row.bytes_local) })}
            </TableCell>
            <TableCell>{kind === 'drive' && row?.session_expires_at ? formatTime(row.session_expires_at) : ''}</TableCell>
            <TableCell align="right">
                {canManage && (
                    <KindActions kind={kind} row={row} busy={busy} blocked={blocked}
                        onEdit={onEdit} onConnect={onConnect} onRun={onRun} onOff={onOff} onCode={onCode} />
                )}
            </TableCell>
        </TableRow>
    );
};

interface ActionProps {
    kind: CloudKindName;
    row: CloudKind | null;
    busy: boolean;
    blocked: boolean;
    onEdit: () => void;
    onConnect: () => void;
    onRun: () => void;
    onOff: () => void;
    onCode: () => void;
}

const KindActions: React.FC<ActionProps> = ({ kind, row, busy, blocked, onEdit, onConnect, onRun, onOff, onCode }) => {
    const { t } = useTranslation();
    if (!row) {
        return (
            <Button size="small" variant="outlined" disabled={blocked} onClick={onEdit} data-testid={`cloud-kind-on-${kind}`}>
                {t('cloudBackup.kind.turnOn', 'Turn on')}
            </Button>
        );
    }
    const signIn = kind === 'drive' ? t('cloudBackup.account.connect', 'Connect') : t('cloudBackup.kind.check', 'Check');
    return (
        <Stack direction="row" spacing={1} sx={{ justifyContent: 'flex-end', flexWrap: 'wrap', rowGap: 1 }}>
            {row.status === 'waiting_code' && (
                <Button size="small" variant="contained" onClick={onCode} data-testid={`cloud-kind-code-${kind}`}>
                    {t('cloudBackup.account.enterCode', 'Enter code')}
                </Button>
            )}
            <Button size="small" variant={row.status === 'new' || (row.status === 'needs_sign_in' && kind !== 'notes') ? 'contained' : 'text'}
                disabled={busy || blocked} onClick={onConnect} data-testid={`cloud-kind-connect-${kind}`}>
                {signIn}
            </Button>
            <Button size="small" disabled={busy || blocked || !row.ready} onClick={onRun}>
                {t('cloudBackup.account.runNow', 'Run now')}
            </Button>
            <Button size="small" onClick={onEdit}>{t('common.edit', 'Edit')}</Button>
            <Button size="small" color="error" disabled={busy} onClick={onOff}>{t('cloudBackup.kind.turnOff', 'Turn off')}</Button>
        </Stack>
    );
};

export default CloudKindsPanel;
