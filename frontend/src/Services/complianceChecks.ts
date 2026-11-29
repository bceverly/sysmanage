// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * One host's latest compliance results, for the advisor's check details
 * (Professional+: the compliance engine serves the route).
 */

import axiosInstance from './api';

export interface ComplianceCheckResult {
  rule_id: string;
  rule_name?: string | null;
  category?: string | null;
  benchmark?: string | null;
  severity?: string | null;
  description?: string | null;
  remediation?: string | null;
  status?: string | null;
  actual_value?: string | null;
  expected_value?: string | null;
}

export const getComplianceResults = async (hostId: string): Promise<ComplianceCheckResult[]> => {
  const response = await axiosInstance.get<{ results?: ComplianceCheckResult[] }>(
    `/api/v1/compliance/host/${hostId}/compliance-scan`,
  );
  return response.data?.results ?? [];
};
