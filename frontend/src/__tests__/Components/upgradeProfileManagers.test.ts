// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Every package manager is saved as no list, so managers added later are
// included too (Bryan, 2026-11-30: syspatch was never offered, and a full
// list saved earlier kept it out).

import { describe, expect, it } from 'vitest';
import { managersForSave } from '../../Components/UpgradeProfilesSettings';

describe('managersForSave', () => {
    const allButFirmware = ['apt', 'dnf', 'yum', 'zypper', 'pacman', 'apk', 'pkg', 'freebsd-update', 'pkg_add',
        'syspatch', 'pkgin', 'snap', 'flatpak', 'homebrew', 'brew', 'macports', 'mac_app_store',
        'mas', 'winget', 'chocolatey', 'scoop', 'microsoft_store', 'Windows Update'];

    it('saves every manager but firmware as no list', () => {
        expect(managersForSave(allButFirmware)).toEqual([]);
    });

    it('keeps an explicit list when firmware is ticked (the engine applies fwupd only when named)', () => {
        expect(managersForSave([...allButFirmware, 'fwupd'])).toEqual([...allButFirmware, 'fwupd']);
    });

    it('saves none ticked as no list', () => {
        expect(managersForSave([])).toEqual([]);
    });

    it('keeps a real choice', () => {
        expect(managersForSave(['apt', 'snap'])).toEqual(['apt', 'snap']);
    });
});
