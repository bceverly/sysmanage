// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// A tenant's own backup key (multi-tenant servers, Professional+ backup
// engine).  The tenant gives only the PUBLIC half; new repositories are
// encrypted to it, so the operator running the service cannot read them.
// Restoring them takes the tenant's secret key, by hand.

import axiosInstance from "./api";

const base = "/api/v1/backups/tenant-key";

export interface TenantKeyEscrow {
  recipient: string | null;
  saved_at: string | null;
  saved_by: string | null;
}

export interface TenantKey {
  id: string;
  fingerprint: string;
  kind: string;
  uid: string | null;
  public_key: string;
  saved_at: string | null;
  saved_by: string | null;
  retired_at: string | null;
  retired_by: string | null;
  escrow: TenantKeyEscrow | null;
}

export interface OperatorEscrowKey {
  fingerprint: string;
  uid: string | null;
  public_key: string;
}

export interface TenantKeyStatus {
  applies: boolean;
  multitenant?: boolean;
  key?: TenantKey | null;
  earlier_keys?: TenantKey[];
  hosts?: number;
  waiting?: number;
  operator_escrow?: OperatorEscrowKey | null;
  lost_key_risk?: boolean;
}

export const getTenantKey = async (): Promise<TenantKeyStatus> =>
  (await axiosInstance.get<TenantKeyStatus>(base)).data;

export const saveTenantKey = async (
  publicKey: string,
  lostKeyUnderstood: boolean,
): Promise<TenantKeyStatus> =>
  (await axiosInstance.put<TenantKeyStatus>(base, {
    public_key: publicKey,
    lost_key_understood: lostKeyUnderstood,
  })).data;

export const retireTenantKey = async (): Promise<TenantKeyStatus> =>
  (await axiosInstance.delete<TenantKeyStatus>(base)).data;

export const saveTenantKeyEscrow = async (sealedKey: string): Promise<TenantKeyStatus> =>
  (await axiosInstance.put<TenantKeyStatus>(`${base}/escrow`, { sealed_key: sealedKey })).data;

export const removeTenantKeyEscrow = async (): Promise<TenantKeyStatus> =>
  (await axiosInstance.delete<TenantKeyStatus>(`${base}/escrow`)).data;
