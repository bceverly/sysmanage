// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Backups of hosts that are gone (ROADMAP 28.24): the list with its off-site
// status, a safe removal with an ordinary confirmation, a removal anyway
// behind the strong warning and the typed host name, and the scan that waits
// for a newer storage host.

import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { vi, describe, test, expect, beforeEach } from "vitest";

vi.mock("react-i18next", async () => {
  const { t } = await import("../TimeSync/_i18nMock");
  return { useTranslation: () => ({ t, i18n: { language: "en" } }) };
});
vi.mock("../../../Services/backupGone", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../../Services/backupGone")>();
  return {
    ...actual,
    getGoneBackups: vi.fn(),
    removeGoneBackups: vi.fn(),
    saveGoneSettings: vi.fn(),
    scanTargetRepositories: vi.fn(),
  };
});

import {
  getGoneBackups, removeGoneBackups, saveGoneSettings, scanTargetRepositories,
} from "../../../Services/backupGone";
import type { GoneEntry, GoneOverview } from "../../../Services/backupGone";
import BackupGoneHosts from "../../../Components/Backups/BackupGoneHosts";

const entry = (over: Partial<GoneEntry> = {}): GoneEntry => ({
  id: "g1", kind: "gone", reason: "deleted", host_id: "h1", fqdn: "old.lab", confirm_name: "old.lab",
  target_id: "t1", target: "NAS", repo_dir: "old.lab-1234abcd",
  repository_path: "/srv/backups/restate/old.lab-1234abcd", encrypted: false, confirmed: true,
  snapshot_count: 4, oldest_at: "2026-11-01T00:00:00", newest_at: "2026-12-01T00:00:00",
  newest_snapshot: "20261201T000000Z", bytes: 5_000_000, last_seen: null, since: "2026-12-10T00:00:00",
  holds: [], status: "kept", removal: null,
  offsite: { state: "none", copy: true, dataset: "tank/restate", covered: 0, total: 4, until: null, lock_verified: true },
  allowed: { blocked: null, safe: false, anyway: true },
  ...over,
});

const overview = (over: Partial<GoneOverview> = {}): GoneOverview => ({
  threshold_days: 30, expiry_days: 30, safe_rule: "all", four_eyes: false, needs: { restate: null, agent: null },
  repositories: [entry()], silent: [],
  targets: [{ id: "t1", name: "NAS", abilities: { list: true, destroy: true }, scan: null }],
  ...over,
});

