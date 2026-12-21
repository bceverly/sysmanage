// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import axiosInstance from './api';

export interface OpenBAOHealth {
  [key: string]: string;
}

export interface OpenBAOStatus {
  running: boolean;
  status: string;
  message: string;
  pid: number | null;
  server_url: string | null;
  health: OpenBAOHealth | null;
  recent_logs: string[];
  sealed: boolean | null;
  /** Automation secret values OpenBAO could not delete yet, retried by the
   * server (this tenant); null when unknown. */
  pending_secret_deletes?: number | null;
}

export interface OpenBAOConfig {
  enabled: boolean;
  url: string;
  mount_path: string;
  timeout: number;
  verify_ssl: boolean;
  dev_mode: boolean;
  has_token: boolean;
}

/** Whether OpenBAO needs attention, for the app-wide banner (GET
 * /openbao/health; users who may manage OpenBAO only).  ``problem`` is null
 * when nothing is wrong or OpenBAO is not configured. */
export type OpenBAOProblem = 'unreachable' | 'sealed' | 'pending_deletes';

export interface OpenBAOHealthSummary {
  configured: boolean;
  problem: OpenBAOProblem | null;
  reachable?: boolean;
  sealed?: boolean | null;
  pending_secret_deletes?: number | null;
  /** Codes of the features that need OpenBAO on this server. */
  affected?: string[];
}

export interface OpenBAOOperationResult {
  success: boolean;
  message: string;
  status: OpenBAOStatus;
  output?: string;
  error?: string;
}

class OpenBAOService {
  async getStatus(): Promise<OpenBAOStatus> {
    const response = await axiosInstance.get('/api/v1/openbao/status');
    return response.data;
  }

  async getHealth(): Promise<OpenBAOHealthSummary> {
    const response = await axiosInstance.get('/api/v1/openbao/health');
    return response.data;
  }

  async getConfig(): Promise<OpenBAOConfig> {
    const response = await axiosInstance.get('/api/v1/openbao/config');
    return response.data;
  }

  async start(): Promise<OpenBAOOperationResult> {
    const response = await axiosInstance.post('/api/v1/openbao/start');
    return response.data;
  }

  async stop(): Promise<OpenBAOOperationResult> {
    const response = await axiosInstance.post('/api/v1/openbao/stop');
    return response.data;
  }

  async seal(): Promise<OpenBAOOperationResult> {
    const response = await axiosInstance.post('/api/v1/openbao/seal');
    return response.data;
  }

  async unseal(): Promise<OpenBAOOperationResult> {
    const response = await axiosInstance.post('/api/v1/openbao/unseal');
    return response.data;
  }
}

export const openBAOService = new OpenBAOService();