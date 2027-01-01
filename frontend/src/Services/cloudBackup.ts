// Copyright (c) 2024-2027 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// iCloud Photos to local (ROADMAP 24.12, Community).  Runs on the backup
// target's storage host only.  An account's password goes to the server once,
// which puts it in OpenBAO; it never comes back.

import axiosInstance from "./api";

export type CloudAccountStatus =
  | "new"
  | "ok"
  | "running"
  | "waiting_code"
  | "needs_sign_in"
  | "cooling_down"
  | "failed";

export interface CloudRun {
  id: string;
  account_id: string | null;
  kind?: CloudKindName | null;
  action: "enable" | "connect" | "download" | "reconcile" | "libraries" | "remove" | "check" | "export";
  status: "queued" | "running" | "waiting_code" | "ok" | "failed" | "needs_sign_in";
  queued_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  requested_by: string | null;
  progress: { phase?: string; downloaded?: number | null; present?: number | null; failed?: number | null; line?: string | null } | null;
  message: string | null;
  reason: string | null;
  detail: string | null;
  duration: number | null;
  exit_code: number | null;
  downloaded: number | null;
  present: number | null;
  failed: number | null;
  bytes: number | null;
  waiting_code: boolean;
}

/** 27.5: what an iCloud account brings home beside Photos. */
export type CloudKindName = "drive" | "contacts" | "calendars" | "notes";
export const CLOUD_KINDS: CloudKindName[] = ["drive", "contacts", "calendars", "notes"];

export interface CloudKind {
  kind: CloudKindName;
  enabled: boolean;
  interval_hours: number;
  window_start_hour: number | null;
  status: CloudAccountStatus;
  ready: boolean;
  retry_at: string | null;
  state_message: string | null;
  session_created_at: string | null;
  session_expires_at: string | null;
  session_expiring: boolean;
  directory: string | null;
  /** Notes only: "cloud" (from iCloud itself, the default) or "mac" (a
   *  managed Mac exports them, the fallback).  Absent before this release. */
  notes_source?: "cloud" | "mac" | null;
  export_host_id: string | null;
  export_host: string | null;
  last_good_at: string | null;
  items_local: number | null;
  bytes_local: number | null;
  details: { collections?: string[]; locked?: number; notes?: number; unreadable?: number; [key: string]: unknown };
  run_requested: boolean;
  current_run: CloudRun | null;
  last_run: CloudRun | null;
}

export interface CloudKindSettings {
  enabled: boolean;
  interval_hours: number;
  window_start_hour: number | null;
  notes_source?: "cloud" | "mac";
  export_host_id?: string | null;
}

export interface CloudAccount {
  id: string;
  provider: string;
  apple_id: string;
  display_name: string;
  library: string;
  libraries: string[];
  password_set: boolean;
  password_set_at: string | null;
  app_password_set?: boolean;
  app_password_set_at?: string | null;
  /** 27.5; null for a kind that is off.  Absent from a server older than 27.5. */
  kinds?: Partial<Record<CloudKindName, CloudKind | null>>;
  dir_name: string;
  enabled: boolean;
  interval_hours: number;
  window_start_hour: number | null;
  until_found: number;
  status: CloudAccountStatus;
  state_message: string | null;
  /** Why the account needs someone, when the page words it itself:
   *  "apple_sign_in_busy" (Apple wants a new sign-in but refuses sign-ins
   *  for now; retry_at is then the time not to press Connect before).
   *  Absent from an older server. */
  state_reason?: string | null;
  session_created_at: string | null;
  session_expires_at: string | null;
  session_expiring: boolean;
  last_good_at: string | null;
  last_full_at: string | null;
  photos_local: number | null;
  bytes_local: number | null;
  run_requested: boolean;
  retry_at: string | null;
  current_run: CloudRun | null;
  last_run: CloudRun | null;
  created_at: string | null;
}

export interface CloudEnable {
  status: "running" | "ok" | "failed";
  reason: string | null;
  detail: string | null;
  tool_version: string | null;
  install_method: string | null;
  cloud_root: string | null;
  requested_by: string | null;
  requested_at: string | null;
  finished_at: string | null;
}

