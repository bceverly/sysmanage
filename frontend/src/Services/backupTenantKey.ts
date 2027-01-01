// Copyright (c) 2024-2027 Bryan Everly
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
  key_host?: KeyHostView;
  switch_offers?: SwitchOffer[];
}

// The tenant's key host: one of its hosts that holds the secret key (put
// there by the tenant, as root), where restores, browsing, verification
// and drills of repositories on the tenant's key decrypt.
export interface KeyHostCandidate {
  id: string;
  fqdn: string;
  online: boolean;
}

export interface KeyHostView {
  candidates: KeyHostCandidate[];
  host: KeyHostCandidate | null;
  set_at?: string | null;
  set_by?: string | null;
  checked_at?: string | null;
  key_state?: string | null;
  key_ids?: string[];
  key_kind?: string | null;
  abilities?: string[];
  message?: string | null;
  matches?: boolean;
  ready?: boolean;
  reason?: string | null;
}

// A host moved with copy-then-switch that is still on keys the service
// holds: it can take the tenant's key in place (``reason`` null) or why not.
export interface SwitchOffer {
  host_id: string;
  fqdn: string | null;
  reason: string | null;
  // Sealed to the service's post-quantum key: moved by restate's
  // rekey --rewrap, which needs restate ``rewrap_version`` or later.
  rewrap?: boolean;
  rewrap_version?: string;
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

export const setKeyHost = async (hostId: string): Promise<TenantKeyStatus> =>
  (await axiosInstance.put<TenantKeyStatus>(`${base}/key-host`, { host_id: hostId })).data;

export const clearKeyHost = async (): Promise<TenantKeyStatus> =>
  (await axiosInstance.delete<TenantKeyStatus>(`${base}/key-host`)).data;

export const checkKeyHost = async (): Promise<TenantKeyStatus> =>
  (await axiosInstance.post<TenantKeyStatus>(`${base}/key-host/check`)).data;

export const switchToTenantKey = async (hostId: string): Promise<TenantKeyStatus> =>
  (await axiosInstance.post<TenantKeyStatus>(
    `/api/v1/host/${encodeURIComponent(hostId)}/backup-tenant-switch`, { confirm: true },
  )).data;

export const keyHostDrill = async (hostId: string): Promise<unknown> =>
  (await axiosInstance.post(`/api/v1/host/${encodeURIComponent(hostId)}/backup-key-host-drill`)).data;
