// Copyright (c) 2024-2027 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Words for the iCloud Photos codes the server and the storage host's agent
// send (ROADMAP 24.12).

import type { TFunction } from 'i18next';
import { formatCount, formatTime } from '../Backups/backupLabels';
import type { CloudAccount, CloudAccountStatus, CloudKindName, CloudRun, CloudSummary } from '../../Services/cloudBackup';

type ChipColor = 'default' | 'success' | 'warning' | 'error' | 'info';

export const accountStatusLabel = (t: TFunction, status: CloudAccountStatus): string => {
    const labels: Record<CloudAccountStatus, string> = {
        new: t('cloudBackup.status.new', 'Not signed in yet'),
        ok: t('cloudBackup.status.ok', 'Up to date'),
        running: t('cloudBackup.status.running', 'Running'),
        waiting_code: t('cloudBackup.status.waitingCode', 'Waiting for the two-factor code'),
        needs_sign_in: t('cloudBackup.status.needsSignIn', 'Needs sign-in'),
        cooling_down: t('cloudBackup.status.coolingDown', 'Waiting for Apple'),
        failed: t('cloudBackup.status.failed', 'Failed'),
    };
    return labels[status] ?? status;
};

export const accountStatusColor = (status: CloudAccountStatus): ChipColor => {
    switch (status) {
        case 'ok':
            return 'success';
        case 'failed':
            return 'error';
        case 'needs_sign_in':
        case 'waiting_code':
        case 'cooling_down':
            return 'warning';
        case 'running':
            return 'info';
        default:
            return 'default';
    }
};

export const actionLabel = (t: TFunction, action: CloudRun['action']): string => {
    const labels: Record<CloudRun['action'], string> = {
        enable: t('cloudBackup.action.enable', 'Enable'),
        connect: t('cloudBackup.action.connect', 'Sign-in'),
        download: t('cloudBackup.action.download', 'Download'),
        reconcile: t('cloudBackup.action.reconcile', 'Full pass'),
        libraries: t('cloudBackup.action.libraries', 'List libraries'),
        remove: t('cloudBackup.action.remove', 'Removal'),
        check: t('cloudBackup.action.check', 'Check'),
        export: t('cloudBackup.action.export', 'Export'),
    };
    return labels[action] ?? action;
};

/** reasonText for one service.  Notes from iCloud has no sign-in of its own:
 *  it copies the account's Photos sign-in, so a new one is made with the
 *  Connect on the account's Photos row (production, 2026-12-19). */
export const serviceReasonText = (t: TFunction, kind: string, reason: string | null, fallback: string | null): string => {
    if (kind === 'notes' && reason === 'session_expired') {
        return t('cloudBackup.reason.notesSessionExpired',
            'Apple wants a new sign-in for this account. Press Connect on its Photos row and enter the two-factor code: Notes uses the same sign-in.');
    }
    return reasonText(t, reason, fallback);
};

export const APPLE_SIGN_IN_BUSY = 'apple_sign_in_busy';

/** Whether Apple wants a new sign-in for the account but refuses sign-ins
 *  for now (production, 2026-12-29).  Kinds that copy the Photos sign-in
 *  (Notes from iCloud) wait on it too. */
export const signInBusy = (account: CloudAccount): boolean => account.state_reason === APPLE_SIGN_IN_BUSY;

/** Whether pressing Connect now would only keep Apple's block going. */
export const signInTooSoon = (account: CloudAccount, now: number = Date.now()): boolean =>
    signInBusy(account) && account.retry_at !== null && Date.parse(account.retry_at) > now;

/** What to do while Apple refuses sign-ins: press Connect once after the
 *  server's time, never sooner.  Once that time has passed it is a plain new
 *  sign-in.  Notes says to press it on the Photos row (it has no sign-in of
 *  its own). */
export const signInBusyText = (t: TFunction, service: string, account: CloudAccount, now: number = Date.now()): string => {
    const time = formatTime(account.retry_at);
    if (service === 'notes') {
        return signInTooSoon(account, now)
            ? t('cloudBackup.reason.notesSignInBusy',
                "Apple wants a new sign-in for this account, but is refusing sign-ins for now. Press Connect on its Photos row once after {{time}} and enter the two-factor code (Notes uses the same sign-in); pressing sooner keeps Apple's block going.",
                { time })
            : serviceReasonText(t, 'notes', 'session_expired', null);
    }
    return signInTooSoon(account, now)
        ? t('cloudBackup.reason.signInBusy',
            "Apple wants a new sign-in for this account, but is refusing sign-ins for now. Press Connect once after {{time}} and enter the two-factor code; pressing sooner keeps Apple's block going.",
            { time })
        : reasonText(t, 'session_expired', null);
};

