// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// The host's Backup card re-reads itself while a job runs, so "Backing up"
// turns into the result without a page reload, and stops once nothing runs.

import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { vi, describe, test, expect, afterEach } from "vitest";

vi.mock("react-i18next", async () => {
  const { t } = await import("../TimeSync/_i18nMock");
  return { useTranslation: () => ({ t, i18n: { language: "en" } }) };
});
vi.mock("react-router", () => ({ useNavigate: () => vi.fn() }));
vi.mock("../../../Services/permissions", () => ({
  hasPermission: vi.fn().mockResolvedValue(false),
  SecurityRoles: { MANAGE_BACKUPS: "m", RESTORE_FILES: "r" },
}));
vi.mock("../../../Services/backups", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../../Services/backups")>();
  return { ...actual, getHostBackup: vi.fn(), equipBackup: vi.fn() };
});

import { equipBackup, getHostBackup } from "../../../Services/backups";
import { hasPermission } from "../../../Services/permissions";
import type { HostBackup } from "../../../Services/backups";
import HostBackupCard from "../../../Components/Backups/HostBackupCard";

const policy = {
  id: "p1", host_id: "h1", enabled: true, interval_hours: 24, window_start_hour: null,
  keep_last: 14, check_interval_days: 7, quiesce: false, quiesce_with: [], keep_paths: [],
  skip_paths: [], estimate_bytes: null, repository_bytes: 2048, configured: true,
  storage_configured: true, restate_version: "2.2.0.2", storage_restate_version: null,
};

const card = (running: unknown): HostBackup => ({
  host_id: "h1", fqdn: "t14", platform: "Linux", platform_release: "Ubuntu 26.04",
  equipped: true, reason: null, coverage: "full", policy, status: "ok",
  last_capture: null, last_good_capture: null, last_check: null, running,
  capture_requested: false, next_due: null, snapshot_count: 3, target: null, first_fit: null,
} as unknown as HostBackup);

afterEach(() => {
  vi.useRealTimers();
  vi.mocked(getHostBackup).mockReset();
});

describe("HostBackupCard", () => {
  test("polls while a backup runs and stops once it has finished", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const running = { id: "r1", action: "capture", status: "running" };
    vi.mocked(getHostBackup)
      .mockResolvedValueOnce(card(running))
      .mockResolvedValue(card(null));
    render(<HostBackupCard hostId="h1" />);
    await waitFor(() => expect(getHostBackup).toHaveBeenCalledTimes(1));
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    await waitFor(() => expect(getHostBackup).toHaveBeenCalledTimes(2));
    // Finished: no more polls.
    await act(async () => { await vi.advanceTimersByTimeAsync(20000); });
    expect(getHostBackup).toHaveBeenCalledTimes(2);
  });

  test("does not poll when nothing is running", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    vi.mocked(getHostBackup).mockResolvedValue(card(null));
    render(<HostBackupCard hostId="h1" />);
    await waitFor(() => expect(getHostBackup).toHaveBeenCalledTimes(1));
    await act(async () => { await vi.advanceTimersByTimeAsync(20000); });
    expect(getHostBackup).toHaveBeenCalledTimes(1);
  });

  test("a running verification is shown with its progress", async () => {
    // Only "Running now" deep in the card named it (production, 2026-12-19).
    const verifying = { id: "r2", action: "verify", status: "running",
      progress: { phase: "restoring", paths: 321022, read_bytes: 50, total_bytes: 100 } };
    vi.mocked(getHostBackup).mockResolvedValue(card(verifying));
    render(<HostBackupCard hostId="h1" />);
    expect(await screen.findByText(/^Full-read verification: 321,022 paths, .* of .* read$/)).toBeInTheDocument();
    expect(screen.getByTestId("backup-run-progress")).toBeInTheDocument();
  });

  test("an equipped host offers Repair or upgrade restate to a manager", async () => {
    vi.mocked(hasPermission).mockResolvedValue(true);
    vi.mocked(getHostBackup).mockResolvedValue(card(null));
    vi.mocked(equipBackup).mockResolvedValue({ command_id: "c1", equip: null });
    render(<HostBackupCard hostId="h1" />);
    fireEvent.click(await screen.findByRole("button", { name: "Repair or upgrade restate" }));
    await waitFor(() => expect(equipBackup).toHaveBeenCalledWith("h1", true));
    vi.mocked(hasPermission).mockResolvedValue(false);
  });
});
