// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Multi-tenancy: a target on the operator's backup storage pool shows the
// tenant's usage against its quota, its state, the plan's minimum retention,
// and -- once over -- that restores and existing snapshots never stop.  The
// tenant's own storage shows none of it.

import { render, screen } from "@testing-library/react";
import { test, expect, vi } from "vitest";

vi.mock("react-i18next", () => {
  const fill = (text: string, opts?: Record<string, unknown>) =>
    text.replace(/\{\{(\w+)\}\}/g, (_m, key) => String(opts?.[key] ?? ""));
  const value = {
    t: (k: string, f?: string | Record<string, unknown>, o?: Record<string, unknown>) =>
      typeof f === "string" ? fill(f, o) : k,
    i18n: { language: "en" },
  };
  return { useTranslation: () => value };
});

import BackupTargetQuota from "../../Components/Backups/BackupTargetQuota";
import type { BackupTarget, TargetQuota } from "../../Services/backups";

const GB = 1024 ** 3;

const quota = (extra: Partial<TargetQuota> = {}): TargetQuota => ({
  quota_bytes: 100 * GB, used_bytes: 40 * GB, percent: 40, state: "ok",
  over_since: null, blocks_at: null, min_keep_last: 14, alert_percent: 90,
  grace_days: 7, metered_at: "2026-12-01T03:00:00", ...extra,
});

const target = (extra: Partial<BackupTarget> = {}) =>
  (({
    id: "t",
    name: "Pool one",
    pool_id: "p",
    quota: quota(),
    ...extra
  }) as BackupTarget);

test("the tenant's own storage shows no quota", () => {
  const { container } = render(<BackupTargetQuota target={target({ pool_id: null })} />);
  expect(container).toBeEmptyDOMElement();
});

test("within the quota: usage, state and the plan's minimum", () => {
  render(<BackupTargetQuota target={target()} />);
  expect(screen.getByText(/of 100.00 GB \(40%\)/)).toBeInTheDocument();
  expect(screen.getByText("Within quota")).toBeInTheDocument();
  expect(screen.getByText("Your plan keeps at least 14 snapshots of each host")).toBeInTheDocument();
  expect(screen.queryByText(/never blocked/)).not.toBeInTheDocument();
  expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "40");
});

test("over the quota says when backups stop and that restores never do", () => {
  render(<BackupTargetQuota target={target({
    quota: quota({ used_bytes: 120 * GB, percent: 120, state: "over",
      blocks_at: "2026-12-09T03:00:00" }),
  })} />);
  expect(screen.getByText("Over quota: new backups stop on 2026-12-09")).toBeInTheDocument();
  expect(screen.getByText(/Restores, browsing, key export and existing snapshots are never blocked/))
    .toBeInTheDocument();
  expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "100");
});

test("blocked, unknown and no quota", () => {
  const { rerender } = render(<BackupTargetQuota target={target({
    quota: quota({ used_bytes: 130 * GB, percent: 130, state: "blocked" }),
  })} />);
  expect(screen.getByText("Over quota: new backups are blocked")).toBeInTheDocument();
  rerender(<BackupTargetQuota target={target({
    quota: quota({ used_bytes: null, percent: null, state: "unknown" }),
  })} />);
  expect(screen.getByText("Usage not reported yet")).toBeInTheDocument();
  rerender(<BackupTargetQuota target={target({
    quota: quota({ quota_bytes: null, percent: null, min_keep_last: null }),
  })} />);
  expect(screen.getByText(/used, no quota/)).toBeInTheDocument();
  expect(screen.queryByText(/Your plan keeps/)).not.toBeInTheDocument();
});
