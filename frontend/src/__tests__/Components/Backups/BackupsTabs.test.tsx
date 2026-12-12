// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import { render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { vi, beforeEach, describe, test, expect } from "vitest";

vi.mock("react-i18next", async () => {
  const { t } = await import("../TimeSync/_i18nMock");
  return { useTranslation: () => ({ t, i18n: { language: "en" } }) };
});
vi.mock("../../../hooks/useVisiblePolling", () => ({ useVisiblePolling: vi.fn() }));
// Cloud backup (24.12) has its own tests (CloudBackupSection.test.tsx).
vi.mock("../../../Components/CloudBackup/CloudBackupSection", () => ({ default: () => null }));
vi.mock("../../../Services/permissions", () => ({
  hasPermission: vi.fn().mockResolvedValue(true),
  SecurityRoles: { MANAGE_BACKUPS: "Manage Backups", RESTORE_FILES: "Restore Files" },
}));
vi.mock("../../../Services/backups", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../../Services/backups")>();
  return {
    ...actual,
    getBackupOverview: vi.fn(),
    getRuns: vi.fn(),
    backupNow: vi.fn(),
    getSnapshots: vi.fn(),
    restoreFiles: vi.fn(),
    getRun: vi.fn(),
    savePolicy: vi.fn(),
    bulkBackupNow: vi.fn(),
    clearRuns: vi.fn(),
    equipBackup: vi.fn(),
    bulkEquipBackup: vi.fn(),
    bulkSetupBackups: vi.fn(),
    recheckBackup: vi.fn(),
    getEscrowStatus: vi.fn().mockResolvedValue({ applies: false, stale: false }),
    getBreakGlassInfo: vi.fn().mockRejectedValue(new Error("not in this test")),
  };
});
// The page shows once every card has loaded (2026-12-12): these answer at once.
vi.mock("../../../Services/backupCloudCopy", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../Services/backupCloudCopy")>()),
  getCloudCopies: vi.fn().mockRejectedValue(new Error("not in this test")),
}));
vi.mock("../../../Services/backupRecovery", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../Services/backupRecovery")>()),
  listRecoveries: vi.fn().mockResolvedValue([]),
}));

import { getBackupOverview, getRuns } from "../../../Services/backups";
import { listRecoveries } from "../../../Services/backupRecovery";
import type { BackupHost, BackupOverview, BackupRun } from "../../../Services/backups";
import Backups from "../../../Pages/Backups";
import AttentionCard from "../../../Components/Backups/AttentionCard";
import BackupOverviewTab from "../../../Components/Backups/BackupOverviewTab";
import {
  AttentionProvider, TabScope, useAttentionStore,
} from "../../../Components/Backups/backupAttention";

const policy = {
  id: "p1",
  host_id: "h1",
  enabled: true,
  interval_hours: 24,
  window_start_hour: null,
  keep_last: 14,
  check_interval_days: 7,
  quiesce: false,
  quiesce_with: [],
  keep_paths: [],
  skip_paths: [],
  estimate_bytes: null,
  repository_bytes: 2048,
  configured: true,
  storage_configured: true,
  restate_version: "2.0.0.0",
  storage_restate_version: null,
};

const host = (over: Partial<BackupHost>): BackupHost => ({
  host_id: "h1",
  fqdn: "web.lab",
  platform: "Linux",
  platform_release: "Ubuntu 26.04",
  equipped: true,
  reason: null,
  coverage: "full",
  policy,
  status: "ok",
  last_capture: null,
  last_good_capture: null,
  last_check: null,
  running: null,
  capture_requested: false,
  next_due: null,
  snapshot_count: 3,
  first_fit: null,
  ...over,
});

const overview = (over: Partial<BackupOverview> = {}): BackupOverview => ({
  target: {
    id: "t1",
    name: "nas",
    host_mount_point: "/mnt/backups",
    storage_host_id: "h9",
    storage_hostname: "nas.lab",
    storage_path: "/srv/backups/restate",
    storage_reason: null,
    max_concurrent: 2,
    max_concurrent_verify: 1,
    seal_mode: "none",
    zfs_dataset: null,
    btrfs_snapshot_dir: null,
    storage_fs: { type: null, mount_point: null, btrfs_subvolume: null, checked_at: null },
    storage_status: null,
    warnings: ["not_sealed"],
    problem: false,
  },
  hosts: [
    host({}),
    host({
      host_id: "h2",
      fqdn: "old.lab",
      equipped: false,
      reason: "tool_outdated",
      status: "not_equipped",
      snapshot_count: 0,
    }),
    host({
      host_id: "h3",
      fqdn: "bare.lab",
      equipped: false,
      reason: "missing_tool",
      status: "not_equipped",
      policy: null,
      snapshot_count: 0,
    }),
  ],
  counts: { ok: 1, not_equipped: 2 },
  restate_versions: ["2.0.0.0"],
  ...over,
});