describe("BackupGoneHosts", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(removeGoneBackups).mockResolvedValue({ status: "removing" });
  });

  test("lists a deleted host with its off-site status", async () => {
    vi.mocked(getGoneBackups).mockResolvedValue(overview());
    render(<BackupGoneHosts canManage />);
    expect(await screen.findByText("old.lab")).toBeInTheDocument();
    expect(screen.getByText("No snapshot is copied off-site")).toBeInTheDocument();
    expect(screen.getByText("Hosts that are gone with backups still on storage: 1")).toBeInTheDocument();
  });

  test("a removal anyway warns and needs the typed host name", async () => {
    vi.mocked(getGoneBackups).mockResolvedValue(overview());
    render(<BackupGoneHosts canManage />);
    fireEvent.click(await screen.findByText("Remove anyway"));
    expect(screen.getByTestId("gone-only-copy")).toHaveTextContent("This deletes the only copy of these backups.");
    const button = screen.getByText("Delete the only copy");
    expect(button).toBeDisabled();
    fireEvent.change(screen.getByTestId("gone-confirm-name"), { target: { value: "old.lab" } });
    expect(button).toBeEnabled();
    fireEvent.click(button);
    await waitFor(() => expect(removeGoneBackups).toHaveBeenCalledWith(
      expect.objectContaining({ id: "g1" }), "anyway", "old.lab"));
  });

  test("a safe removal is an ordinary confirmation", async () => {
    vi.mocked(getGoneBackups).mockResolvedValue(overview({
      repositories: [entry({
        allowed: { blocked: null, safe: true, anyway: true },
        offsite: { state: "all", copy: true, dataset: "tank/restate", covered: 4, total: 4,
          until: "2027-06-01T00:00:00", lock_verified: true },
      })],
    }));
    render(<BackupGoneHosts canManage />);
    fireEvent.click(await screen.findByText("Remove"));
    expect(screen.queryByTestId("gone-only-copy")).not.toBeInTheDocument();
    fireEvent.click(screen.getByText("Remove from storage"));
    await waitFor(() => expect(removeGoneBackups).toHaveBeenCalledWith(
      expect.objectContaining({ id: "g1" }), "safe", undefined));
  });

  test("four-eyes approval is announced in the dialog", async () => {
    vi.mocked(getGoneBackups).mockResolvedValue(overview({ four_eyes: true }));
    render(<BackupGoneHosts canManage />);
    fireEvent.click(await screen.findByText("Remove anyway"));
    expect(screen.getByText(/A second person with the Manage Backups role/)).toBeInTheDocument();
  });

  test("a storage host without the commands cannot remove or scan", async () => {
    vi.mocked(getGoneBackups).mockResolvedValue(overview({
      repositories: [entry({ allowed: { blocked: "needs_agent", safe: false, anyway: false } })],
      targets: [{ id: "t1", name: "NAS", abilities: { list: false, destroy: false }, scan: null }],
    }));
    render(<BackupGoneHosts canManage />);
    expect(await screen.findByText("Remove")).toBeDisabled();
    expect(screen.getByText("Scan storage")).toBeDisabled();
  });

  test("scan storage asks the storage host", async () => {
    vi.mocked(getGoneBackups).mockResolvedValue(overview({ repositories: [] }));
    vi.mocked(scanTargetRepositories).mockResolvedValue({ id: "s1", status: "queued" });
    render(<BackupGoneHosts canManage />);
    fireEvent.click(await screen.findByText("Scan storage"));
    await waitFor(() => expect(scanTargetRepositories).toHaveBeenCalledWith("t1"));
  });

  test("nothing for a viewer when nothing is left behind", async () => {
    vi.mocked(getGoneBackups).mockResolvedValue(overview({ repositories: [] }));
    const { container } = render(<BackupGoneHosts canManage={false} />);
    await waitFor(() => expect(getGoneBackups).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });

  test("a safe removal says how slow a cloud restore is", async () => {
    vi.mocked(getGoneBackups).mockResolvedValue(overview({
      repositories: [entry({
        allowed: { blocked: null, safe: true, anyway: true },
        offsite: { state: "all", copy: true, dataset: "tank/restate", covered: 4, total: 4,
          until: "2027-06-01T00:00:00", lock_verified: true },
      })],
    }));
    render(<BackupGoneHosts canManage />);
    fireEvent.click(await screen.findByText("Remove"));
    expect(screen.getByTestId("gone-cloud-caveat")).toHaveTextContent(/retrieved whole/);
  });

  test("a copy on another target counts and is named", async () => {
    vi.mocked(getGoneBackups).mockResolvedValue(overview({
      repositories: [
        entry({
          allowed: { blocked: null, safe: true, anyway: true },
          offsite: { state: "all", copy: false, dataset: null, covered: 4, total: 4, until: null,
            lock_verified: null, copies: [{ target_id: "t2", target: "Far NAS", repo_dir: "old", covered: 4 }] },
        }),
        entry({ id: "g2", copy_of: "g1", target: "Far NAS" }),
      ],
    }));
    render(<BackupGoneHosts canManage />);
    expect(await screen.findByText(/Copy on Far NAS: 4 of 4 snapshots/)).toBeInTheDocument();
    expect(screen.getByText("Off-site copy on Far NAS")).toBeInTheDocument();
    fireEvent.click(screen.getByText("Remove"));
    expect(screen.getByText(/The copies on other targets are not touched/)).toBeInTheDocument();
    expect(screen.queryByTestId("gone-cloud-caveat")).not.toBeInTheDocument();
  });

  test("a busy repository says to try again; a cut-off one to remove again", async () => {
    vi.mocked(getGoneBackups).mockResolvedValue(overview({
      repositories: [
        entry({ status: "failed", removal: { mode: "anyway", requested_by: "a", finished_at: null,
          message: "busy", bytes_freed: null } }),
        entry({ id: "g2", status: "failed", removal: { mode: "anyway", requested_by: "a",
          finished_at: null, message: "partly_removed", bytes_freed: null } }),
      ],
    }));
    render(<BackupGoneHosts canManage />);
    expect(await screen.findByText(/was using the repository. Try again./)).toBeInTheDocument();
    expect(screen.getByText("Partly removed: remove it again to finish.")).toBeInTheDocument();
  });

  test("an incomplete scan is said plainly", async () => {
    vi.mocked(getGoneBackups).mockResolvedValue(overview({
      targets: [{ id: "t1", name: "NAS", abilities: { list: true, destroy: true }, scan: {
        id: "s1", status: "ok", queued_at: null, finished_at: null, found: 1, unowned: 1,
        message: null, partial: true, leftovers: 0 } }],
    }));
    render(<BackupGoneHosts canManage />);
    expect(await screen.findByText(/The last scan of NAS could not read some directories/)).toBeInTheDocument();
  });

  test("the expiry warning period is a setting", async () => {
    vi.mocked(getGoneBackups).mockResolvedValue(overview());
    vi.mocked(saveGoneSettings).mockResolvedValue({});
    render(<BackupGoneHosts canManage />);
    fireEvent.click(await screen.findByText("Settings"));
    fireEvent.change(screen.getByTestId("gone-expiry-days"), { target: { value: "14" } });
    fireEvent.click(screen.getByText("Save"));
    await waitFor(() => expect(saveGoneSettings).toHaveBeenCalledWith(30, "all", 14));
  });
});
