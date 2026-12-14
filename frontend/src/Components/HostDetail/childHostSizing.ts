// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * Child host sizing (ROADMAP 28.32): vCPUs, memory and virtual disk size.
 *
 * Pure helpers over the form data and the server's sizing answer
 * (GET /virtualization/sizing).  The dialog uses them to prefill the
 * distribution's defaults, to warn on overcommit, and to refuse what the
 * server would refuse anyway -- the server checks everything again, so these
 * are a convenience, never the check.  Memory and disk are typed in GiB; the
 * server keeps memory in MiB and disk in whole GiB.
 */
import type { TFunction } from 'i18next';

import type { ChildHost, ChildHostFormData, ChildHostSizing } from './hostDetailTypes';

export type SizingField = 'cpus' | 'memory' | 'disk';

export interface SizingFieldCheck {
    error?: string;
    warning?: string;
}

export type SizingChecks = Partial<Record<SizingField, SizingFieldCheck>>;

type SizingFormFields = Pick<ChildHostFormData, 'cpus' | 'memoryGib' | 'diskGib'>;

const MIB_PER_GIB = 1024;

/** MiB as GiB text: 2048 -> "2", 1536 -> "1.5". */
export const mibToGibText = (mib: number): string =>
    String(Math.round((mib / MIB_PER_GIB) * 100) / 100);

/** The form values the distribution's defaults call for ('' where none). */
export const sizingDefaults = (sizing: ChildHostSizing): SizingFormFields => ({
    cpus: sizing.supported.cpus && sizing.defaults.cpus != null ? String(sizing.defaults.cpus) : '',
    memoryGib: sizing.supported.memory && sizing.defaults.memory_mb != null
        ? mibToGibText(sizing.defaults.memory_mb)
        : '',
    diskGib: sizing.supported.disk && sizing.defaults.disk_gb != null ? String(sizing.defaults.disk_gb) : '',
});

/** undefined when empty, NaN when not a number. */
const readNumber = (text: string | undefined): number | undefined => {
    const trimmed = (text ?? '').trim();
    if (!trimmed) {
        return undefined;
    }
    // Two flat patterns, not /^\d+(\.\d+)?$/: security/detect-unsafe-regex
    // refuses a quantified group holding a quantifier.
    return /^\d+$/.test(trimmed) || /^\d+\.\d+$/.test(trimmed) ? Number(trimmed) : Number.NaN;
};

const checkCpus = (t: TFunction, text: string | undefined, sizing: ChildHostSizing): SizingFieldCheck => {
    const value = readNumber(text);
    if (value === undefined) {
        return {};
    }
    const { cpus: min } = sizing.minimums;
    const { cpus: max } = sizing.maximums;
    if (!Number.isInteger(value)) {
        return { error: t('hostDetail.childHostSizingCpusWhole', 'vCPUs must be a whole number') };
    }
    if ((min != null && value < min) || (max != null && value > max)) {
        return {
            error: t('hostDetail.childHostSizingCpusRange', 'vCPUs must be between {{min}} and {{max}}', { min, max }),
        };
    }
    const hostCpus = sizing.host.cpus;
    if (hostCpus != null && value > hostCpus) {
        return {
            warning: t(
                'hostDetail.childHostSizingCpusOvercommit',
                'More vCPUs than the parent host has ({{cpus}}): its processors will be overcommitted',
                { cpus: hostCpus },
            ),
        };
    }
    return {};
};

const checkMemory = (t: TFunction, text: string | undefined, sizing: ChildHostSizing): SizingFieldCheck => {
    const value = readNumber(text);
    if (value === undefined) {
        return {};
    }
    const mib = Math.round(value * MIB_PER_GIB);
    const min = sizing.minimums.memory_mb ?? 1;
    const max = sizing.maximums.memory_mb ?? Number.MAX_SAFE_INTEGER;
    if (Number.isNaN(value) || mib < min || mib > max) {
        return {
            error: t('hostDetail.childHostSizingMemoryRange', 'Memory must be between {{min}} GiB and {{max}} GiB', {
                min: mibToGibText(min),
                max: mibToGibText(max),
            }),
        };
    }
    const hostMib = sizing.host.memory_mb;
    if (hostMib != null && mib > hostMib) {
        return {
            warning: t(
                'hostDetail.childHostSizingMemoryOvercommit',
                'More memory than the parent host has ({{memory}} GiB): its memory will be overcommitted',
                { memory: mibToGibText(hostMib) },
            ),
        };
    }
    return {};
};

