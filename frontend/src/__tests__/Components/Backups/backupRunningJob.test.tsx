// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// A backup job other than a capture -- a full-read verification above all --
// is shown for what it is (production, 2026-12-19: macbookair's 8-hour
// verification read as nothing going on, and a reboot cut it short): the
// row names the job and how far it has got, a storage host's row says which
// jobs use its storage now, and a failed verification is not hidden behind
// the last capture's unreadable files.

import React from "react";
import { render, screen } from "@testing-library/react";
import { vi, describe, test, expect } from "vitest";

vi.mock("react-i18next", async () => {
  const { t } = await import("../TimeSync/_i18nMock");
  return { useTranslation: () => ({ t, i18n: { language: "en" } }) };
});

import type { BackupHost, BackupOverview, BackupRun } from "../../../Services/backups";
import BackupStatusCell, { progressPercent } from "../../../Components/Backups/BackupStatusCell";
import { storageJobsByHost } from "../../../Components/Backups/BackupTargets";

const run = (action: string, progress: Record<string, unknown> | null, status = "running") =>
  ({ id: `r-${action}`, action, status, progress } as unknown as BackupRun);

const host = (over: Partial<BackupHost>) =>
  ({
    host_id: "mac", fqdn: "macbookair", equipped: true, status: "incomplete", running: null,
    last_good_capture: { id: "c", action: "capture", status: "incomplete",
      result: { unreadable: { count: 3, first: ["/a"] } } },
    ...over,
  } as unknown as BackupHost);

describe("progressPercent", () => {
  test("only with a total the count is within", () => {
    expect(progressPercent(null)).toBeNull();
    expect(progressPercent({ read_bytes: 5, total_bytes: null })).toBeNull();
    expect(progressPercent({ read_bytes: 5, total_bytes: 0 })).toBeNull();
    // A verification's first phase reads more than the total it reports later.
    expect(progressPercent({ read_bytes: 167, total_bytes: 123 })).toBeNull();
    expect(progressPercent({ read_bytes: 47456868476, total_bytes: 123857593006 })).toBe(38);
  });
});

describe("a running job on the hosts table", () => {
  test("a verification says so, with how far it has got", () => {
    render(<BackupStatusCell storageHost={false} row={host({
      running: run("verify", { phase: "restoring", paths: 321022,
        read_bytes: 47456868476, total_bytes: 123857593006 }),
    })} />);
    expect(screen.getByText(/^Full-read verification: 321,022 paths, .* of .* read$/)).toBeInTheDocument();
    expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "38");
    // It outranks the capture's unreadable files.
    expect(screen.queryByText(/Files not read/)).toBeNull();
  });

  test("without a total, the bar does not pretend to know", () => {
    render(<BackupStatusCell storageHost={false} row={host({
      running: run("verify", { phase: "check", paths: 0, read_bytes: 2048, total_bytes: null }),
    })} />);
    expect(screen.getByText(/^Full-read verification: 0 paths, .* read$/)).toBeInTheDocument();
    expect(screen.getByRole("progressbar")).not.toHaveAttribute("aria-valuenow");
  });

  test("a queued job is named too; a capture keeps its plain line", () => {
    const { unmount } = render(<BackupStatusCell storageHost={false}
      row={host({ running: run("verify", null, "queued") })} />);
    expect(screen.getByText("Full-read verification: queued")).toBeInTheDocument();
    unmount();
    render(<BackupStatusCell storageHost={false} row={host({
      status: "running",
      running: run("capture", { paths: 10, read_bytes: 1024, total_bytes: 4096 }),
    })} />);
    expect(screen.getByText(/^10 paths, .* of .* read$/)).toBeInTheDocument();
  });
});

describe("a failed verification", () => {
  test("comes before the capture's unreadable files, with the reason on hover", () => {
    render(<BackupStatusCell storageHost={false} row={host({
      verification: { state: "failed", interval_days: 30, last_good_at: null, last_status: "failed",
        last_at: null, last_message: "This host restarted while the job ran" },
    } as Partial<BackupHost>)} />);
    expect(screen.getByText("Full-read verification: The last pass failed")).toBeInTheDocument();
    expect(screen.queryByText(/Files not read/)).toBeNull();
  });
});

describe("a storage host's row", () => {
  const verifying = host({ running: run("verify", { paths: 1, read_bytes: 1 }),
    policy: { target_id: "t1" } as BackupHost["policy"] });
  const idle = host({ host_id: "idle", fqdn: "idle", policy: { target_id: "t1" } as BackupHost["policy"] });
  const queued = host({ host_id: "q", fqdn: "q", running: run("capture", null, "queued"),
    policy: { target_id: "t1" } as BackupHost["policy"] });
  const elsewhere = host({ host_id: "o", fqdn: "o", running: run("capture", { paths: 1 }),
    policy: { target_id: "t2" } as BackupHost["policy"] });
  const data = {
    target: null,
    targets: [{ id: "t1", storage_host_id: "nas" }, { id: "t2", storage_host_id: null }],
    hosts: [verifying, idle, queued, elsewhere],
  } as unknown as BackupOverview;

  test("lists only the running jobs on its own targets", () => {
    expect(storageJobsByHost(data)).toEqual({ nas: [verifying] });
  });

  test("says how many jobs use its storage now", () => {
    render(<BackupStatusCell storageHost row={host({ host_id: "nas", fqdn: "nas" })}
      storageJobs={storageJobsByHost(data).nas} />);
    expect(screen.getByText("Storage host")).toBeInTheDocument();
    expect(screen.getByText("Jobs using this storage now: 1")).toBeInTheDocument();
  });

  test("says nothing more when none does", () => {
    render(<BackupStatusCell storageHost row={host({ host_id: "nas", fqdn: "nas" })} />);
    expect(screen.queryByText(/Jobs using this storage/)).toBeNull();
  });
});

test("a run a restart cut short reads as a retry, not a failure", async () => {
  const { runStatusColor } = await import("../../../Components/Backups/backupLabels");
  expect(runStatusColor("interrupted")).toBe("warning");
});
