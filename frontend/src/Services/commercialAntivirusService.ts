// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import axiosInstance from './api';

export interface CommercialAntivirusStatus {
  id: string;
  host_id: string;
  product_name: string | null;
  product_version: string | null;
  service_enabled: boolean | null;
  antispyware_enabled: boolean | null;
  antivirus_enabled: boolean | null;
  realtime_protection_enabled: boolean | null;
  full_scan_age: number | null;
  quick_scan_age: number | null;
  full_scan_end_time: string | null;
  quick_scan_end_time: string | null;
  signature_last_updated: string | null;
  signature_version: string | null;
  tamper_protection_enabled: boolean | null;
  // Several products per host (2026-12-02); absent from an older server.
  vendor?: 'defender' | 'crowdstrike' | 'sentinelone' | 'sophos' | 'trellix' | 'symantec' | null;
  position?: number;
  on_demand_scan?: boolean | null;
  mode?: 'normal' | 'passive' | 'edr_block' | 'reduced_functionality' | null;
  // Signature age (2026-12-20); absent from an older server.  The server
  // decides staleness (more than signature_max_age_days old).
  engine_version?: string | null;
  signature_age_days?: number | null;
  signature_stale?: boolean;
  signature_max_age_days?: number;
  created_at: string;
  last_updated: string;
}

export const getCommercialAntivirusStatus = async (hostId: string): Promise<CommercialAntivirusStatus | null> => {
  const response = await axiosInstance.get<CommercialAntivirusStatus | null>(`/api/v1/hosts/${hostId}/commercial-antivirus-status`);
  return response.data;
};

/** Every commercial product the host reported, the one protecting it first. */
export const getCommercialAntivirusProducts = async (hostId: string): Promise<CommercialAntivirusStatus[]> => {
  const response = await axiosInstance.get<CommercialAntivirusStatus[]>(`/api/v1/hosts/${hostId}/commercial-antivirus-products`);
  return Array.isArray(response.data) ? response.data : [];
};