const checkDisk = (t: TFunction, text: string | undefined, sizing: ChildHostSizing): SizingFieldCheck => {
    const value = readNumber(text);
    if (value === undefined) {
        return {};
    }
    const min = sizing.minimums.disk_gb ?? 1;
    const max = sizing.maximums.disk_gb ?? Number.MAX_SAFE_INTEGER;
    if (!Number.isInteger(value) || value < min || value > max) {
        return {
            error: t('hostDetail.childHostSizingDiskRange', 'Disk size must be a whole number of GiB between {{min}} and {{max}}', {
                min,
                max,
            }),
        };
    }
    const { disk_free_gb: free, disk_free_reliable: reliable, disk_path: path } = sizing.host;
    if (reliable && free != null && value > free) {
        return {
            error: t(
                'hostDetail.childHostSizingDiskTooBig',
                'Larger than the free space the parent host reports ({{free}} GiB at {{path}})',
                { free, path },
            ),
        };
    }
    return {};
};

/** Errors (block Create) and warnings (overcommit) for each shown field. */
export const checkSizing = (
    t: TFunction,
    formData: ChildHostFormData,
    sizing: ChildHostSizing | null,
): SizingChecks => {
    if (!sizing) {
        return {};
    }
    const checks: SizingChecks = {};
    if (sizing.supported.cpus) {
        checks.cpus = checkCpus(t, formData.cpus, sizing);
    }
    if (sizing.supported.memory) {
        checks.memory = checkMemory(t, formData.memoryGib, sizing);
    }
    if (sizing.supported.disk) {
        checks.disk = checkDisk(t, formData.diskGib, sizing);
    }
    return checks;
};

export const hasSizingError = (checks: SizingChecks): boolean =>
    Object.values(checks).some((check) => Boolean(check?.error));

/**
 * The sizing fields of the create request.  Only what the operator left
 * filled in travels; the server fills in defaults and refuses the rest.
 */
export const sizingRequestFields = (formData: ChildHostFormData): Record<string, string | number> => {
    const out: Record<string, string | number> = {};
    const cpus = readNumber(formData.cpus);
    if (cpus !== undefined && !Number.isNaN(cpus)) {
        out.cpus = cpus;
    }
    const memory = readNumber(formData.memoryGib);
    if (memory !== undefined && !Number.isNaN(memory)) {
        out.memory = `${Math.round(memory * MIB_PER_GIB)}M`;
    }
    const disk = readNumber(formData.diskGib);
    if (disk !== undefined && !Number.isNaN(disk)) {
        out.disk_size = `${disk}G`;
    }
    return out;
};

/** "Virtual CPUs: 2, Memory: 4 GiB, Disk: 20 GiB" for a child host row; '' when unset. */
export const formatChildSizing = (t: TFunction, child: ChildHost): string => {
    const parts: string[] = [];
    if (child.configured_cpus) {
        parts.push(t('hostDetail.childHostSizingCpusShort', 'Virtual CPUs: {{cpus}}', { cpus: child.configured_cpus }));
    }
    if (child.configured_memory_mb) {
        parts.push(t('hostDetail.childHostSizingMemoryShort', 'Memory: {{memory}} GiB', {
            memory: mibToGibText(child.configured_memory_mb),
        }));
    }
    if (child.configured_disk_gb) {
        parts.push(t('hostDetail.childHostSizingDiskShort', 'Disk: {{disk}} GiB', { disk: child.configured_disk_gb }));
    }
    return parts.join(', ');
};
