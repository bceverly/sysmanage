// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import axiosInstance from './api.js';

export interface GraylogHealthResponse {
    healthy: boolean;
    version?: string;
    cluster_id?: string;
    node_id?: string;
    error?: string;
    has_gelf_tcp?: boolean;
    gelf_tcp_port?: number;
    has_syslog_tcp?: boolean;
    syslog_tcp_port?: number;
    has_syslog_udp?: boolean;
    syslog_udp_port?: number;
    has_windows_sidecar?: boolean;
    windows_sidecar_port?: number;
}

export interface GraylogAttachmentResponse {
    is_attached: boolean;
    target_hostname: string | null;
    target_ip: string | null;
    mechanism: string | null;
    port: number | null;
    detected_at: string | null;
    updated_at: string | null;
}

export async function doCheckGraylogHealth(): Promise<GraylogHealthResponse> {
    const response = await axiosInstance.get('/api/v1/graylog/health');
    return response.data;
}

export async function doGetGraylogAttachment(hostId: string): Promise<GraylogAttachmentResponse> {
    const response = await axiosInstance.get(`/api/v1/host/${hostId}/graylog_attachment`);
    return response.data;
}

export interface GraylogAttachRequest {
    mechanism: string;
    graylog_server: string;
    port: number;
}

export async function doAttachToGraylog(hostId: string, request: GraylogAttachRequest): Promise<{ success: boolean; message: string }> {
    const response = await axiosInstance.post(`/api/v1/host/${hostId}/graylog/attach`, request);
    return response.data;
}

// 28.16 G8: whether this host can forward logs to Graylog, and how.
export interface GraylogEligibilityResponse {
    eligible: boolean;
    // unsupported_platform | engine_not_loaded, or null when eligible.
    reason: string | null;
    // The server's translated sentence for the reason.
    detail: string | null;
    // The mechanisms this host allows; null means all of them.
    mechanisms: string[] | null;
    engine_loaded: boolean;
}

export async function doGetGraylogEligibility(hostId: string): Promise<GraylogEligibilityResponse> {
    const response = await axiosInstance.get(`/api/v1/host/${hostId}/graylog_eligibility`);
    return response.data;
}
