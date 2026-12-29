// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Four-eyes restore approval (27.2, Enterprise): the requester withdraws,
// someone else with the restore role approves or rejects.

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
vi.mock("../../hooks/useModuleLicensed", () => ({ useModuleLicensed: vi.fn(() => true) }));
vi.mock("../../Services/backupFourEyes", () => ({
  getFourEyes: vi.fn(), setFourEyes: vi.fn(), approveRestore: vi.fn(),
  rejectRestore: vi.fn(), withdrawRestore: vi.fn(), setFleetFourEyes: vi.fn(),
}));

import { useModuleLicensed } from "../../hooks/useModuleLicensed";
import {
  approveRestore, getFourEyes, setFleetFourEyes, setFourEyes, withdrawRestore,
} from "../../Services/backupFourEyes";
import BackupApprovalsCard from "../../Components/Backups/BackupApprovalsCard";

const request = (over: Record<string, unknown>) => ({
  id: "r1", host_id: "h1", fqdn: "web.lan", status: "pending", snapshot: "S1",
  include: ["/etc/nginx"], packages: false, requested_by: "alice@example.com",
  requested_at: "2026-11-19T10:00:00", decided_by: null, decided_at: null,
  reason: null, run_id: null, ...over,
});

beforeEach(() => {
  vi.mocked(useModuleLicensed).mockReturnValue(true);
  vi.mocked(getFourEyes).mockResolvedValue({ enabled: true, ttl_hours: 24, requests: [request({})] });
  vi.mocked(approveRestore).mockResolvedValue({});
  vi.mocked(withdrawRestore).mockResolvedValue({});
  vi.mocked(setFourEyes).mockResolvedValue({ enabled: false });
  localStorage.setItem("userid", "bob@example.com");
});

test("nothing without the engine", () => {
  vi.mocked(useModuleLicensed).mockReturnValue(false);
  const { container } = render(<BackupApprovalsCard canManage canRestore />);
  expect(container).toBeEmptyDOMElement();
});

test("someone else with the restore role can approve", async () => {
  render(<BackupApprovalsCard canManage canRestore />);
  fireEvent.click(await screen.findByRole("button", { name: "Approve and restore" }));
  await waitFor(() => expect(approveRestore).toHaveBeenCalledWith("r1"));
  expect(screen.queryByRole("button", { name: "Withdraw" })).not.toBeInTheDocument();
});

test("the requester can only withdraw", async () => {
  localStorage.setItem("userid", "alice@example.com");
  render(<BackupApprovalsCard canManage canRestore />);
  fireEvent.click(await screen.findByRole("button", { name: "Withdraw" }));
  await waitFor(() => expect(withdrawRestore).toHaveBeenCalledWith("r1"));
  expect(screen.queryByRole("button", { name: "Approve and restore" })).not.toBeInTheDocument();
});

