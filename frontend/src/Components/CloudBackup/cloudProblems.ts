// Copyright (c) 2024-2027 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// What needs someone on the Cloud data tab, one line per account and service
// (Bryan, 2026-12-04: "a summary by account with only ones that have
// problems showing and then the details by service").  A whole account no
// longer folds away or stays in view: only the service in trouble is named.

import type { AlertColor } from '@mui/material';
import type { TFunction } from 'i18next';
import { CLOUD_KINDS } from '../../Services/cloudBackup';
import type { CloudAccount, CloudAccountStatus, CloudKind, CloudKindName } from '../../Services/cloudBackup';
import { formatTime } from '../Backups/backupLabels';
import { kindLabel, serviceReasonText, signInBusy, signInBusyText } from './cloudBackupLabels';

export type CloudService = 'photos' | CloudKindName;

/** The button that fixes it: enter the code, sign in again, or run again. */
export type CloudFix = 'code' | 'connect' | 'run';

export interface CloudProblem {
    key: string;
    account: CloudAccount;
    service: CloudService;
    severity: AlertColor;
    text: string;
    fix: CloudFix;
}

export const serviceLabel = (t: TFunction, service: CloudService): string =>
    service === 'photos' ? t('cloudBackup.kind.photosLine', 'Photos') : kindLabel(t, service);

interface Standing {
    service: CloudService;
    status: CloudAccountStatus;
    expiring: boolean;
    expiresAt: string | null;
    reason: string | null;
    message: string | null;
    /** Apple wants a new sign-in but refuses sign-ins for now: the words
     *  say when to press Connect, never "Run now". */
    signInBusyFor: CloudAccount | null;
}

const problemOf = (t: TFunction, standing: Standing): Omit<CloudProblem, 'key' | 'account' | 'service'> | null => {
    const trouble = standing.status === 'needs_sign_in' || standing.status === 'failed';
    if (trouble && standing.signInBusyFor) {
        return { severity: 'warning', fix: 'connect', text: signInBusyText(t, standing.service, standing.signInBusyFor) };
    }
    switch (standing.status) {
        case 'waiting_code':
            return { severity: 'warning', fix: 'code',
                     text: t('cloudBackup.status.waitingCode', 'Waiting for the two-factor code') };  // fmt: skip
        case 'needs_sign_in':
            return { severity: 'warning', fix: 'connect', text: serviceReasonText(t, standing.service, standing.reason, standing.message) };
        case 'failed':
            return { severity: 'error', fix: 'run', text: serviceReasonText(t, standing.service, standing.reason, standing.message) };
        default:
            break;
    }
    if (standing.expiring) {
        return { severity: 'warning', fix: 'connect',
                 text: t('cloudBackup.problem.signInEnds', 'The sign-in ends {{time}}: press Connect and enter the two-factor code before then.',
                     { time: formatTime(standing.expiresAt) }) };  // fmt: skip
    }
    return null;
};

/** Notes from iCloud copy the account's Photos sign-in: they wait on it. */
const copiesPhotosSignIn = (kind: CloudKindName, row: CloudKind): boolean =>
    kind === 'notes' && row.notes_source !== 'mac';

/** The account's kinds (Drive, Contacts, Calendars, Notes) that need someone. */
const kindProblems = (t: TFunction, account: CloudAccount): CloudProblem[] => {
    const out: CloudProblem[] = [];
    for (const kind of CLOUD_KINDS) {
        const row = account.kinds?.[kind];
        if (!row) continue;
        const run = row.current_run ?? row.last_run;
        const found = problemOf(t, {
            service: kind, status: row.status, expiring: kind === 'drive' && Boolean(row.session_expiring),
            expiresAt: row.session_expires_at ?? null, reason: run?.reason ?? null, message: row.state_message,
            signInBusyFor: copiesPhotosSignIn(kind, row) && signInBusy(account) ? account : null,
        });
        if (found) out.push({ ...found, key: `${account.id}:${kind}`, account, service: kind });
    }
    return out;
};

/** Every account's services that need someone, worst first. */
export const cloudProblems = (t: TFunction, accounts: CloudAccount[]): CloudProblem[] => {
    const out: CloudProblem[] = [];
    for (const account of accounts) {
        const photosRun = account.current_run ?? account.last_run;
        const photos = problemOf(t, {
            service: 'photos', status: account.status, expiring: Boolean(account.session_expiring),
            expiresAt: account.session_expires_at, reason: photosRun?.reason ?? null, message: account.state_message,
            signInBusyFor: signInBusy(account) ? account : null,
        });
        if (photos) out.push({ ...photos, key: `${account.id}:photos`, account, service: 'photos' });
        out.push(...kindProblems(t, account));
    }
    return out.sort((a, b) => Number(b.severity === 'error') - Number(a.severity === 'error'));
};
