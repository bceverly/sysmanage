// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// More of iCloud (27.5): Drive, Contacts, Calendars and Notes beside Photos,
// each turned on separately; Drive's two-factor code relayed as Photos'; a
// refused app-specific password said plainly; Notes come from iCloud by
// default and from a Mac when chosen; an account may be added with only an
// app-specific password.

import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { vi, describe, test, expect, beforeEach } from "vitest";

vi.mock("react-i18next", async () => {
  const { t } = await import("../TimeSync/_i18nMock");
  return { useTranslation: () => ({ t, i18n: { language: "en" } }) };
});
vi.mock("../../../Services/permissions", () => ({
  hasPermission: vi.fn(() => Promise.resolve(true)),
  SecurityRoles: { MANAGE_CLOUD_BACKUPS: "Manage Cloud Backups" },
}));
vi.mock("../../../Services/cloudBackup", () => ({
  CLOUD_KINDS: ["drive", "contacts", "calendars", "notes"],
  getCloudOverview: vi.fn(),
  enableCloudBackup: vi.fn(),
  createCloudAccount: vi.fn(),
  updateCloudAccount: vi.fn(),
  deleteCloudAccount: vi.fn(),
  connectCloudAccount: vi.fn(),
  listCloudLibraries: vi.fn(),
  runCloudAccountNow: vi.fn(),
  sendCloudCode: vi.fn(),
  setCloudKind: vi.fn(),
  turnCloudKindOff: vi.fn(),
  connectCloudKind: vi.fn(),
  runCloudKindNow: vi.fn(),
}));

import {
  connectCloudAccount, connectCloudKind, createCloudAccount, getCloudOverview, sendCloudCode, setCloudKind,
} from "../../../Services/cloudBackup";
import CloudBackupSection from "../../../Components/CloudBackup/CloudBackupSection";

const RUN = {
  id: "k1", account_id: "a1", kind: "drive", action: "connect", status: "waiting_code",
  queued_at: null, started_at: null, finished_at: null, requested_by: null,
  progress: { phase: "waiting_code" }, message: null, reason: null, detail: null,
  duration: null, exit_code: null, downloaded: null, present: null, failed: null,
  bytes: null, waiting_code: true,
};
const KIND = {
  enabled: true, interval_hours: 24, window_start_hour: null, status: "ok", ready: true,
  retry_at: null, state_message: null, session_created_at: null, session_expires_at: null,
  session_expiring: false, directory: null, export_host_id: null, export_host: null,
  last_good_at: null, items_local: null, bytes_local: null, details: {},
  run_requested: false, current_run: null, last_run: null,
};
const ACCOUNT = {
  id: "a1", provider: "icloud", apple_id: "family@example.com", display_name: "Family",
  library: "PrimarySync", libraries: [], password_set: true, password_set_at: null,
  app_password_set: true, app_password_set_at: null,
  dir_name: "icloud-0000abcd", enabled: true, interval_hours: 24, window_start_hour: null,
  until_found: 50, status: "ok", state_message: null,
  session_created_at: "2026-11-04T19:43:52Z", session_expires_at: null, session_expiring: false,
  last_good_at: null, last_full_at: null, photos_local: null, bytes_local: null,
  run_requested: false, retry_at: null, current_run: null, last_run: null, created_at: null,
  kinds: { drive: null, contacts: null, calendars: null, notes: null },
};
const OVERVIEW = {
  available: true, target: { id: "t", name: "nas", storage_path: "/srv/backups" },
  storage_host: { id: "h", fqdn: "nas.lab" }, support: { supported: true, reason: null },
  enable: null, enabled: true,
  kind_support: { drive: { supported: true, reason: null }, dav: { supported: true, reason: null } },
  tools: {}, notes_macs: [{ id: "m1", fqdn: "macbookair.lab", supported: true, reason: null }],
  accounts: [ACCOUNT],
};

