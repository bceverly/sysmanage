// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// ROADMAP 28.16 (G24): release-upgrade labels and reasons, and the method
// vocabulary held to the backend's (which the agent's is held to in turn).

import { describe, expect, test } from 'vitest';
import type { TFunction } from 'i18next';

import {
    RELEASE_UPGRADE_METHODS,
    releaseUpgradeMethodLabel,
    releaseUpgradeReason,
    releaseUpgradeStatusText,
} from '../../utils/releaseUpgrade';

// Node's fs, loaded at run time (vitest runs in Node; the app's tsconfig has
// no Node types, and a literal 'node:fs' import would need them).
declare const process: { cwd(): string };
type ReadFile = (..._args: string[]) => string;
const readBackend = async (relative: string): Promise<string> => {
    const fsModule = 'node:fs';
    const fs = (await import(/* @vite-ignore */ fsModule)) as { readFileSync: ReadFile };
    return fs.readFileSync(`${process.cwd()}/../${relative}`, 'utf-8');
};

const t = ((key: string, def?: string, opts?: Record<string, string>) =>
    (def ?? key).replace(/\{\{(\w+)\}\}/g, (_m, name) => opts?.[name] ?? '')) as unknown as TFunction;

const row = (over = {}) => ({ eligible: false, reason: null, tool: null, platform: 'Linux', ...over });

describe('release upgrade vocabulary', () => {
    test('matches backend/services/release_upgrade_methods.py', async () => {
        const source = await readBackend('backend/services/release_upgrade_methods.py');
        const block = source.split('METHODS = (')[1].split(')')[0];
        const names = Array.from(block.matchAll(/"([^"]+)"/g), (match) => match[1]);
        expect(names).toEqual([...RELEASE_UPGRADE_METHODS]);
    });

    test('every method has its own label', () => {
        const labels = RELEASE_UPGRADE_METHODS.map((method) => releaseUpgradeMethodLabel(t, method));
        expect(new Set(labels).size).toBe(RELEASE_UPGRADE_METHODS.length);
        expect(labels.every((label, index) => label !== RELEASE_UPGRADE_METHODS[index])).toBe(true);
        expect(releaseUpgradeMethodLabel(t, null)).toBe('No release upgrade method');
    });
});

describe('releaseUpgradeReason', () => {
    test('an eligible host has no reason', () => {
        expect(releaseUpgradeReason(t, row({ eligible: true }))).toBeNull();
    });

    test('a missing tool is named', () => {
        expect(releaseUpgradeReason(t, row({ reason: 'missing_tool', tool: 'leapp (ELevate)' }))).toBe(
            'Requires leapp (ELevate), which is not installed on this host',
        );
    });

    test('the OS limits read as such', () => {
        expect(releaseUpgradeReason(t, row({ reason: 'rolling_release' }))).toMatch(/rolling release/);
        expect(releaseUpgradeReason(t, row({ reason: 'needs_volume_owner' }))).toMatch(/volume owner/);
        expect(releaseUpgradeReason(t, row({ reason: 'windows_server' }))).toMatch(/Windows Server/);
        expect(releaseUpgradeReason(t, row({ reason: 'no_in_place_upgrade' }))).toMatch(/in-place/);
        expect(releaseUpgradeReason(t, row({ reason: 'agent_outdated' }))).toMatch(/Upgrade the agent/);
        expect(releaseUpgradeReason(t, row({ reason: 'image_mode' }))).toMatch(/image-mode/);
        expect(releaseUpgradeReason(t, row({ reason: null }))).toMatch(/does not offer/);
    });

    test('job status words', () => {
        expect(releaseUpgradeStatusText(t, 'running')).toMatch(/reboots/);
        expect(releaseUpgradeStatusText(t, 'odd')).toBe('odd');
    });
});
