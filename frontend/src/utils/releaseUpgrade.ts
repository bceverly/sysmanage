// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Release upgrades per host (ROADMAP 28.16, G24): the method vocabulary the
// server shares with the agent, its labels, and the reason a host cannot
// take an upgrade, in the operator's language.

import type { TFunction } from 'i18next';

import { capabilityReasonText } from './hostAbility';

// backend/services/release_upgrade_methods.py METHODS (and the agent's
// operations/release_upgrade.py METHODS).  A test reads the backend file and
// fails when the two differ.
export const RELEASE_UPGRADE_METHODS = [
    'do-release-upgrade',
    'debian-full-upgrade',
    'dnf-system-upgrade',
    'leapp',
    'dnf-releasever',
    'zypper-dup',
    'zypper-dup-releasever',
    'zypper-migration',
    'apk-branch',
    'freebsd-update',
    'openbsd-sysupgrade',
    'netbsd-sysupgrade',
    'macos-startosinstall',
    'windows-feature-update',
] as const;

export interface ReleaseUpgradeRowLike {
    eligible: boolean;
    reason: string | null;
    tool: string | null;
    platform: string | null;
}

/** A method in words (the tool stays as its own name). */
export const releaseUpgradeMethodLabel = (t: TFunction, method: string | null): string => {
    const labels: Record<string, string> = {
        'do-release-upgrade': t('releaseUpgrade.method.ubuntu', 'Ubuntu release upgrade (do-release-upgrade)'),
        'debian-full-upgrade': t('releaseUpgrade.method.debian', 'Debian release upgrade (APT sources, then full-upgrade)'),
        'dnf-system-upgrade': t('releaseUpgrade.method.fedora', 'Fedora system upgrade (dnf system-upgrade)'),
        leapp: t('releaseUpgrade.method.leapp', 'Major release upgrade with leapp (RHEL, Rocky, Alma, Oracle)'),
        'dnf-releasever': t('releaseUpgrade.method.amazon', 'Amazon Linux release update (dnf --releasever)'),
        'zypper-dup': t('releaseUpgrade.method.tumbleweed', 'openSUSE Tumbleweed distribution upgrade (zypper dup)'),
        'zypper-dup-releasever': t('releaseUpgrade.method.leap', 'openSUSE Leap release upgrade (zypper dup --releasever)'),
        'zypper-migration': t('releaseUpgrade.method.sles', 'SLES migration (zypper migration)'),
        'apk-branch': t('releaseUpgrade.method.alpine', 'Alpine branch upgrade (apk)'),
        'freebsd-update': t('releaseUpgrade.method.freebsd', 'FreeBSD release upgrade (freebsd-update)'),
        'openbsd-sysupgrade': t('releaseUpgrade.method.openbsd', 'OpenBSD release upgrade (sysupgrade)'),
        'netbsd-sysupgrade': t('releaseUpgrade.method.netbsd', 'NetBSD release upgrade (sysupgrade)'),
        'macos-startosinstall': t('releaseUpgrade.method.macos', 'macOS upgrade (softwareupdate and startosinstall)'),
        'windows-feature-update': t('releaseUpgrade.method.windows', 'Windows feature update (Windows Update)'),
    };
    if (!method) {
        return t('releaseUpgrade.method.none', 'No release upgrade method');
    }
    return labels[method] ?? method;
};

/** Why this host cannot take a release upgrade, or null when it can. */
export const releaseUpgradeReason = (t: TFunction, row: ReleaseUpgradeRowLike): string | null => {
    if (row.eligible) {
        return null;
    }
    const code = row.reason || 'not_advertised';
    if (code === 'missing_tool' && row.tool) {
        return t('hostCapabilities.reasonMissingNamedTool', 'Requires {{tool}}, which is not installed on this host', {
            tool: row.tool,
        });
    }
    const known: Record<string, string> = {
        agent_outdated: t(
            'releaseUpgrade.reason.agentOutdated',
            'Upgrade the agent: this agent version cannot upgrade this operating system',
        ),
        image_mode: t('releaseUpgrade.reason.imageMode', 'An image-mode host: update the OS image instead'),
        // A volume owner password is set but cannot be sent (2026-12-20).
        no_host_certificate: t(
            'releaseUpgrade.reason.noHostCertificate',
            'The volume owner password is set, but this Mac has no client certificate from its agent to encrypt it to',
        ),
        host_certificate_expired: t(
            'releaseUpgrade.reason.hostCertificateExpired',
            "The volume owner password is set, but this Mac's client certificate has expired",
        ),
        host_certificate_not_agent_key: t(
            'releaseUpgrade.reason.noHostCertificate',
            'The volume owner password is set, but this Mac has no client certificate from its agent to encrypt it to',
        ),
    };
    return known[code] ?? capabilityReasonText(t, code, 'os_upgrade', row.platform);
};

/** A job's status in words. */
export const releaseUpgradeStatusText = (t: TFunction, status: string): string => {
    const known: Record<string, string> = {
        pending: t('releaseUpgrade.status.pending', 'Waiting for the agent'),
        scheduled: t('releaseUpgrade.status.scheduled', 'Scheduled'),
        running: t('releaseUpgrade.status.running', 'Running; the host reboots into the new release'),
        succeeded: t('releaseUpgrade.status.succeeded', 'Upgraded'),
        failed: t('releaseUpgrade.status.failed', 'Failed'),
        rolled_back: t('releaseUpgrade.status.rolledBack', 'Rolled back'),
    };
    return known[status] ?? status;
};