const withKinds = (kinds: Record<string, unknown>) =>
  ({ ...OVERVIEW, accounts: [{ ...ACCOUNT, kinds: { ...ACCOUNT.kinds, ...kinds } }] });

describe("CloudKindsPanel", () => {
  beforeEach(() => vi.clearAllMocks());

  test("turns Contacts on by itself, saying what it needs", async () => {
    vi.mocked(getCloudOverview).mockResolvedValue(OVERVIEW as never);
    vi.mocked(setCloudKind).mockResolvedValue(ACCOUNT as never);
    render(<CloudBackupSection onError={vi.fn()} />);
    fireEvent.click(await screen.findByTestId("cloud-kind-on-contacts"));
    expect(screen.getByText(/using an app-specific password/)).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("cloud-kind-save"));
    await waitFor(() => expect(setCloudKind).toHaveBeenCalledWith("a1", "contacts",
      { enabled: true, interval_hours: 24, window_start_hour: null }));
  });

  test("Notes come from iCloud by default, with no Mac", async () => {
    vi.mocked(getCloudOverview).mockResolvedValue(OVERVIEW as never);
    vi.mocked(setCloudKind).mockResolvedValue(ACCOUNT as never);
    render(<CloudBackupSection onError={vi.fn()} />);
    fireEvent.click(await screen.findByTestId("cloud-kind-on-notes"));
    expect(screen.getByText(/read from iCloud on the storage host/)).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("cloud-kind-save"));
    await waitFor(() => expect(setCloudKind).toHaveBeenCalledWith("a1", "notes",
      { enabled: true, interval_hours: 24, window_start_hour: null,
        notes_source: "cloud", export_host_id: null }));
  });

  test("Notes from a Mac cannot be saved without a Mac", async () => {
    vi.mocked(getCloudOverview).mockResolvedValue(OVERVIEW as never);
    render(<CloudBackupSection onError={vi.fn()} />);
    fireEvent.click(await screen.findByTestId("cloud-kind-on-notes"));
    fireEvent.change(screen.getByTestId("cloud-kind-notes-source"), { target: { value: "mac" } });
    expect(await screen.findByText(/needs Full Disk Access/)).toBeInTheDocument();
    expect(screen.getByTestId("cloud-kind-save")).toBeDisabled();
  });

  test("Advanced Data Protection points to the Mac", async () => {
    vi.mocked(getCloudOverview).mockResolvedValue(withKinds({
      notes: { ...KIND, kind: "notes", notes_source: "cloud", status: "failed", state_message: "x",
        last_run: { ...RUN, kind: "notes", action: "check", status: "failed",
          reason: "advanced_data_protection", waiting_code: false } },
    }) as never);
    render(<CloudBackupSection onError={vi.fn()} />);
    // Named twice: in the problems at the top and on its service's row.
    expect((await screen.findAllByText(/Advanced Data Protection on, so its notes/)).length).toBe(2);
    expect(screen.getByText("into icloud-0000abcd/notes")).toBeInTheDocument();
  });

  test("Notes waiting on a refused Photos sign-in say when to press Connect there", async () => {
    const future = new Date(Date.now() + 3 * 3600 * 1000).toISOString();
    vi.mocked(getCloudOverview).mockResolvedValue({ ...OVERVIEW, accounts: [{
      ...ACCOUNT, status: "needs_sign_in", state_reason: "apple_sign_in_busy", retry_at: future,
      kinds: { ...ACCOUNT.kinds, notes: { ...KIND, kind: "notes", notes_source: "cloud", status: "failed",
        state_message: "x", last_run: { ...RUN, kind: "notes", action: "download", status: "failed",
          reason: "apple_busy", waiting_code: false } } },
    }] } as never);
    vi.mocked(connectCloudAccount).mockResolvedValue({} as never);
    render(<CloudBackupSection onError={vi.fn()} />);
    // The problem line at the top and the Notes row.
    expect((await screen.findAllByText(/Press Connect on its Photos row once after .+ pressing sooner keeps/)).length).toBe(2);
    expect(screen.queryByText(/Apple is limiting requests/)).not.toBeInTheDocument();
  });

  test("Notes needing a sign-in send Connect to the account's Photos sign-in", async () => {
    // Notes copies the Photos sign-in; its own Check never asks Apple for a
    // code (production, 2026-12-19).
    vi.mocked(getCloudOverview).mockResolvedValue(withKinds({
      notes: { ...KIND, kind: "notes", notes_source: "cloud", status: "needs_sign_in", ready: false,
        state_message: "x", last_run: { ...RUN, kind: "notes", action: "check", status: "failed",
          reason: "session_expired", waiting_code: false } },
    }) as never);
    vi.mocked(connectCloudAccount).mockResolvedValue({} as never);
    render(<CloudBackupSection onError={vi.fn()} />);
    expect((await screen.findAllByText(/Press Connect on its Photos row/)).length).toBe(2);
    const connects = screen.getAllByRole("button", { name: "Connect" });
    connects.forEach(button => fireEvent.click(button));
    await waitFor(() => expect(connectCloudAccount).toHaveBeenCalledTimes(connects.length));
    expect(connectCloudAccount).toHaveBeenCalledWith("a1");
    expect(connectCloudKind).not.toHaveBeenCalled();
  });

  test("the Photos Connect stands out when Notes needs a sign-in, even while Apple limits Photos", async () => {
    // Production 2026-12-29: Photos "Waiting for Apple" kept its Connect a
    // faint text button, so the Notes message pointed at a button nobody saw.
    const overview = withKinds({
      notes: { ...KIND, kind: "notes", notes_source: "cloud", status: "needs_sign_in", ready: false, state_message: "x" },
    });
    overview.accounts[0] = { ...overview.accounts[0], status: "cooling_down",
      session_created_at: "2026-12-17T09:05:37Z", retry_at: "2026-12-29T17:34:27" } as never;
    vi.mocked(getCloudOverview).mockResolvedValue(overview as never);
    render(<CloudBackupSection onError={vi.fn()} />);
    const connect = await screen.findByTestId("cloud-photos-connect");
    expect(connect).toHaveClass("MuiButton-contained");
    expect(connect).not.toBeDisabled();
  });

  test("Run now is off while the account needs a new sign-in", async () => {
    const overview = withKinds({});
    overview.accounts[0] = { ...overview.accounts[0], status: "needs_sign_in",
      session_created_at: "2026-12-17T09:05:37Z" } as never;
    vi.mocked(getCloudOverview).mockResolvedValue(overview as never);
    render(<CloudBackupSection onError={vi.fn()} />);
    expect(await screen.findByTestId("cloud-photos-run-now")).toBeDisabled();
    expect(screen.getByTestId("cloud-photos-connect")).not.toBeDisabled();
  });

  test("the Photos Connect stays a quiet text button when nothing needs a sign-in", async () => {
    const overview = withKinds({});
    overview.accounts[0] = { ...overview.accounts[0], status: "ok", session_created_at: "2026-12-17T09:05:37Z" } as never;
    vi.mocked(getCloudOverview).mockResolvedValue(overview as never);
    render(<CloudBackupSection onError={vi.fn()} />);
    expect(await screen.findByTestId("cloud-photos-connect")).toHaveClass("MuiButton-text");
  });

  test("Notes can still be turned on when the storage host cannot read iCloud", async () => {
    vi.mocked(getCloudOverview).mockResolvedValue({
      ...OVERVIEW, kind_support: { ...OVERVIEW.kind_support, notes: { supported: false, reason: "missing_tool" } },
    } as never);
    render(<CloudBackupSection onError={vi.fn()} />);
    expect(await screen.findByText(/pyicloud is not installed on the storage host yet/)).toBeInTheDocument();
    expect(screen.getByTestId("cloud-kind-on-notes")).not.toBeDisabled();
  });

  test("relays Drive's two-factor code like Photos'", async () => {
    vi.mocked(getCloudOverview).mockResolvedValue(withKinds({
      drive: { ...KIND, kind: "drive", status: "waiting_code", current_run: RUN },
    }) as never);
    vi.mocked(sendCloudCode).mockResolvedValue(RUN as never);
    render(<CloudBackupSection onError={vi.fn()} />);
    fireEvent.click(await screen.findByTestId("cloud-kind-code-drive"));
    fireEvent.change(screen.getByTestId("cloud-code"), { target: { value: "654321" } });
    fireEvent.click(screen.getByText("Send code"));
    await waitFor(() => expect(sendCloudCode).toHaveBeenCalledWith("k1", "654321"));
  });

  test("says a refused app-specific password plainly, and Check runs again", async () => {
    vi.mocked(getCloudOverview).mockResolvedValue(withKinds({
      calendars: { ...KIND, kind: "calendars", status: "needs_sign_in", ready: false,
        state_message: "x",
        last_run: { ...RUN, kind: "calendars", action: "download", status: "needs_sign_in",
          reason: "app_password_rejected", waiting_code: false } },
    }) as never);
    vi.mocked(connectCloudKind).mockResolvedValue(RUN as never);
    render(<CloudBackupSection onError={vi.fn()} />);
    // Named twice: in the problems at the top and on its service's row.
    expect((await screen.findAllByText(/did not accept the app-specific password/)).length).toBe(2);
    fireEvent.click(screen.getByTestId("cloud-kind-connect-calendars"));
    await waitFor(() => expect(connectCloudKind).toHaveBeenCalledWith("a1", "calendars"));
  });

  test("warns before the Drive sign-in runs out", async () => {
    vi.mocked(getCloudOverview).mockResolvedValue(withKinds({
      drive: { ...KIND, kind: "drive", status: "needs_sign_in", session_expiring: true,
        session_created_at: "2026-11-01T00:00:00", session_expires_at: "2026-12-01T00:00:00" },
    }) as never);
    render(<CloudBackupSection onError={vi.fn()} />);
    expect(await screen.findByText(/The iCloud Drive sign-in ends/)).toBeInTheDocument();
  });

  test("an account can start with only an app-specific password", async () => {
    vi.mocked(getCloudOverview).mockResolvedValue({ ...OVERVIEW, accounts: [] } as never);
    vi.mocked(createCloudAccount).mockResolvedValue(ACCOUNT as never);
    render(<CloudBackupSection onError={vi.fn()} />);
    fireEvent.click(await screen.findByTestId("cloud-add"));
    fireEvent.change(screen.getByTestId("cloud-apple-id"), { target: { value: "a@example.com" } });
    fireEvent.change(screen.getByTestId("cloud-name"), { target: { value: "Mine" } });
    fireEvent.change(screen.getByTestId("cloud-app-password"), { target: { value: "abcd-efgh-ijkl-mnop" } });
    fireEvent.click(screen.getByText("Save"));
    await waitFor(() => expect(createCloudAccount).toHaveBeenCalledTimes(1));
    const body = vi.mocked(createCloudAccount).mock.calls[0][0];
    expect(body.app_password).toBe("abcd-efgh-ijkl-mnop");
    expect(body).not.toHaveProperty("password");
  });

  test("a storage host without the tool says so instead of offering it", async () => {
    vi.mocked(getCloudOverview).mockResolvedValue({
      ...OVERVIEW, kind_support: { drive: { supported: false, reason: "missing_tool" },
        dav: { supported: true, reason: null } },
    } as never);
    render(<CloudBackupSection onError={vi.fn()} />);
    expect(await screen.findByText(/rclone is not installed on the storage host yet/)).toBeInTheDocument();
    expect(screen.getByTestId("cloud-kind-on-drive")).toBeDisabled();
  });
});

// These tests read the cards' details, which start folded (AttentionCard).
beforeEach(() => { localStorage.setItem("sysmanage.backups.card.cloud-backup", "1"); });