test("without the restore role nothing can be decided", async () => {
  render(<BackupApprovalsCard canManage canRestore={false} />);
  expect(await screen.findByText("web.lan")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Approve and restore" })).not.toBeInTheDocument();
});

test("the setting is switched by a backup manager", async () => {
  render(<BackupApprovalsCard canManage canRestore />);
  fireEvent.click(await screen.findByRole("switch"));
  await waitFor(() => expect(setFourEyes).toHaveBeenCalledWith(false));
});

test("a held fleet restore names its job and how many hosts (2026-11-24)", async () => {
  vi.mocked(getFourEyes).mockResolvedValue({
    enabled: true, ttl_hours: 24,
    requests: [request({ kind: "fleet_restore", name: "after the incident", hosts: 7, snapshot: null, include: [] })],
  });
  render(<BackupApprovalsCard canManage canRestore />);
  expect(await screen.findByText("Fleet restore")).toBeTruthy();
  expect(screen.getByText(/"after the incident" over the files of 7 hosts/)).toBeTruthy();
});

test("a held fleet restore shows the files it would overwrite (2026-11-25)", async () => {
  vi.mocked(getFourEyes).mockResolvedValue({
    enabled: true, ttl_hours: 24,
    requests: [request({ kind: "fleet_restore", name: "after the incident", hosts: 7, snapshot: null, include: ["/etc/nginx", "/srv/www"] })],
  });
  render(<BackupApprovalsCard canManage canRestore />);
  expect(await screen.findByText(/over the files of 7 hosts: \/etc\/nginx, \/srv\/www/)).toBeTruthy();
});

// --- four-eyes for fleet-wide commands (28.5) ---------------------------------

const fleetRequest = (over: Record<string, unknown> = {}) => request({
  id: "f1", kind: "fleet_shell", fleet: true, host_id: null, fqdn: null,
  name: "systemctl restart nginx", hosts: 40, snapshot: null, include: [],
  can_approve: true, ...over,
});
const withFleet = (requests: unknown[], fleet: { enabled: boolean; hosts: number; window?: number; can_edit: boolean } = { enabled: true, hosts: 10, can_edit: true }) =>
  vi.mocked(getFourEyes).mockResolvedValue({ enabled: false, ttl_hours: 24, fleet, requests } as never);

test("a held fleet command says what, at how many hosts, and who asked", async () => {
  withFleet([fleetRequest()]);
  render(<BackupApprovalsCard canManage={false} canRestore={false} />);
  expect(await screen.findByText('Run the shell command "systemctl restart nginx" on 40 hosts')).toBeTruthy();
  expect(screen.getByText("40 hosts")).toBeTruthy();
  expect(screen.getByText(/alice@example.com/)).toBeTruthy();
  // Approved by someone with the command's own role, not the restore role.
  fireEvent.click(screen.getByRole("button", { name: "Approve and send" }));
  await waitFor(() => expect(approveRestore).toHaveBeenCalledWith("f1"));
});

test("a command to a site that never reported its count says so", async () => {
  withFleet([fleetRequest({ kind: "host_command", name: "POST /api/v1/federation/commands", hosts: null })]);
  render(<BackupApprovalsCard canManage={false} canRestore={false} />);
  expect(await screen.findByText("Every host at a site (count not reported yet)")).toBeTruthy();
  expect(screen.getByText(/every host at a site that has not reported how many it has/)).toBeTruthy();
});

test("without the command's role a fleet command cannot be decided", async () => {
  withFleet([fleetRequest({ can_approve: false })]);
  render(<BackupApprovalsCard canManage canRestore />);
  expect(await screen.findByText("40 hosts")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Approve and send" })).not.toBeInTheDocument();
});

test("the requester of a fleet command can only withdraw it", async () => {
  localStorage.setItem("userid", "alice@example.com");
  withFleet([fleetRequest()]);
  render(<BackupApprovalsCard canManage canRestore />);
  expect(await screen.findByRole("button", { name: "Withdraw" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Approve and send" })).not.toBeInTheDocument();
});

test("every fleet kind reads as a sentence", async () => {
  withFleet([
    fleetRequest({ id: "a", kind: "update_run", name: "openssl, curl", hosts: 12 }),
    fleetRequest({ id: "b", kind: "config_job", name: "nightly", hosts: 30 }),
    fleetRequest({ id: "c", kind: "clock_resync", name: null, hosts: 11 }),
  ]);
  render(<BackupApprovalsCard canManage canRestore />);
  expect(await screen.findByText("Update openssl, curl on 12 hosts")).toBeTruthy();
  expect(screen.getByText('Run the job template "nightly" on 30 hosts')).toBeTruthy();
  expect(screen.getByText("Step the clocks of 11 hosts")).toBeTruthy();
});

test("the hosts grid's bulk kinds read as sentences", async () => {
  withFleet([
    fleetRequest({ id: "a", kind: "host_reboot", name: null, hosts: 12 }),
    fleetRequest({ id: "b", kind: "host_shutdown", name: null, hosts: 13 }),
    fleetRequest({ id: "c", kind: "agent_update", name: null, hosts: 14 }),
    fleetRequest({ id: "d", kind: "otel_deploy", name: null, hosts: 15 }),
  ]);
  render(<BackupApprovalsCard canManage canRestore />);
  expect(await screen.findByText("Reboot 12 hosts")).toBeTruthy();
  expect(screen.getByText("Shut down 13 hosts")).toBeTruthy();
  expect(screen.getByText("Update the agent on 14 hosts")).toBeTruthy();
  expect(screen.getByText("Deploy OpenTelemetry to 15 hosts")).toBeTruthy();
});

// waitFor's default 1 s ran out on a loaded CI runner (2026-12-26): the
// save is a few mocked round trips, so give each wait 5 s.
const SLOW = { timeout: 10000 }; // the full run under load took 5.3 s (2026-12-29)

test("the fleet setting saves on and the host count", async () => {
  vi.mocked(setFleetFourEyes).mockResolvedValue({ enabled: true, hosts: 25 });
  withFleet([], { enabled: false, hosts: 10, can_edit: true });
  render(<BackupApprovalsCard canManage canRestore />);
  const field = await screen.findByLabelText("More hosts than");
  fireEvent.change(field, { target: { value: "25" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(setFleetFourEyes).toHaveBeenCalledWith(false, 25, 10), SLOW);
  fireEvent.click(screen.getByRole("switch", { name: /many hosts at once need a second approver/ }));
  await waitFor(() => expect(setFleetFourEyes).toHaveBeenCalledWith(true, 25, 10), SLOW);
}, 15000); // several round trips: slow under a loaded runner

test("the fleet setting saves the rate-based hold's window", async () => {
  vi.mocked(setFleetFourEyes).mockResolvedValue({ enabled: true, hosts: 10, window: 30 });
  withFleet([], { enabled: true, hosts: 10, window: 10, can_edit: true });
  render(<BackupApprovalsCard canManage canRestore />);
  expect(await screen.findByText(/within 10 minutes/)).toBeTruthy();
  fireEvent.change(screen.getByLabelText("Within minutes"), { target: { value: "30" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(setFleetFourEyes).toHaveBeenCalledWith(true, 10, 30), SLOW);
}, 15000);

test("the newer fleet kinds read as what they do", async () => {
  withFleet([
    fleetRequest({ id: "a", kind: "host_approve", name: null, hosts: 12 }),
    fleetRequest({ id: "b", kind: "host_delete", name: null, hosts: 13 }),
    fleetRequest({ id: "c", kind: "mw_quarantine", name: null, hosts: 14 }),
    fleetRequest({ id: "d", kind: "mw_restore", name: null, hosts: 15 }),
    fleetRequest({ id: "e", kind: "ubuntu_pro", name: null, hosts: 16 }),
    fleetRequest({ id: "f", kind: "host_command", name: "POST /api/v1/host/x/reboot", hosts: 17 }),
  ]);
  render(<BackupApprovalsCard canManage canRestore />);
  // Approving hosts is never held since 2026-12-21; a request of that kind
  // still pending from before reads as a command to that many hosts.
  expect(await screen.findByText("A command to 12 hosts")).toBeTruthy();
  expect(screen.getByText("Delete 13 hosts")).toBeTruthy();
  expect(screen.getByText("Quarantine malware findings on 14 hosts")).toBeTruthy();
  expect(screen.getByText("Restore quarantined files on 15 hosts")).toBeTruthy();
  expect(screen.getByText("Attach 16 hosts to Ubuntu Pro")).toBeTruthy();
  expect(screen.getByText("POST /api/v1/host/x/reboot (after commands to 17 hosts one at a time)")).toBeTruthy();
});

test("without the security role the fleet setting is read-only", async () => {
  withFleet([], { enabled: true, hosts: 10, can_edit: false });
  render(<BackupApprovalsCard canManage canRestore />);
  expect(await screen.findByText(/more than 10 hosts at once waits/)).toBeTruthy();
  expect(screen.getByRole("switch", { name: /many hosts at once/ })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
});

// These tests read the cards' details, which start folded (AttentionCard).
beforeEach(() => { localStorage.setItem("sysmanage.backups.card.approvals", "1"); });
