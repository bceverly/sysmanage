// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Post-quantum key exchange (28.18): where the fleet stands, and the switch
// that refuses classical connections.  Installation-wide.

import axiosInstance from './api';

export interface PostQuantumHost {
  id: string;
  fqdn?: string | null;
  tls_status: 'classical' | 'unknown' | 'post_quantum';
  tls_group?: string | null;
  tls_library?: string | null;
  tenant_id?: string | null;
  /** Classical by policy: FIPS mode, which an agent upgrade does not change. */
  fips?: boolean;
  /** The post-quantum channel (28.23), as the server observed it. */
  pq_channel?: 'authenticated' | 'none' | null;
}

/** The post-quantum channel inside the agent connection (28.23). */
/** A host whose restate a proxy requiring post-quantum would refuse. */
export interface RestateClient {
    id: string;
    fqdn?: string | null;
    restate_version?: string | null;
    tenant_id?: string | null;
}

export interface PostQuantumChannel {
  offered: boolean;
  required: boolean;
  /** SHA-256 of the server's ML-DSA key: what agents pin. */
  key_sha256?: string | null;
}

/** A classical agent connection refused while they are refused (28.18). */
export interface PostQuantumRefusal {
  /** Set only when the agent's host id and token verified. */
  host_id?: string | null;
  verified: boolean;
  /** The host name the agent gave; a claim unless ``verified``. */
  name?: string | null;
  address?: string | null;
  path?: string | null;
  first_seen?: string | null;
  last_seen?: string | null;
  count: number;
}

/** One certificate of the chain this server's nginx presents (28.29). */
export interface CertificateInfo {
  subject: string;
  issuer: string;
  subject_cn?: string | null;
  issuer_cn?: string | null;
  issuer_org?: string | null;
  signature_algorithm: string;
  signature_family: 'classical' | 'post_quantum' | 'composite' | 'mtc' | 'unknown';
  signature_hash?: string | null;
  key: { family: string; type: string; bits?: number; curve?: string };
  not_after: string;
  days_left: number;
  self_signed: boolean;
  weaknesses: string[];
}

export interface ServerCertificateReport {
  source?: 'handshake' | 'handshake+file' | 'file' | null;
  leaf?: CertificateInfo;
  chain?: CertificateInfo[];
  strength?: 'classical' | 'post_quantum' | 'unknown';
  acme?: 'likely' | 'possible' | 'unlikely';
  weaknesses?: { position: number; code: string }[];
  checked_at?: string;
  error?: string | null;
}

/** A certificate vendor and its post-quantum status (the shipped list). */
export interface CertificateVendor {
  id: string;
  name: string;
  status: 'available' | 'announced' | 'preview' | 'none' | 'unknown';
  trust: 'public' | 'private';
  products: string;
  target_date?: string | null;
  url?: string | null;
  last_reviewed: string;
}

/** A connected agent that could not (or may not) validate ML-DSA. */
export interface CertificateAgent {
  id: string;
  fqdn?: string | null;
  tenant_id?: string | null;
  capability: 'cannot' | 'unknown';
  pq_channel?: string | null;
  tls_library?: string | null;
}

export type CertificateBannerKind = 'weak' | 'agents_first' | 'issuer_offers' | 'pq_available';

export interface ServerCertificateStatus {
  report: ServerCertificateReport | null;
  issuer_vendor: CertificateVendor | null;
  vendors: CertificateVendor[];
  available: CertificateVendor[];
  agents: { can: number; cannot: number; unknown: number; blocking: CertificateAgent[] };
  kind: CertificateBannerKind | null;
  /** sysmanage.yaml's security.server_certificate_banner (no UI switch). */
  banner: boolean;
  vendors_reviewed?: string | null;
}

