// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import api from './api';

export interface HostProcess {
    id: string;
    pid: number;
    parent_pid: number | null;
    process_name: string;
    username: string | null;
    status: string | null;
    cpu_percent: number | null;
    memory_percent: number | null;
    memory_rss_bytes: number | null;
    command_line: string | null;
    started_at: string | null;
    collected_at: string | null;
}

interface SimpleResult {
    result: boolean;
    message: string;
}

export const doGetHostProcesses = async (
    hostId: string,
): Promise<HostProcess[]> => {
    const response = await api.get<HostProcess[]>(
        `/api/v1/host/${hostId}/processes`,
    );
    return response.data;
};

export const doRefreshHostProcesses = async (
    hostId: string,
): Promise<SimpleResult> => {
    const response = await api.post<SimpleResult>(
        `/api/v1/host/${hostId}/processes/refresh`,
    );
    return response.data;
};

/**
 * Ask the agent to terminate ``pid``.  ``expectedName`` is the process name
 * the operator saw, and it is required: the agent refuses a kill without it,
 * and refuses one whose PID now belongs to a different process (PID reuse).
 */
export const doKillHostProcess = async (
    hostId: string,
    pid: number,
    options: { force?: boolean; expectedName: string },
): Promise<SimpleResult> => {
    const expectedName = (options?.expectedName ?? '').trim();
    if (!expectedName) {
        // Never sent: the server and the agent would refuse it anyway.
        throw new Error('A kill request needs the process name the operator saw');
    }
    const response = await api.post<SimpleResult>(
        `/api/v1/host/${hostId}/processes/${pid}/kill`,
        {
            force: options.force ?? false,
            expected_name: expectedName,
        },
    );
    return response.data;
};
