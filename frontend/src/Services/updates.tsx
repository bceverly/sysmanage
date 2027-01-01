// Copyright (c) 2024-2027 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import axiosInstance from './api.js';
import type { WindowsInsiderInfo } from '../Components/WindowsInsiderBadge';
import type { VolumeOwnerStatus } from './volumeOwner';

export interface UpdateStatsSummary {
  total_hosts: number;
  hosts_with_updates: number;
  total_updates: number;
  security_updates: number;
  system_updates: number;
  application_updates: number;
  os_upgrades: number;
}

/** One host of an update request and the packages chosen on it. */
export interface UpdateTarget {
  host_id: string;
  package_names?: string[];
  package_managers?: string[];
}

export interface PackageUpdate {
  id: string;
  host_id: string;
  hostname: string;
  package_name: string;
  current_version: string | null;
  available_version: string;
  package_manager: string;
  source: string | null;
  is_security_update: boolean;
  is_system_update: boolean;
  requires_reboot: boolean;
  update_size_bytes: number | null;
  status: string;
  detected_at: string;
  last_checked_at: string;
  // Sent to its host and not yet answered: what the host's agent is busy with.
  waiting?: UpdateWaiting;
  // The newest update of this package on this host failed: the agent's reason.
  last_failure?: UpdateFailure | null;
}

export interface UpdateFailure {
  error: string;
  at: string;
  to_version: string;
}

export interface UpdateWaitingTask {
  command_type: string;
  command_id: string | null;
  started_at: string | null;
}

export interface UpdateWaiting {
  running: UpdateWaitingTask | null;
  reported: boolean;
}

export interface UpdatesResponse {
  updates: PackageUpdate[];
  total_count: number;
  limit: number;
  offset: number;
}

export interface HostUpdatesResponse {
  host_id: string;
  hostname: string;
  updates: PackageUpdate[];
  total_updates: number;
  security_updates: number;
  system_updates: number;
  application_updates: number;
}

export interface UpdateResultsResponse {
  total_hosts: number;
  hosts_with_updates: number;
  total_updates: number;
  security_updates: number;
  system_updates: number;
  application_updates: number;
  results: Record<string, unknown>;
}

export interface OSUpgradeResponse {
  id: string;
  host_id: string;
  host_fqdn: string;
  host_platform: string;
  // A Windows Insider host: Windows Update offers it preview builds.
  host_windows_insider?: WindowsInsiderInfo | null;
  package_name: string;
  current_version: string;
  available_version: string;
  package_manager: string;
  update_type: string;
  requires_reboot: boolean;
  size_bytes: number | null;
  discovered_at: string | null;
}

export interface OSUpgradesListResponse {
  os_upgrades: OSUpgradeResponse[];
  total_count: number;
  hosts_with_upgrades: number;
}

export interface OSUpgradeSummary {
  total_hosts: number;
  hosts_with_os_upgrades: number;
  total_os_upgrades: number;
  os_upgrades_by_type: Record<string, number>;
}

// A release-upgrade job (backend ReleaseUpgradeJob.to_dict).
export interface ReleaseUpgradeJob {
  id: string;
  host_id: string;
  method: string | null;
  from_version: string | null;
  to_version: string | null;
  // pending, scheduled, running, succeeded, failed or rolled_back; kept a
  // plain string so a status a newer server adds still type-checks.
  status: string;
  error_message: string | null;
  started_at: string | null;
  completed_at: string | null;
  created_at: string | null;
}

// One host's release-upgrade eligibility (GET /os-upgrades/hosts, 28.16 G24):
// the method its agent reports, whether it can run it, and why not.
export interface ReleaseUpgradeHost {
  host_id: string;
  fqdn: string;
  platform: string | null;
  os_name: string;
  method: string | null;
  eligible: boolean;
  reason: string | null;
  tool: string | null;
  current: string;
  targets: string[];
  needs_target: boolean;
  source: 'agent' | 'server';
  job: ReleaseUpgradeJob | null;
  /** Eligible, but nothing names a newer release (server, 2026-12-20). */
  nothing_offered?: boolean;
  /** The package that provides the missing tool, when SysManage can install it. */
  install_package?: string | null;
  /** Apple Silicon: whether its volume owner password is set (2026-12-20). */
  volume_owner?: VolumeOwnerStatus | null;
  /** The host is a Windows Insider (backend/services/windows_insider.py). */
  windows_insider?: WindowsInsiderInfo | null;
}

class UpdatesService {

  async getUpdatesSummary(): Promise<UpdateStatsSummary> {
    try {
      const response = await axiosInstance.get('/api/v1/updates/summary');
      return response.data;
    } catch (error) {
      console.error('Failed to fetch updates summary:', error);
      throw error;
    }
  }

