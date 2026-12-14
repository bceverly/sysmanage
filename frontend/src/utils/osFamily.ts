// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// The host's OS as the server resolved it (backend/services/os_family.py,
// ROADMAP 28.16).  Every host view carries ``os_family``; pages read it here
// instead of matching platform_release strings of their own, which spelled
// the same OS ten different ways ("Red Hat Enterprise 9.4", "Rocky 9.5",
// "SLES 15.6") and disagreed about which ones they knew.

export type OsFamilyName =
  | 'debian' | 'ubuntu' | 'rhel' | 'fedora' | 'amazon' | 'suse' | 'alpine'
  | 'arch' | 'freebsd' | 'openbsd' | 'netbsd' | 'macos' | 'windows' | 'unknown';

export interface OsFamily {
  family: OsFamilyName;
  distro: string;
  version: string;
  package_manager: string | null;
  init_system: string | null;
  name: string;
  settings_keys: string[];
  is_linux: boolean;
  is_bsd: boolean;
}

export interface OsHostFields {
  platform?: string | null;
  platform_release?: string | null;
  os_family?: OsFamily | null;
}

const PLATFORM_FAMILIES: Record<string, OsFamilyName> = {
  windows: 'windows',
  macos: 'macos',
  darwin: 'macos',
  'mac os x': 'macos',
  freebsd: 'freebsd',
  openbsd: 'openbsd',
  netbsd: 'netbsd',
};

// The family, from the server's resolution when the host view has it.  An
// older server (or a cached host object) has none: then the platform alone
// says everything but which Linux, which is reported as 'unknown'.
export const familyOf = (host: OsHostFields | null | undefined): OsFamilyName => {
  if (host?.os_family?.family) {
    return host.os_family.family;
  }
  const platform = (host?.platform || '').trim().toLowerCase();
  if (platform.startsWith('win')) {
    return 'windows';
  }
  return PLATFORM_FAMILIES[platform] ?? 'unknown';
};

const LINUX_FAMILIES: ReadonlySet<OsFamilyName> = new Set<OsFamilyName>([
  'debian', 'ubuntu', 'rhel', 'fedora', 'amazon', 'suse', 'alpine', 'arch',
]);

export const isLinuxHost = (host: OsHostFields | null | undefined): boolean =>
  LINUX_FAMILIES.has(familyOf(host)) ||
  (host?.platform || '').toLowerCase() === 'linux';

// The scripts library's platform value ('linux', 'darwin', 'windows',
// 'freebsd', 'openbsd', 'netbsd') for a host.  Macs report "macOS", which the
// old matcher turned into 'linux' (28.16 G14).
export const scriptPlatformOf = (host: OsHostFields | null | undefined): string => {
  const family = familyOf(host);
  if (family === 'macos') {
    return 'darwin';
  }
  if (family === 'windows' || family === 'freebsd' || family === 'openbsd' || family === 'netbsd') {
    return family;
  }
  return 'linux';
};

export const isUbuntuFamily = (host: OsHostFields | null | undefined): boolean => {
  if (host?.os_family) {
    return host.os_family.distro === 'ubuntu';
  }
  return (host?.platform_release || '').toLowerCase().includes('ubuntu');
};

// Families whose agent can manage third-party repositories, and the keyword
// the repository dialog dispatches on.  Oracle Linux, Amazon Linux and SLES
// are left out: the agent's repository code does not know their os-release
// IDs yet (agent side of 28.16 G11).  OpenBSD has no such concept.
const REPO_KEYWORDS: Partial<Record<OsFamilyName, string>> = {
  ubuntu: 'Ubuntu',
  debian: 'Debian',
  fedora: 'Fedora',
  rhel: 'RHEL',
  suse: 'openSUSE',
  macos: 'macOS',
  freebsd: 'FreeBSD',
  netbsd: 'NetBSD',
  windows: 'Windows',
};
const REPO_UNSUPPORTED_DISTROS = new Set(['ol', 'sles', 'sled']);

export const supportsThirdPartyRepos = (host: OsHostFields | null | undefined): boolean => {
  const family = familyOf(host);
  if (!REPO_KEYWORDS[family]) {
    return false;
  }
  return !REPO_UNSUPPORTED_DISTROS.has(host?.os_family?.distro ?? '');
};

// The string the third-party repository dialog matches on: its keyword
// first ("RHEL", "openSUSE"), then what the host really is, so a Rocky host
// shows "RHEL (Rocky Linux 9.5)" and gets the COPR fields.
export const repoDialogOsName = (host: OsHostFields | null | undefined): string => {
  const keyword = REPO_KEYWORDS[familyOf(host)];
  const os = host?.os_family;
  if (!keyword || !os) {
    return host?.platform_release || host?.platform || '';
  }
  const full = `${os.name} ${os.version}`.trim();
  return full.startsWith(keyword) ? full : `${keyword} (${full})`;
};

// The first of the server's per-OS settings names that a table holds
// (antivirus defaults, default repositories): most specific first, then the
// family's, then the platform's.  Same rule as os_family.first_setting.
export const firstSettingKey = (
  host: OsHostFields | null | undefined,
  available: readonly string[],
): string | undefined => {
  const keys = host?.os_family?.settings_keys ?? [];
  const lowered = new Map(available.map((name) => [name.toLowerCase(), name]));
  for (const key of keys) {
    const found = lowered.get(key.toLowerCase());
    if (found) {
      return found;
    }
  }
  return undefined;
};

// Package-manager tab of the mirroring host picker: does this host natively
// run that package manager?
export const hostRunsPackageManager = (
  host: OsHostFields | null | undefined,
  manager: string,
): boolean => {
  const pm = host?.os_family?.package_manager;
  if (!pm) {
    return false;
  }
  return pm === manager || (manager === 'dnf' && pm === 'yum');
};