const run = (over: Partial<BackupRun>): BackupRun => ({
  id: "r1",
  policy_id: "p1",
  host_id: "h1",
  action: "check",
  status: "ok",
  exit_code: 0,
  queued_at: "2026-10-20T01:00:00",
  started_at: null,
  finished_at: "2026-10-20T01:05:00",
  snapshot: null,
  message: null,
  restate_version: "2.0.0.0",
  requested_by: "system",
  progress: null,
  result: null,
  check_label: null,
  ...over,
});


// The page shows once every card has loaded (2026-12-12); until then it is
// in the DOM but hidden, so role queries must wait for it.
const pageShown = () =>
  waitFor(() => expect(screen.getByTestId("backups-tab-overview")).toBeVisible());

const page = (url = "/backups") =>
  render(<MemoryRouter initialEntries={[url]}><Backups /></MemoryRouter>);
const selected = (name: string) =>
  expect(screen.getByTestId(`backups-tab-${name}`)).toHaveAttribute("aria-selected", "true");

describe("Backups page tabs (2026-12-03)", () => {
  beforeEach(() => {
    localStorage.clear();
    vi.mocked(getBackupOverview).mockResolvedValue(overview());
    vi.mocked(getRuns).mockResolvedValue({ total: 1, runs: [run({})] });
  });

  test("Overview is the default and shows only what needs a look, by tab", async () => {
    page();
    expect(await screen.findByTestId("backups-overview")).toBeInTheDocument();
    selected("overview");
    // two hosts cannot run restate yet (Hosts) and the target is not sealed (Storage)
    const hosts = screen.getByTestId("backups-overview-hosts");
    expect(within(hosts).getByText(/Not equipped: 2|not_equipped: 2/i)).toBeInTheDocument();
    expect(screen.getByTestId("backups-overview-storage")).toBeInTheDocument();
    expect(screen.queryByTestId("backups-overview-jobs")).not.toBeInTheDocument();
    // The badge counts hosts, not lines: "Not equipped: 2" is two (2026-12-04).
    expect(screen.getByTestId("backups-tab-hosts-count")).toHaveTextContent("2");
  });

  test("the tab comes from the URL, and Open moves to it", async () => {
    page("/backups?tab=storage");
    await pageShown();
    await waitFor(() => selected("storage"));
    expect(screen.getByTestId("backups-panel-storage")).toBeVisible();
    expect(screen.getByTestId("backups-panel-overview")).not.toBeVisible();
  });

  test("an Overview group's button opens its tab", async () => {
    page();
    await pageShown();
    const hosts = await screen.findByTestId("backups-overview-hosts");
    fireEvent.click(within(hosts).getByRole("button"));
    await waitFor(() => selected("hosts"));
    expect(screen.getByTestId("backups-panel-hosts")).toBeVisible();
  });

  test("nothing shows, not even a badge, until every card has loaded (2026-12-12)", async () => {
    let finish: (_rows: never[]) => void = () => undefined;
    vi.mocked(listRecoveries).mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
    page();
    expect(await screen.findByTestId("backups-settling")).toBeVisible();
    expect(screen.getByTestId("backups-tab-overview")).not.toBeVisible();
    finish([]);
    await pageShown();
    expect(screen.queryByTestId("backups-settling")).not.toBeInTheDocument();
  });

  test("an unknown tab in the URL falls back to the Overview", async () => {
    page("/backups?tab=nope");
    await screen.findByTestId("backups-overview");
    selected("overview");
  });

  test("with nothing to look at, the Overview says all is clear", async () => {
    vi.mocked(getBackupOverview).mockResolvedValue(overview({
      target: { ...overview().target!, warnings: [] },
      hosts: [host({})],
      counts: { ok: 1 },
    }));
    page();
    expect(await screen.findByTestId("backups-all-clear")).toBeInTheDocument();
    expect(screen.queryByTestId("backups-tab-hosts-count")).not.toBeInTheDocument();
  });
});

const Harness = () => {
  const [reports, report] = useAttentionStore();
  return (
    <AttentionProvider report={report}>
      <TabScope tab="restores">
        <AttentionCard id="approvals" title="Approvals"
          items={[{ key: "a", severity: "warning", text: "2 waiting" },
                  { key: "ok", severity: "success", text: "fine" }]} />
      </TabScope>
      <TabScope tab="jobs">
        <AttentionCard id="jobs" title="Recent jobs" flag={{ count: 3, severity: "error" }} />
      </TabScope>
      <BackupOverviewTab reports={reports} onOpen={() => undefined} />
    </AttentionProvider>
  );
};

describe("cards report what needs a look to the Overview", () => {
  test("items (not successes) and a flagged count arrive under their tab", async () => {
    render(<Harness />);
    const restores = await screen.findByTestId("backups-overview-restores");
    expect(within(restores).getByText(/2 waiting/)).toBeInTheDocument();
    expect(within(restores).queryByText(/fine/)).not.toBeInTheDocument();
    const jobs = screen.getByTestId("backups-overview-jobs");
    expect(within(jobs).getByText(/3 need a look/)).toBeInTheDocument();
  });

  test("a card rendered on its own reports nowhere and still renders", () => {
    render(<AttentionCard id="alone" title="Alone" items={[{ key: "x", severity: "error", text: "broken" }]} />);
    expect(screen.getByText("broken")).toBeInTheDocument();
  });
});
