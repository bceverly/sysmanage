// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Clone a host's snapshot to a virtual machine (ROADMAP 27.2, Enterprise): the
// new VM enrolls as a NEW host on the hypervisor host picked; the source is
// never touched.  402 without the Enterprise engines.

import axiosInstance from './api';

const base = '/api/v1';

export interface CloneOptions {
  available: boolean;
  /** why no clone can be made of this host, when none can */
  refusal?: string | null;
  refusal_text?: string | null;
  snapshots?: string[];
  hypervisors?: { id: string; fqdn: string }[];
  defaults?: { name: string; network: string; iso_url: string };
}

export interface CloneRequest {
  snapshot: string;
  hypervisor_host_id: string;
  name: string;
  memory_mib?: number | null;
  vcpus?: number | null;
  network?: string | null;
  iso_url?: string | null;
  /** What is done to the source once the copy has reported in (27.2). */
  source_action?: 'leave' | 'shutdown' | 'wipe';
  wipe_source_id?: string | null;
  /** Migrate: a fresh capture of the live host first, then its clone. */
  fresh_capture?: boolean;
  /** The copy keeps the network its installer gave it, not the snapshot's. */
  keep_network?: boolean;
  /** Clone a snapshot that is not signed (refused otherwise, as a restore is). */
  acknowledge_unsigned?: boolean;
}

/** Started (``id`` is the storage host's run), or held for a second approver. */
export interface CloneAnswer {
  id?: string;
  status: string;
  name?: string;
  request_id?: string;
}

export const getCloneOptions = async (hostId: string): Promise<CloneOptions> =>
  (await axiosInstance.get<CloneOptions>(`${base}/host/${hostId}/backups/clone`)).data;

export const cloneToVm = async (hostId: string, body: CloneRequest): Promise<CloneAnswer> =>
  (await axiosInstance.post<CloneAnswer>(`${base}/host/${hostId}/backups/clone`, body)).data;
