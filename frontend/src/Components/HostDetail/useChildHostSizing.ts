// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * Loads the sizing answer for the create dialog (ROADMAP 28.32) and prefills
 * the distribution's defaults whenever the child type or distribution
 * changes.  A failed fetch (an older server, a network blip) leaves the
 * sizing section out; the server then applies its own defaults.
 */
import React, { useEffect, useState } from 'react';

import axiosInstance from '../../Services/api';
import { sizingDefaults } from './childHostSizing';
import type { ChildHostFormData, ChildHostSizing } from './hostDetailTypes';

export const useChildHostSizing = (
    hostId: string | undefined,
    open: boolean,
    childType: string,
    distribution: string,
    setFormData: React.Dispatch<React.SetStateAction<ChildHostFormData>>,
): ChildHostSizing | null => {
    const [sizing, setSizing] = useState<ChildHostSizing | null>(null);

    useEffect(() => {
        if (!open || !hostId || !childType) {
            setSizing(null);
            return undefined;
        }
        let canceled = false;
        // Nothing carried over from another type or distribution: until the
        // answer arrives (or if it never does) the server's defaults apply.
        setFormData((prev) => ({ ...prev, cpus: '', memoryGib: '', diskGib: '' }));
        const load = async () => {
            try {
                const response = await axiosInstance.get<ChildHostSizing>(
                    `/api/v1/host/${hostId}/virtualization/sizing`,
                    { params: { child_type: childType, distribution } },
                );
                if (!canceled) {
                    setSizing(response.data);
                    setFormData((prev) => ({ ...prev, ...sizingDefaults(response.data) }));
                }
            } catch (error: unknown) {
                if (!canceled) {
                    console.error('Error fetching child host sizing:', error);
                    setSizing(null);
                }
            }
        };
        void load();
        return () => {
            canceled = true;
        };
    }, [hostId, open, childType, distribution, setFormData]);

    return sizing;
};
