// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import { render, screen, fireEvent } from "@testing-library/react";
import { vi, beforeEach, test, expect } from "vitest";

vi.mock("react-i18next", async () => {
  const { t } = await import("../TimeSync/_i18nMock");
  return { useTranslation: () => ({ t, i18n: { language: "en" } }) };
});

import AttentionCard, { worstSeverity } from "../../../Components/Backups/AttentionCard";
import { failedJobs } from "../../../Components/Backups/BackupRecentJobs";
import type { BackupRun } from "../../../Services/backups";

beforeEach(() => localStorage.clear());

test("what needs a look is always shown; the healthy detail is folded", () => {
  render(
    <AttentionCard id="t1" title="Card" summary="3 things, all fine but one."
      items={[{ key: "a", severity: "error", text: "The upload failed" }]}>
      <p>healthy row</p>
    </AttentionCard>,
  );
  expect(screen.getByText("3 things, all fine but one.")).toBeTruthy();
  expect(screen.getByText("The upload failed")).toBeTruthy();
  expect(screen.getByTestId("backup-card-t1-badge").textContent).toBe("Needs attention: 1");
  expect(screen.queryByText("healthy row")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Show details" }));
  expect(screen.getByText("healthy row")).toBeTruthy();
});

test("each card remembers whether its details were left open", () => {
  const { unmount } = render(<AttentionCard id="t2" title="Card"><p>detail</p></AttentionCard>);
  fireEvent.click(screen.getByRole("button", { name: "Show details" }));
  unmount();
  expect(localStorage.getItem("sysmanage.backups.card.t2")).toBe("1");
  render(<AttentionCard id="t2" title="Card"><p>detail</p></AttentionCard>);
  expect(screen.getByText("detail")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Hide details" })).toBeTruthy();
});

test("a card with nothing set up opens itself, with no toggle", () => {
  render(<AttentionCard id="t3" title="Card" autoOpen><p>how to set it up</p></AttentionCard>);
  expect(screen.getByText("how to set it up")).toBeTruthy();
  expect(screen.queryByRole("button", { name: /details/ })).toBeNull();
});

test("an all-clear card shows no badge, and a table's rows can flag it", () => {
  const { rerender } = render(<AttentionCard id="t4" title="Card" summary="fine" />);
  expect(screen.queryByTestId("backup-card-t4-badge")).toBeNull();
  rerender(<AttentionCard id="t4" title="Card" flag={{ count: 2, severity: "warning" }} attention={<p>two rows</p>} />);
  expect(screen.getByTestId("backup-card-t4-badge").textContent).toBe("Needs attention: 2");
  expect(worstSeverity([{ key: "a", severity: "info", text: "" }, { key: "b", severity: "warning", text: "" }])).toBe("warning");
});

const run = (over: Partial<BackupRun>): BackupRun => ({
  id: "r", policy_id: "p", host_id: "h1", action: "capture", status: "ok", exit_code: 0,
  queued_at: null, started_at: null, finished_at: new Date().toISOString(), snapshot: null,
  message: null, restate_version: null, requested_by: null, progress: null, result: null,
  ...over,
} as BackupRun);

test("a failed job stays in view until the same job on the same host succeeds", () => {
  const now = Date.now();
  const failedThenOk = [run({ id: "new", status: "ok" }), run({ id: "old", status: "failed" })];
  expect(failedJobs(failedThenOk, now)).toEqual([]);
  const stillFailing = [run({ id: "f2", status: "failed" }), run({ id: "f1", status: "failed" }),
    run({ id: "other", host_id: "h2", status: "ok" })];
  expect(failedJobs(stillFailing, now).map(r => r.id)).toEqual(["f2"]);
  const lastWeek = new Date(now - 8 * 24 * 3600 * 1000).toISOString();
  expect(failedJobs([run({ status: "failed", finished_at: lastWeek })], now)).toEqual([]);
});
