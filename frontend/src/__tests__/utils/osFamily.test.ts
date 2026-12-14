// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// The UI reads the server's resolved OS (ROADMAP 28.16) instead of matching
// release strings.  Hosts below carry os_family exactly as
// backend/services/os_family.py:view returns it for real agent reports.

import { describe, expect, test } from 'vitest';
import {
    OsFamily,
    familyOf,
    firstSettingKey,
    hostRunsPackageManager,
    isLinuxHost,
    isUbuntuFamily,
    repoDialogOsName,
    scriptPlatformOf,
    supportsThirdPartyRepos,
} from '../../utils/osFamily';
import { hostMatchesPm } from '../../Components/repositoryMirroring/helpers';

const os = (over: Partial<OsFamily>): OsFamily => ({
    family: 'unknown',
    distro: '',
    version: '',
    package_manager: null,
    init_system: null,
    name: '',
    settings_keys: [],
    is_linux: false,
    is_bsd: false,
    ...over,
});

const rhel = {
    platform: 'Linux',
    platform_release: 'Red Hat Enterprise 9.4',
    os_family: os({
        family: 'rhel', distro: 'rhel', version: '9.4', package_manager: 'dnf',
        name: 'RHEL', settings_keys: ['RHEL', 'Red Hat Enterprise Linux', 'Red Hat', 'Red', 'Linux'],
        is_linux: true,
    }),
};
const rocky = {
    platform: 'Linux',
    platform_release: 'Rocky 9.5',
    os_family: os({
        family: 'rhel', distro: 'rocky', version: '9.5', package_manager: 'dnf',
        name: 'Rocky Linux', settings_keys: ['Rocky Linux', 'Rocky', 'RHEL', 'Linux'], is_linux: true,
    }),
};
const sles = {
    platform: 'Linux',
    platform_release: 'SLES 15.6',
    os_family: os({ family: 'suse', distro: 'sles', version: '15.6', package_manager: 'zypper', name: 'SLES', is_linux: true }),
};
const leap = {
    platform: 'Linux',
    platform_release: 'openSUSE Leap 15.6',
    os_family: os({ family: 'suse', distro: 'opensuse-leap', version: '15.6', package_manager: 'zypper', name: 'openSUSE Leap', is_linux: true }),
};
const amazon = {
    platform: 'Linux',
    platform_release: 'Amazon 2023',
    os_family: os({ family: 'amazon', distro: 'amzn', version: '2023', package_manager: 'dnf', name: 'Amazon Linux', is_linux: true }),
};
const ubuntu = {
    platform: 'Linux',
    platform_release: 'Ubuntu 24.04',
    os_family: os({ family: 'ubuntu', distro: 'ubuntu', version: '24.04', package_manager: 'apt', name: 'Ubuntu', is_linux: true }),
};
const mac = {
    platform: 'macOS',
    platform_release: 'Sequoia 15.6',
    os_family: os({ family: 'macos', distro: 'macos', version: '15.6.1', package_manager: 'brew', name: 'macOS' }),
};
const openbsd = {
    platform: 'OpenBSD',
    platform_release: '7.9',
    os_family: os({ family: 'openbsd', distro: 'openbsd', version: '7.9', package_manager: 'pkg_add', name: 'OpenBSD', is_bsd: true }),
};

describe('familyOf', () => {
    test('the server family wins', () => {
        expect(familyOf(rocky)).toBe('rhel');
        expect(familyOf(mac)).toBe('macos');
    });

    test('without one, the platform still names the non-Linux OSes', () => {
        expect(familyOf({ platform: 'macOS' })).toBe('macos');
        expect(familyOf({ platform: 'Darwin' })).toBe('macos');
        expect(familyOf({ platform: 'Windows' })).toBe('windows');
        expect(familyOf({ platform: 'NetBSD' })).toBe('netbsd');
        expect(familyOf({ platform: 'Linux' })).toBe('unknown');
        expect(familyOf(null)).toBe('unknown');
    });

    test('isLinuxHost covers families and a bare Linux platform', () => {
        expect(isLinuxHost(rocky)).toBe(true);
        expect(isLinuxHost({ platform: 'Linux' })).toBe(true);
        expect(isLinuxHost(mac)).toBe(false);
    });
});

describe('scripts platform (G14)', () => {
    test('Macs are darwin', () => {
        expect(scriptPlatformOf(mac)).toBe('darwin');
        expect(scriptPlatformOf({ platform: 'macOS' })).toBe('darwin');
    });

    test('Linux families are linux and BSDs themselves', () => {
        expect(scriptPlatformOf(rocky)).toBe('linux');
        expect(scriptPlatformOf(openbsd)).toBe('openbsd');
        expect(scriptPlatformOf({ platform: 'Windows' })).toBe('windows');
    });
});

describe('Ubuntu Pro gate', () => {
    test('only Ubuntu itself', () => {
        expect(isUbuntuFamily(ubuntu)).toBe(true);
        expect(isUbuntuFamily(rocky)).toBe(false);
        expect(isUbuntuFamily({ platform_release: 'Ubuntu 22.04' })).toBe(true);
    });
});

describe('third-party repositories (G11)', () => {
    test('RHEL and its clones get the tab; the old matcher hid it', () => {
        expect(supportsThirdPartyRepos(rhel)).toBe(true);
        expect(supportsThirdPartyRepos(rocky)).toBe(true);
        expect(supportsThirdPartyRepos(leap)).toBe(true);
    });

    test('OSes the agent cannot manage repositories on do not', () => {
        expect(supportsThirdPartyRepos(openbsd)).toBe(false);
        expect(supportsThirdPartyRepos(sles)).toBe(false);
        expect(supportsThirdPartyRepos(amazon)).toBe(false);
    });

    test('the dialog name carries the keyword it dispatches on', () => {
        expect(repoDialogOsName(rocky)).toBe('RHEL (Rocky Linux 9.5)');
        expect(repoDialogOsName(ubuntu)).toBe('Ubuntu 24.04');
        expect(repoDialogOsName(leap)).toBe('openSUSE Leap 15.6');
        expect(repoDialogOsName(mac)).toBe('macOS 15.6.1');
        expect(repoDialogOsName({ platform: 'Linux', platform_release: 'Foo 1' })).toBe('Foo 1');
    });
});

describe('per-OS settings rows (G4)', () => {
    test('most specific name first, then the family, then Linux', () => {
        expect(firstSettingKey(rocky, ['RHEL', 'Rocky Linux'])).toBe('Rocky Linux');
        expect(firstSettingKey(rhel, ['Ubuntu', 'Linux'])).toBe('Linux');
        expect(firstSettingKey(rhel, ['rhel'])).toBe('rhel');
        expect(firstSettingKey(ubuntu, ['FreeBSD'])).toBeUndefined();
        expect(firstSettingKey({ platform: 'Linux' }, ['Linux'])).toBeUndefined();
    });
});

describe('mirroring host picker (G26)', () => {
    test('Amazon Linux and RHEL are dnf hosts, SLES zypper', () => {
        expect(hostMatchesPm(amazon, 'dnf')).toBe(true);
        expect(hostMatchesPm(rhel, 'dnf')).toBe(true);
        expect(hostMatchesPm(sles, 'zypper')).toBe(true);
        expect(hostMatchesPm(ubuntu, 'dnf')).toBe(false);
        expect(hostRunsPackageManager({ platform: 'Linux' }, 'apt')).toBe(false);
    });

    test('a host from an older server still matches by its release string', () => {
        expect(hostMatchesPm({ platform: 'Linux', platform_release: 'Ubuntu 24.04' }, 'apt')).toBe(true);
    });
});