/** Why a job or Enable failed, as something an operator can act on.  The
 *  codes come from the storage host's agent (cloud_backup/runner.py, tool.py
 *  and operations.py); an unknown one falls back to the agent's message. */
export const reasonText = (t: TFunction, reason: string | null, fallback: string | null): string => {
    switch (reason) {
        case 'auth_failed':
            return t('cloudBackup.reason.authFailed',
                'Apple did not accept the sign-in for this account. Check the password, then press Connect and enter the two-factor code.');
        case 'session_expired':
            return t('cloudBackup.reason.sessionExpired',
                'Apple wants a new sign-in for this account. Press Connect and enter the two-factor code.');
        case 'code_rejected':
            return t('cloudBackup.reason.codeRejected', 'Apple did not accept the two-factor code. Press Connect to try again.');
        case 'no_code':
            return t('cloudBackup.reason.noCode', 'No two-factor code was entered in time. Press Connect to try again.');
        case 'two_step':
            return t('cloudBackup.reason.twoStep',
                "This Apple ID uses Apple's older two-step verification, which is not supported. Turn on two-factor authentication for it, then press Connect.");
        case 'web_access_off':
            return t('cloudBackup.reason.webAccessOff',
                'iCloud data cannot be reached from the web for this account. With Advanced Data Protection on, turn on "Access iCloud Data on the Web" on the iPhone (Settings, your name, iCloud), then try again.');
        case 'apple_busy':
            return t('cloudBackup.reason.appleBusy',
                'Apple kept refusing downloads for this account, so SysManage stopped trying. Nothing is lost: press Run now to carry on.');
        case 'apple_sign_in_busy':
            return t('cloudBackup.reason.appleSignInBusy',
                "Apple wants a new sign-in for this account, but is refusing sign-ins for now. Wait a few hours, then press Connect once and enter the two-factor code; pressing sooner keeps Apple's block going.");
        case 'apple_indexing':
            return t('cloudBackup.reason.appleIndexing',
                'Apple was still preparing this library for download every time SysManage tried, so it stopped trying. Nothing is wrong: press Run now to try again.');
        case 'listing_incomplete':
            return t('cloudBackup.reason.listingIncomplete',
                'iCloud ended its list of photos early, so not every photo was seen. Nothing is lost: the rest is downloaded on the next run.');
        case 'password_unavailable':
            return t('cloudBackup.reason.passwordUnavailable', 'The storage host could not get the password from the server for this job.');
        case 'checksum_mismatch':
            return t('cloudBackup.reason.checksumMismatch',
                'The downloaded icloudpd did not match its pinned checksum, so nothing was installed.');
        case 'no_python':
            return t('cloudBackup.reason.noPython',
                'icloudpd needs Python 3.11 to 3.15 on the storage host. Install one (for example: pkg install python311), then press Enable iCloud backup again.');
        case 'wrong_platform':
            return t('cloudBackup.reason.wrongPlatform', 'icloudpd is not offered on the storage host\'s operating system.');
        case 'missing_tool':
            return t('cloudBackup.reason.missingTool', 'icloudpd is not installed on the storage host. Press Enable iCloud backup.');
        case 'agent_outdated':
            return t('cloudBackup.reason.agentOutdated', 'The storage host\'s agent is too old for iCloud backup. Update the agent.');
        case 'prepare_failed':
            return t('cloudBackup.reason.prepareFailed', 'The place for the photos could not be prepared on the storage.');
        default:
            return kindReasonText(t, reason, fallback);
    }
};

