// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Commands a host refused by its own command policy: the agent's
// command_policy.allow, in its root-owned configuration file.  The server
// cannot change that setting; it only shows what the host turned away.

import axiosInstance from './api.js';

export interface RefusedCommand {
    timestamp: string | null;
    command_type: string;
    command_class: string;
    allowed_classes: string[];
}

export interface RefusedCommands {
    window_days: number;
    refusals: RefusedCommand[];
}

export const commandPolicyService = {
    async refusedCommands(hostId: string): Promise<RefusedCommands> {
        const res = await axiosInstance.get(
            `/api/v1/host/${encodeURIComponent(hostId)}/refused-commands`,
        );
        return res.data;
    },
};
