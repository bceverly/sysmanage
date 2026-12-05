// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// The Overview must not say all is clear before the cards have loaded
// (Bryan, 2026-12-05): a card still loading is pending, a card that failed
// to load is not, and pending markers never add to a tab's count.

import React from "react";
import { act, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { vi, beforeEach, describe, test, expect } from "vitest";

vi.mock("react-i18next", async () => {
  const { t } = await import("../TimeSync/_i18nMock");
  return { useTranslation: () => ({ t, i18n: { language: "en" } }) };
});
vi.mock("../../../hooks/useVisiblePolling", () => ({ useVisiblePolling: vi.fn() }));
vi.mock("../../../Components/CloudBackup/CloudBackupSection", () => ({ default: () => null }));
vi.mock("../../../Services/permissions", () => ({
  hasPermission: vi.fn().mockResolvedValue(true),
  SecurityRoles: { MANAGE_BACKUPS: "Manage Backups", RESTORE_FILES: "Restore Files" },
}));
vi.mock("../../../Services/backupRecovery", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../Services/backupRecovery")>()),
  listRecoveries: vi.fn().mockResolvedValue([]),
}));
vi.mock("../../../Services/backupCloudCopy", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../Services/backupCloudCopy")>()),
  getCloudCopies: vi.fn().mockResolvedValue({ available: false, licensed: false, copies: [], targets: [] }),
}));
vi.mock("../../../Services/backups", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../Services/backups")>()),
  getBackupOverview: vi.fn(),
  getRuns: vi.fn(),
  getEscrowStatus: vi.fn().mockResolvedValue({ applies: false, stale: false }),
  getBreakGlassInfo: vi.fn().mockResolvedValue({ available: false }),
}));

import { getBackupOverview, getRuns } from "../../../Services/backups";
import type { BackupHost, BackupOverview, BackupRun } from "../../../Services/backups";
import Backups from "../../../Pages/Backups";
import AttentionCard from "../../../Components/Backups/AttentionCard";
import BackupOverviewTab, { worstOnTab } from "../../../Components/Backups/BackupOverviewTab";
import {
  AttentionProvider, TabScope, useAttentionLoading, useAttentionStore, useTabCounts,
} from "../../../Components/Backups/backupAttention";
import type { AttentionReport } from "../../../Components/Backups/backupAttention";

