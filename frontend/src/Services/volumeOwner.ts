// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// A Mac's volume owner password (2026-12-20): Apple Silicon installs macOS
// updates and upgrades only with it.  The server keeps it in OpenBAO and
// never sends it back; these calls see only whether one is set.

import axiosInstance from './api';

export interface VolumeOwnerStatus {
    set: boolean;
    username?: string;
    set_at?: string | null;
    set_by?: string | null;
    last_sent_at?: string | null;
    /** The host is a Mac that needs one (Apple Silicon). */
    needed?: boolean;
    /** Why it could not be sent to the host now (no client certificate...). */
    key_problem?: string | null;
}

const path = (hostId: string): string => `/api/v1/updates/hosts/${encodeURIComponent(hostId)}/volume-owner`;

export const volumeOwnerService = {
    async get(hostId: string): Promise<VolumeOwnerStatus> {
        const response = await axiosInstance.get<VolumeOwnerStatus>(path(hostId));
        return response.data;
    },
    async set(hostId: string, username: string, password: string): Promise<VolumeOwnerStatus> {
        const response = await axiosInstance.put<VolumeOwnerStatus>(path(hostId), { username, password });
        return response.data;
    },
    async clear(hostId: string): Promise<VolumeOwnerStatus> {
        const response = await axiosInstance.delete<VolumeOwnerStatus>(path(hostId));
        return response.data;
    },
};