/** The reasons Drive, Contacts, Calendars and Notes add (27.5). */
const kindReasonText = (t: TFunction, reason: string | null, fallback: string | null): string => {
    switch (reason) {
        case 'app_password_rejected':
            return t('cloudBackup.reason.appPasswordRejected',
                'iCloud did not accept the app-specific password. Make a new one at account.apple.com (Sign-In and Security, App-Specific Passwords) and enter it with Edit.');
        case 'notes_not_synced':
            return t('cloudBackup.reason.notesNotSynced',
                'The Apple ID is signed in on that Mac, but Notes is turned off for it in iCloud. Turn Notes on there (System Settings, Apple Account, iCloud), then press Check.');
        case 'not_signed_in':
            return t('cloudBackup.reason.notSignedIn',
                'No user on that Mac is signed into iCloud with this Apple ID, so its notes are not there. Choose a Mac signed into this Apple ID.');
        case 'full_disk_access':
            return t('cloudBackup.reason.fullDiskAccess',
                'macOS keeps Notes private, so the SysManage agent on that Mac needs Full Disk Access. On the Mac, open System Settings, Privacy & Security, Full Disk Access, add /opt/sysmanage-agent/python/bin/python3.12 (or turn it on if it is listed), restart the agent, then press Check.');
        case 'advanced_data_protection':
            return t('cloudBackup.reason.advancedDataProtection',
                'This Apple ID has Advanced Data Protection on, so its notes can only be read on a device that approves it. Choose a Mac signed into this Apple ID to export them instead (Edit, From a Mac).');
        case 'notes_not_in_icloud':
            return t('cloudBackup.reason.notesNotInIcloud',
                'This Apple ID keeps no notes in iCloud. Turn on Notes for iCloud on one of its devices, then press Check.');
        case 'write_refused':
            return t('cloudBackup.reason.writeRefused',
                'SysManage stopped a request that could have changed something in iCloud, so the run ended. Nothing in iCloud was changed. The details below show the request.');
        case 'timed_out':
            return t('cloudBackup.reason.timedOut',
                'The run took too long and was stopped. Nothing is lost: it carries on next time.');
        case 'no_notes_database':
            return t('cloudBackup.reason.noNotesDatabase',
                'That Mac has no Notes database for this user yet. Open Notes on it once, then press Check.');
        case 'unexpected_prompt':
            return t('cloudBackup.reason.unexpectedPrompt',
                'The download tool asked a question SysManage does not answer, so it was stopped. The details below show what it asked.');
        case 'no_network':
            return t('cloudBackup.reason.noNetwork',
                'The storage host could not reach iCloud. Check its internet connection, then try again.');
        case 'install_failed':
        case 'download_failed':
        case 'tool_broken':
            return t('cloudBackup.reason.installFailed',
                'The tool could not be installed on the storage host. The details below say why; press Repair or upgrade to try again.');
        default:
            return fallback || t('cloudBackup.reason.unknown', 'The job did not finish. The details below say why.');
    }
};

/** The one line the dashboard's backup card shows for iCloud, or null. */
export const dashboardNote = (t: TFunction, summary: CloudSummary | null): string | null => {
    if (!summary?.enabled) return null;
    if (summary.needs_sign_in > 0) {
        return t('cloudBackup.dashboard.needsSignIn', 'iCloud accounts that need sign-in: {{n}}', { n: formatCount(summary.needs_sign_in) });
    }
    if (summary.failed > 0) {
        return t('cloudBackup.dashboard.failed', 'iCloud accounts that failed: {{n}}', { n: formatCount(summary.failed) });
    }
    if (summary.expiring > 0) {
        return t('cloudBackup.dashboard.expiring', 'iCloud sign-ins that end soon: {{n}}', { n: formatCount(summary.expiring) });
    }
    return null;
};

/** How many iCloud accounts need someone to act (the dashboard counts them). */
export const attentionCount = (summary: CloudSummary | null): number =>
    summary?.enabled ? summary.needs_sign_in + summary.failed : 0;

/** A kind's name on the page (27.5). */
export const kindLabel = (t: TFunction, kind: CloudKindName): string => {
    const labels: Record<CloudKindName, string> = {
        drive: t('cloudBackup.kind.drive', 'iCloud Drive'),
        contacts: t('cloudBackup.kind.contacts', 'Contacts'),
        calendars: t('cloudBackup.kind.calendars', 'Calendars'),
        notes: t('cloudBackup.kind.notes', 'Notes'),
    };
    return labels[kind] ?? kind;
};

/** Why the storage host cannot run a kind yet, or null when it can. */
export const kindSupportText = (t: TFunction, kind: CloudKindName, reason: string | null | undefined): string | null => {
    if (!reason) return null;
    if (reason === 'missing_tool') {
        if (kind === 'notes') {
            return t('cloudBackup.kind.needsPyicloud',
                'pyicloud is not installed on the storage host yet: press Repair or upgrade above, or choose a Mac (Edit).');
        }
        return kind === 'drive'
            ? t('cloudBackup.kind.needsRclone', 'rclone is not installed on the storage host yet: press Repair or upgrade above.')
            : t('cloudBackup.kind.needsVdirsyncer', 'vdirsyncer is not installed on the storage host yet: press Repair or upgrade above.');
    }
    if (reason === 'wrong_platform') {
        return t('cloudBackup.kind.wrongPlatform', 'The storage host\'s operating system cannot run this.');
    }
    return t('cloudBackup.reason.agentOutdated', 'The storage host\'s agent is too old for iCloud backup. Update the agent.');
};
