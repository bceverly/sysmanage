// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Agent mutual TLS settings (ROADMAP 25.10): the rollout mode and where the
// fleet stands.

import axiosInstance from './api';

export type AgentCertificateMode = 'off' | 'optional' | 'enforced';

export interface HostNotReady {
  id: string;
  fqdn: string;
  status: string;
}

export interface AgentCertificateFleet {
  approved: number;
  presenting: number;
  not_presenting: number;
  expiring: number;
  expired: number;
  not_ready: HostNotReady[];
}

export interface AgentCertificateSettings {
  mode: AgentCertificateMode;
  modes: AgentCertificateMode[];
  fleet: AgentCertificateFleet;
  /** 28.4: new installations enforce; an existing one is shown this. */
  recommended_mode?: AgentCertificateMode;
  /** "applied" (new installation, enforced), "existing", or null. */
  installation_default?: string | null;
  /** nginx has passed at least one valid agent certificate on. */
  certificates_received?: boolean;
  /** Did this request carry nginx's proxy secret: "ok", "not_sent" (the
   *  nginx site predates it), "not_configured" (no secret file); null in
   *  dev mode. */
  nginx_proxy_status?: 'ok' | 'not_sent' | 'not_configured' | null;
}

export interface CertificateRequestResult {
  requested: number;
  agent_too_old: HostNotReady[];
  failed: number;
}

const PATH = '/api/v1/agent-certificates';

export const agentCertificatesService = {
  async get(): Promise<AgentCertificateSettings> {
    return (await axiosInstance.get<AgentCertificateSettings>(PATH)).data;
  },

  /** 409 ``hosts_not_presenting`` when enforcing would cut hosts off; pass
   *  ``force`` once the operator has confirmed. */
  async setMode(mode: AgentCertificateMode, force = false): Promise<AgentCertificateSettings> {
    return (await axiosInstance.put<AgentCertificateSettings>(PATH, { mode, force })).data;
  },

  /** 28.4: ask agents to request their certificate now and reconnect to
   *  present it.  No ids: every approved host not presenting one. */
  async requestCertificates(hostIds: string[] = []): Promise<CertificateRequestResult> {
    return (await axiosInstance.post<CertificateRequestResult>(`${PATH}/request`, { host_ids: hostIds })).data;
  },
};
