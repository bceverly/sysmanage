// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// The macOS Full Disk Access profile (ROADMAP 28.17): a .mobileconfig an MDM
// deploys to grant restate and the agent's Python Full Disk Access, each by
// its identifier and SysManage's Team ID (backend/api/macos_full_disk_access.py).

import axiosInstance from './api';

const path = '/api/v1/macos/full-disk-access-profile';

export interface FullDiskAccessProgram {
    name: string;
    path: string;
    identifier: string;
    requirement: string;
}

export interface FullDiskAccessProfileInfo {
    /** The server serves the release's signed copy. */
    signed: boolean;
    team_id: string;
    filename: string;
    /** Where the signed copy goes on the server. */
    signed_path: string;
    programs: FullDiskAccessProgram[];
}

/** What the agent's read-only probe says (sysmanage-agent core/full_disk_access.py). */
export interface FullDiskAccessReport {
    state: 'granted' | 'denied' | 'unknown';
    /** The interpreter a grant must name. */
    program?: string;
}

export const getFullDiskAccessProfileInfo = async (): Promise<FullDiskAccessProfileInfo> =>
    (await axiosInstance.get<FullDiskAccessProfileInfo>(`${path}/info`)).data;

export const downloadFullDiskAccessProfile = async (): Promise<{ blob: Blob; name: string }> => {
    const response = await axiosInstance.get(path, { responseType: 'blob' });
    const disposition = String(response.headers?.['content-disposition'] ?? '');
    const match = /filename="([^"]+)"/.exec(disposition);
    return { blob: response.data as Blob, name: match?.[1] ?? 'SysManage-Full-Disk-Access.mobileconfig' };
};

/** Save the profile in the browser's downloads. */
export const saveFullDiskAccessProfile = async (): Promise<void> => {
    const { blob, name } = await downloadFullDiskAccessProfile();
    const url = globalThis.URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = name;
    document.body.appendChild(link);
    link.click();
    link.remove();
    globalThis.URL.revokeObjectURL(url);
};