  async getAllUpdates(
    securityOnly?: boolean,
    systemOnly?: boolean,
    applicationOnly?: boolean,
    packageManager?: string,
    limit = 100,
    offset = 0
  ): Promise<UpdatesResponse> {
    try {
      const params = new globalThis.URLSearchParams();
      if (securityOnly) params.append('security_only', 'true');
      if (systemOnly) params.append('system_only', 'true');
      if (applicationOnly) params.append('application_only', 'true');
      if (packageManager) params.append('package_manager', packageManager);
      params.append('limit', limit.toString());
      params.append('offset', offset.toString());

      const response = await axiosInstance.get(`/api/v1/updates/?${params}`);
      return response.data;
    } catch (error) {
      console.error('Failed to fetch updates:', error);
      throw error;
    }
  }

  async getHostUpdates(
    hostId: string,
    packageManager?: string,
    securityOnly?: boolean,
    systemOnly?: boolean,
    applicationOnly?: boolean
  ): Promise<HostUpdatesResponse> {
    try {
      const params = new globalThis.URLSearchParams();
      if (packageManager) params.append('package_manager', packageManager);
      if (securityOnly) params.append('security_only', 'true');
      if (systemOnly) params.append('system_only', 'true');
      if (applicationOnly) params.append('application_only', 'true');

      const response = await axiosInstance.get(`/api/v1/updates/${hostId}?${params}`);
      return response.data;
    } catch (error) {
      console.error('Failed to fetch host updates:', error);
      throw error;
    }
  }

  async executeUpdates(hostIds: string[], packageNames: string[], packageManagers?: string[]): Promise<unknown> {
    try {
      const requestData = {
        host_ids: hostIds,
        package_names: packageNames,
        package_managers: packageManagers,
      };
      
      const response = await axiosInstance.post('/api/v1/updates/execute', requestData);
      return response.data;
    } catch (error) {
      console.error('Failed to execute updates:', error);
      throw error;
    }
  }

  /** A selection across hosts as ONE request, each host with its own
   *  packages: four-eyes counts its hosts (an answer of
   *  "awaiting_approval" means it waits for a second approver). */
  async executeUpdateTargets(targets: UpdateTarget[]): Promise<unknown> {
    const response = await axiosInstance.post('/api/v1/updates/execute', { targets });
    return response.data;
  }

  async getExecutionLog(hostId: string, limit = 50, offset = 0): Promise<unknown> {
    try {
      const params = new globalThis.URLSearchParams();
      params.append('limit', limit.toString());
      params.append('offset', offset.toString());

      const response = await axiosInstance.get(`/api/v1/updates/execution-log/${hostId}?${params}`);
      return response.data;
    } catch (error) {
      console.error('Failed to fetch execution log:', error);
      throw error;
    }
  }

  async getUpdateResults(): Promise<UpdateResultsResponse> {
    try {
      const response = await axiosInstance.get('/api/v1/updates/summary');
      // Return the actual response data which includes update results
      return response.data;
    } catch (error) {
      console.error('Failed to fetch update results:', error);
      throw error;
    }
  }

  // OS Upgrade Methods
  async getOSUpgrades(): Promise<OSUpgradesListResponse> {
    try {
      const response = await axiosInstance.get('/api/v1/updates/os-upgrades');
      return response.data;
    } catch (error) {
      console.error('Failed to fetch OS upgrades:', error);
      throw error;
    }
  }

  async getOSUpgradesSummary(): Promise<OSUpgradeSummary> {
    try {
      const response = await axiosInstance.get('/api/v1/updates/os-upgrades/summary');
      return response.data;
    } catch (error) {
      console.error('Failed to fetch OS upgrades summary:', error);
      throw error;
    }
  }

  async getReleaseUpgradeHosts(): Promise<ReleaseUpgradeHost[]> {
    const response = await axiosInstance.get('/api/v1/updates/os-upgrades/hosts');
    return response.data?.hosts ?? [];
  }

  async startReleaseUpgrade(hostId: string, toVersion?: string | null): Promise<ReleaseUpgradeJob> {
    const response = await axiosInstance.post(
      `/api/v1/updates/os-upgrades/hosts/${encodeURIComponent(hostId)}/release-upgrade`,
      { to_version: toVersion || null },
    );
    return response.data?.job;
  }

  /** Install the package that provides a host's missing release-upgrade
   *  tool (the server names it); the agent then reports again. */
  async installReleaseUpgradeTool(hostId: string): Promise<{ package: string; request_id?: string }> {
    const response = await axiosInstance.post(
      `/api/v1/updates/os-upgrades/hosts/${encodeURIComponent(hostId)}/install-tool`,
    );
    return response.data;
  }

  /** OS upgrades on many hosts as ONE request (see executeUpdateTargets). */
  async executeOSUpgradeTargets(targets: UpdateTarget[]): Promise<unknown> {
    const response = await axiosInstance.post('/api/v1/updates/execute-os-upgrades', { targets });
    return response.data;
  }

  async executeOSUpgrades(hostIds: string[], packageManagers?: string[]): Promise<unknown> {
    try {
      const requestData = {
        host_ids: hostIds,
        package_managers: packageManagers,
      };

      const response = await axiosInstance.post('/api/v1/updates/execute-os-upgrades', requestData);
      return response.data;
    } catch (error) {
      console.error('Failed to execute OS upgrades:', error);
      throw error;
    }
  }
}

export const updatesService = new UpdatesService();