const host = (over: Partial<BackupHost> = {}): BackupHost => ({
  host_id: "h1",
  fqdn: "web.lab",
  platform: "Linux",
  platform_release: "Ubuntu 26.04",
  equipped: true,
  reason: null,
  coverage: "full",
  policy: null,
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

// Nothing on it needs a look: one healthy host, no target warnings.
const healthy = (over: Partial<BackupOverview> = {}): BackupOverview => ({
  target: null,
  hosts: [host()],
  counts: { ok: 1 },
  restate_versions: [],
  ...over,
});

type Runs = { total: number; runs: BackupRun[] };

const deferred = () => {
  let resolve: (_value: Runs) => void = () => undefined;
  const promise = new Promise<Runs>(r => { resolve = r; });
  return { promise, resolve };
};

const page = () => render(<MemoryRouter initialEntries={["/backups"]}><Backups /></MemoryRouter>);

describe("the Backups page's Overview while cards load", () => {
  beforeEach(() => {
    localStorage.clear();
    vi.mocked(getBackupOverview).mockResolvedValue(healthy());
    vi.mocked(getRuns).mockResolvedValue({ total: 0, runs: [] });
  });

  test("says it is checking, not all clear, while a card is still loading", async () => {
    const runs = deferred();
    vi.mocked(getRuns).mockReturnValue(runs.promise);
    page();
    expect(await screen.findByTestId("backups-checking")).toBeInTheDocument();
    expect(screen.queryByTestId("backups-all-clear")).not.toBeInTheDocument();
    await act(async () => { runs.resolve({ total: 0, runs: [] }); });
    expect(await screen.findByTestId("backups-all-clear")).toBeInTheDocument();
    expect(screen.queryByTestId("backups-checking")).not.toBeInTheDocument();
  });

  test("the all-clear appears once every card has loaded with nothing to report", async () => {
    page();
    expect(await screen.findByTestId("backups-all-clear")).toBeInTheDocument();
    expect(screen.queryByTestId("backups-checking")).not.toBeInTheDocument();
  });

  test("a card that fails to load does not hold back the all-clear", async () => {
    vi.mocked(getRuns).mockRejectedValue(new Error("down"));
    page();
    expect(await screen.findByTestId("backups-all-clear")).toBeInTheDocument();
  });

  test("groups already reported show, with a note that others are loading", async () => {
    vi.mocked(getBackupOverview).mockResolvedValue(healthy({
      hosts: [host(), host({ host_id: "h2", fqdn: "bad.lab", status: "failed" })],
      counts: { ok: 1, failed: 1 },
    }));
    const runs = deferred();
    vi.mocked(getRuns).mockReturnValue(runs.promise);
    page();
    const hosts = await screen.findByTestId("backups-overview-hosts");
    expect(within(hosts).getByText(/Failed: 1|failed: 1/i)).toBeInTheDocument();
    expect(screen.getByTestId("backups-checking-more")).toBeInTheDocument();
    // the pending Jobs card adds nothing to any count
    expect(screen.getByTestId("backups-tab-hosts-count")).toHaveTextContent("1");
    expect(screen.getByTestId("backups-tab-overview-count")).toHaveTextContent("1");
    expect(screen.queryByTestId("backups-tab-jobs-count")).not.toBeInTheDocument();
    await act(async () => { runs.resolve({ total: 0, runs: [] }); });
    await waitFor(() => expect(screen.queryByTestId("backups-checking-more")).not.toBeInTheDocument());
  });
});

const Loading: React.FC<{ id: string; loading: boolean }> = ({ id, loading }) => {
  useAttentionLoading(id, loading);
  return null;
};

const Harness: React.FC<{ loading: boolean; mounted?: boolean }> = ({ loading, mounted = true }) => {
  const [reports, report] = useAttentionStore();
  return (
    <AttentionProvider report={report}>
      <TabScope tab="jobs">{mounted && <Loading id="jobs" loading={loading} />}</TabScope>
      <BackupOverviewTab reports={reports} onOpen={() => undefined} />
    </AttentionProvider>
  );
};

describe("useAttentionLoading", () => {
  test("pending until loaded, then all clear", async () => {
    const { rerender } = render(<Harness loading />);
    expect(await screen.findByTestId("backups-checking")).toBeInTheDocument();
    expect(screen.queryByTestId("backups-all-clear")).not.toBeInTheDocument();
    rerender(<Harness loading={false} />);
    expect(await screen.findByTestId("backups-all-clear")).toBeInTheDocument();
  });

  test("an unmounted card's marker is cleared", async () => {
    const { rerender } = render(<Harness loading />);
    await screen.findByTestId("backups-checking");
    rerender(<Harness loading mounted={false} />);
    expect(await screen.findByTestId("backups-all-clear")).toBeInTheDocument();
  });

  test("a card's marker and its own report under the same id coexist", async () => {
    const Both = () => {
      const [reports, report] = useAttentionStore();
      return (
        <AttentionProvider report={report}>
          <TabScope tab="restores">
            <Loading id="approvals" loading />
            <AttentionCard id="approvals" title="Approvals" items={[{ key: "a", severity: "warning", text: "2 waiting" }]} />
          </TabScope>
          <BackupOverviewTab reports={reports} onOpen={() => undefined} />
        </AttentionProvider>
      );
    };
    render(<Both />);
    const restores = await screen.findByTestId("backups-overview-restores");
    expect(within(restores).getByText(/2 waiting/)).toBeInTheDocument();
    expect(screen.getByTestId("backups-checking-more")).toBeInTheDocument();
  });

  test("outside the Backups page it does nothing", () => {
    expect(() => render(<Loading id="alone" loading />)).not.toThrow();
  });
});

describe("pending markers never count", () => {
  const pending = (tab: AttentionReport["tab"]): AttentionReport => ({ tab, title: "", items: [], pending: true });

  test("tab counts and badge colors ignore them", () => {
    const reports: Record<string, AttentionReport> = {
      "jobs#loading": pending("jobs"),
      "readiness#loading": pending("restores"),
      hosts: { tab: "hosts", title: "Hosts", items: [{ key: "failed", severity: "error", text: "x", count: 2 }] },
    };
    const { result } = renderHook(() => useTabCounts(reports));
    expect(result.current).toEqual({ overview: 2, hosts: 2, storage: 0, restores: 0, cloud: 0, jobs: 0 });
    expect(worstOnTab(reports, "jobs")).toBeNull();
    expect(worstOnTab(reports, "overview")).toBe("error");
  });
});
