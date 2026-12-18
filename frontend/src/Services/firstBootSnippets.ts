// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// First-boot enrollment snippets for customers' own images (ROADMAP 28.27).

import axiosInstance from './api';

export type SnippetKind = 'cloud_config' | 'powershell' | 'shell';
export type SnippetCredential = 'enrollment_token' | 'registration_key' | 'none';

export interface FirstBootContext {
  multitenant: boolean;
  server_url: string;
  recipe_source: 'engine' | 'database';
  families: string[];
  can_generate_token: boolean;
  credential: 'enrollment_token' | 'registration_key';
}

export interface GenerateTokenSpec {
  tenant_id?: string | null;
  label: string;
  expires_in_days?: number | null;
  /** 28.4: no lifetime means 30 days; "never" must be asked for. */
  never_expires?: boolean;
  max_uses?: number | null;
}

export interface FirstBootRequest {
  server_url?: string | null;
  enrollment_token?: string | null;
  registration_key?: string | null;
  generate?: GenerateTokenSpec | null;
}

export interface FirstBootSnippets {
  server_url: string;
  multitenant: boolean;
  credential: SnippetCredential;
  token: string | null;
  token_generated: boolean;
  requires_approval: boolean;
  recipe_source: 'engine' | 'database';
  families: string[];
  cloud_config: string;
  powershell: string;
  shell: string;
}

const PATH = '/api/v1/enrollment/first-boot-snippets';

export const firstBootSnippetsService = {
  async context(): Promise<FirstBootContext> {
    return (await axiosInstance.get<FirstBootContext>(`${PATH}/context`)).data;
  },

  async generate(body: FirstBootRequest): Promise<FirstBootSnippets> {
    return (await axiosInstance.post<FirstBootSnippets>(PATH, body)).data;
  },

  /** Audit-log a copy (the snippet carries a secret). */
  async copied(snippet: SnippetKind): Promise<void> {
    await axiosInstance.post(`${PATH}/copied`, { snippet });
  },
};