export interface CloudOverview {
  available: boolean;
  reason?: string;
  target?: { id: string; name: string; storage_path: string | null } | null;
  storage_host?: { id: string; fqdn: string } | null;
  support?: { supported: boolean | null; reason: string | null };
  enable?: CloudEnable | null;
  enabled?: boolean;
  /** 27.5: whether the storage host can run Drive ("drive"), Contacts /
   *  Calendars ("dav") and Notes from iCloud ("notes"), what Enable installed
   *  for them, the Macs for Notes from a Mac. */
  kind_support?: Partial<Record<"drive" | "dav" | "notes", { supported: boolean | null; reason: string | null }>>;
  tools?: Partial<Record<"rclone" | "vdirsyncer" | "pyicloud", { version?: string | null; method?: string | null; reason?: string | null; message?: string | null }>>;
  notes_macs?: { id: string; fqdn: string; supported: boolean | null; reason: string | null }[];
  accounts: CloudAccount[];
}

export interface CloudSummary {
  enabled: boolean;
  accounts: number;
  ok: number;
  running: number;
  needs_sign_in: number;
  failed: number;
  expiring: number;
}

export interface CloudAccountSettings {
  display_name: string;
  library: string;
  enabled: boolean;
  interval_hours: number;
  window_start_hour: number | null;
  until_found: number;
}

export interface CloudAccountCreate extends CloudAccountSettings {
  apple_id: string;
  /** The Apple ID password (Photos, Drive) and/or an app-specific password
   *  (Contacts, Calendars): at least one. */
  password?: string;
  app_password?: string;
}

export interface CloudAccountUpdate extends CloudAccountSettings {
  /** Only when it changes; omitted keeps the one in OpenBAO. */
  password?: string;
  app_password?: string;
}

const base = "/api/v1/backups/cloud";

export const getCloudOverview = async (): Promise<CloudOverview> =>
  (await axiosInstance.get<CloudOverview>(base)).data;

export const getCloudSummary = async (): Promise<CloudSummary> =>
  (await axiosInstance.get<CloudSummary>(`${base}/summary`)).data;

export const getCloudRuns = async (accountId?: string): Promise<CloudRun[]> =>
  (await axiosInstance.get<{ runs: CloudRun[] }>(`${base}/runs`, {
    params: accountId ? { account_id: accountId } : {},
  })).data.runs;

export const enableCloudBackup = async (): Promise<CloudOverview> =>
  (await axiosInstance.post<CloudOverview>(`${base}/enable`)).data;

export const createCloudAccount = async (body: CloudAccountCreate): Promise<CloudAccount> =>
  (await axiosInstance.post<CloudAccount>(`${base}/accounts`, body)).data;

export const updateCloudAccount = async (id: string, body: CloudAccountUpdate): Promise<CloudAccount> =>
  (await axiosInstance.put<CloudAccount>(`${base}/accounts/${id}`, body)).data;

export const deleteCloudAccount = async (id: string): Promise<void> => {
  await axiosInstance.delete(`${base}/accounts/${id}`);
};

export const connectCloudAccount = async (id: string): Promise<CloudRun> =>
  (await axiosInstance.post<CloudRun>(`${base}/accounts/${id}/connect`)).data;

export const listCloudLibraries = async (id: string): Promise<CloudRun> =>
  (await axiosInstance.post<CloudRun>(`${base}/accounts/${id}/libraries`)).data;

export const runCloudAccountNow = async (id: string): Promise<CloudAccount> =>
  (await axiosInstance.post<CloudAccount>(`${base}/accounts/${id}/run-now`)).data;

export const sendCloudCode = async (runId: string, code: string): Promise<CloudRun> =>
  (await axiosInstance.post<CloudRun>(`${base}/runs/${runId}/code`, { code })).data;

// --- 27.5: Drive, Contacts, Calendars and Notes ---------------------------------

const kindPath = (id: string, kind: CloudKindName): string => `${base}/accounts/${id}/kinds/${kind}`;

export const setCloudKind = async (id: string, kind: CloudKindName, body: CloudKindSettings): Promise<CloudAccount> =>
  (await axiosInstance.put<CloudAccount>(kindPath(id, kind), body)).data;

export const turnCloudKindOff = async (id: string, kind: CloudKindName): Promise<CloudAccount> =>
  (await axiosInstance.delete<CloudAccount>(kindPath(id, kind))).data;

/** Drive: sign in (two-factor).  Contacts / Calendars / Notes: check. */
export const connectCloudKind = async (id: string, kind: CloudKindName): Promise<CloudRun> =>
  (await axiosInstance.post<CloudRun>(`${kindPath(id, kind)}/connect`)).data;

export const runCloudKindNow = async (id: string, kind: CloudKindName): Promise<CloudAccount> =>
  (await axiosInstance.post<CloudAccount>(`${kindPath(id, kind)}/run-now`)).data;