export interface PostQuantumStatus {
  required: boolean;
  hosts: {
    post_quantum: number;
    classical: number;
    unknown: number;
    fips?: number;
    not_ready: PostQuantumHost[];
    channel_authenticated?: number;
    channel_none?: number;
    channel_unknown?: number;
    channel_not_ready?: PostQuantumHost[];
    restate_classical?: number;
    restate_not_ready?: RestateClient[];
  };
  server_tls_library?: string | null;
  server_capable?: boolean | null;
  /** This server runs in FIPS mode: post-quantum cannot be required. */
  server_fips?: boolean;
  /** sysmanage.yaml's security.post_quantum_in_fips: allowed anyway. */
  server_fips_override?: boolean;
  left_out: PostQuantumHost[];
  channel?: PostQuantumChannel | null;
  can_change: boolean;
  /** sysmanage.yaml's security.post_quantum_banner (no switch in the UI). */
  banner?: boolean;
  /** Classical agent connections refused in the last 7 days. */
  refused?: PostQuantumRefusal[];
  server_fqdn?: string | null;
  server_certificate?: ServerCertificateStatus | null;
}

export interface PostQuantumView {
  status: PostQuantumStatus;
  /** The key exchange THIS browser's connection negotiated, as nginx tells
   *  it; null with no nginx in front (a development server). */
  browserGroup: string | null;
}

const PATH = '/api/v1/security/post-quantum';
export const GROUP_HEADER = 'x-sysmanage-tls-group';

/** A hybrid ML-KEM group, by name or by IANA codepoint. */
export const isPostQuantumGroup = (group?: string | null): boolean => {
  if (!group) return false;
  const value = group.trim().toLowerCase();
  return value.includes('mlkem') || ['0x11eb', '0x11ec', '0x11ed'].includes(value);
};

/** Window event carrying every status the server returns, so the banner
 *  follows a change made on the settings card at once instead of at its next
 *  minute's check ("Clear the list" left the banner up, 2026-12-13). */
export const POST_QUANTUM_STATUS_EVENT = 'sysmanage:post-quantum-status';

const view = (response: { data: PostQuantumStatus; headers?: Record<string, unknown> }): PostQuantumView => {
  const header = response.headers?.[GROUP_HEADER];
  if (response.data?.hosts) {
    globalThis.dispatchEvent(new CustomEvent<PostQuantumStatus>(POST_QUANTUM_STATUS_EVENT, { detail: response.data }));
  }
  return { status: response.data, browserGroup: typeof header === 'string' && header ? header : null };
};

export const postQuantumService = {
  async get(): Promise<PostQuantumView> {
    return view(await axiosInstance.get<PostQuantumStatus>(PATH));
  },

  /** 409 ``hosts_not_ready`` until confirmed with ``force``; nginx answers
   *  426 when this browser's own connection is classical. */
  async require(force = false): Promise<PostQuantumView> {
    return view(await axiosInstance.post<PostQuantumStatus>(`${PATH}/require`, { force }));
  },

  async allow(): Promise<PostQuantumView> {
    return view(await axiosInstance.post<PostQuantumStatus>(`${PATH}/allow`));
  },

  /** 409 ``hosts_not_ready`` until confirmed with ``force``. */
  async requireChannel(force = false): Promise<PostQuantumView> {
    return view(await axiosInstance.post<PostQuantumStatus>(`${PATH}/require-channel`, { force }));
  },

  async allowWithoutChannel(): Promise<PostQuantumView> {
    return view(await axiosInstance.post<PostQuantumStatus>(`${PATH}/allow-channel`));
  },

  /** Send a host's agent the update (the one command the upgrade lane
   *  carries to a host without the channel).  Needs the Update Agent role. */
  async updateAgent(hostId: string): Promise<void> {
    await axiosInstance.post(`/api/v1/host/update-agent/${hostId}`);
  },

  /** Read this server's TLS certificate again now (administrators only). */
  async refreshCertificate(): Promise<PostQuantumView> {
    return view(await axiosInstance.post<PostQuantumStatus>('/api/v1/security/server-certificate/refresh'));
  },

  /** Forget the recorded refused connections (administrators only). */
  async clearRefused(): Promise<PostQuantumView> {
    return view(await axiosInstance.post<PostQuantumStatus>(`${PATH}/refused/clear`));
  },
};
