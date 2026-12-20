// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// A reboot the agent holds until a backup job finishes (2026-12-20): the
// host page says what it waits for, and "Reboot now anyway" forces it.

import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { vi, beforeEach, test, expect } from "vitest";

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
vi.mock("../../../Services/hosts", () => ({
  doGetRebootDeferral: vi.fn(),
  doRebootHost: vi.fn(),
}));
vi.mock("../../../Services/permissions", () => ({
  hasPermissionSync: vi.fn(() => true),
  SecurityRoles: { REBOOT_HOST: "Reboot Host" },
}));
vi.mock("../../../utils/dateUtils", () => ({
  formatUTCTimestamp: (iso: string | null) => (iso ? `at ${iso}` : "-"),
}));

import { doGetRebootDeferral, doRebootHost } from "../../../Services/hosts";
import type { RebootDeferral } from "../../../Services/hosts";
import { hasPermissionSync } from "../../../Services/permissions";
import RebootDeferredNotice from "../../../Components/HostDetail/RebootDeferredNotice";
import { deferralText } from "../../../Components/HostDetail/rebootDeferral";

const t = (_k: string, f?: string, o?: Record<string, unknown>) =>
  (f ?? "").replace(/\{\{(\w+)\}\}/g, (_m, key) => String(o?.[key] ?? ""));

const VERIFY: RebootDeferral = {
  kind: "reboot",
  since: "2026-12-20T12:00:00Z",
  deadline: "2026-12-21T00:00:00Z",
  jobs: 1,
  job: { action: "verify", started_at: "16:04", phase: "check", paths: 10,
         read_bytes: 47, total_bytes: 100, percent: 47 },
};

const getDeferral = vi.mocked(doGetRebootDeferral);
const reboot = vi.mocked(doRebootHost);

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(hasPermissionSync).mockReturnValue(true);
});

test("the words name the job, how far it got and when it started", () => {
  expect(deferralText(t as never, VERIFY)).toBe(
    "Reboot waiting for a backup job to finish: Full-read verification, 47% read, started at 16:04.",
  );
  const noPercent = { ...VERIFY, job: { ...VERIFY.job!, percent: null } };
  expect(deferralText(t as never, noPercent)).toContain("Full-read verification, started at 16:04");
  expect(deferralText(t as never, { ...VERIFY, kind: "release_upgrade" })).toContain("release upgrade");
  expect(deferralText(t as never, { ...VERIFY, kind: "os_upgrade", job: null })).toContain("unknown job");
});

test("nothing waiting shows nothing", async () => {
  getDeferral.mockResolvedValue(null);
  const { container } = render(<RebootDeferredNotice hostId="h1" />);
  await waitFor(() => expect(getDeferral).toHaveBeenCalledWith("h1"));
  expect(container).toBeEmptyDOMElement();
});

test("a deferred reboot is shown and can be forced", async () => {
  getDeferral.mockResolvedValue(VERIFY);
  reboot.mockResolvedValue({} as never);
  render(<RebootDeferredNotice hostId="h1" initial={VERIFY} />);
  expect(screen.getByText("Reboot deferred")).toBeInTheDocument();
  expect(screen.getByText(/47% read/)).toBeInTheDocument();
  expect(screen.getByText(/the reboot goes ahead/)).toBeInTheDocument();
  fireEvent.click(screen.getByTestId("reboot-now-anyway"));
  expect(screen.getByText(/runs again about 30 minutes/)).toBeInTheDocument();
  fireEvent.click(screen.getByTestId("reboot-now-confirm"));
  await waitFor(() => expect(reboot).toHaveBeenCalledWith("h1", true));
  expect(await screen.findByText("Reboot requested without waiting.")).toBeInTheDocument();
  expect(screen.queryByTestId("reboot-now-anyway")).not.toBeInTheDocument();
});

test("a refused forced reboot says why; no role, no button", async () => {
  getDeferral.mockResolvedValue(VERIFY);
  reboot.mockRejectedValue(new Error("boom"));
  const { unmount } = render(<RebootDeferredNotice hostId="h1" initial={VERIFY} />);
  fireEvent.click(screen.getByTestId("reboot-now-anyway"));
  fireEvent.click(screen.getByTestId("reboot-now-confirm"));
  await waitFor(() => expect(reboot).toHaveBeenCalled());
  expect(screen.getByTestId("reboot-now-anyway")).toBeInTheDocument();
  unmount();
  vi.mocked(hasPermissionSync).mockReturnValue(false);
  render(<RebootDeferredNotice hostId="h1" initial={VERIFY} />);
  expect(screen.queryByTestId("reboot-now-anyway")).not.toBeInTheDocument();
});

test("a failed poll keeps what was shown", async () => {
  getDeferral.mockRejectedValue(new Error("offline"));
  render(<RebootDeferredNotice hostId="h1" initial={VERIFY} />);
  await waitFor(() => expect(getDeferral).toHaveBeenCalled());
  expect(screen.getByText("Reboot deferred")).toBeInTheDocument();
});
