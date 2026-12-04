// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Recovery at scale (27.2): restore onto another host (Community), rebuild
// over PXE (Enterprise), the recoveries card and restore drills.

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
vi.mock("../../hooks/useVisiblePolling", () => ({ useVisiblePolling: vi.fn() }));
vi.mock("../../Services/backupRecovery", () => ({
  getRestoreToOptions: vi.fn(), restoreToHost: vi.fn(), getRebuildOptions: vi.fn(),
  rebuildHost: vi.fn(), listRecoveries: vi.fn(), cancelRecovery: vi.fn(),
  getDrill: vi.fn(), putDrill: vi.fn(), runDrill: vi.fn(),
}));

import { useModuleLicensed } from "../../hooks/useModuleLicensed";
import {
  cancelRecovery, getDrill, getRebuildOptions, getRestoreToOptions, listRecoveries, putDrill,
  rebuildHost, restoreToHost,
} from "../../Services/backupRecovery";
import { RestoreToHostButton } from "../../Components/Backups/RestoreToHostDialog";
import { RebuildButton } from "../../Components/Backups/RebuildDialog";
import BackupRecoveriesCard from "../../Components/Backups/BackupRecoveriesCard";
import { RestoreDrillButton } from "../../Components/Backups/RestoreDrillDialog";

const SHEET = { fqdn: "web01.lan", os: "Ubuntu 26.04 x86_64", cpus: 4, memory_mib: 8192,
  disks: [{ name: "sda", size_gib: 64 }], nics: [{ name: "eno1", mac: "aa:bb:cc:dd:ee:01", ipv4: "10.0.0.5" }] };

beforeEach(() => {
  vi.mocked(useModuleLicensed).mockReturnValue(true);
  vi.mocked(getRestoreToOptions).mockResolvedValue({
    available: true, snapshots: ["20261201T030000Z"], source: SHEET,
    targets: [{ id: "h2", fqdn: "web02.lan", boot_unlock: false, sheet: { ...SHEET, fqdn: "web02.lan" } }],
  });
  vi.mocked(restoreToHost).mockResolvedValue({ id: "r1", recovery_id: "c1", status: "granting" });
  vi.mocked(getRebuildOptions).mockResolvedValue({
    available: true, alive: false, snapshots: ["20261201T030000Z"], source: SHEET,
    install_sources: [{ id: "s1", name: "ubuntu-26.04", version: "26.04" }], wipe_sources: [],
    machines: [{ mac: "00:1b:21:aa:bb:cc", cpus: 8, memory_mib: 16384, disk_bytes: 500 * 2 ** 30 }],
    own_mac: "aa:bb:cc:dd:ee:01",
  });
  vi.mocked(rebuildHost).mockResolvedValue({ id: "r2", recovery_id: "c2", status: "seeding" });
});

test("a restore onto another host needs a target and the overwrite confirmation", async () => {
  render(<RestoreToHostButton hostId="h1" fqdn="web01.lan" />);
  fireEvent.click(screen.getByRole("button", { name: "Restore to another host" }));
  const start = await screen.findByRole("button", { name: "Restore" });
  expect(start).toBeDisabled();
  fireEvent.mouseDown(screen.getByLabelText("Host to restore onto"));
  fireEvent.click(await screen.findByRole("option", { name: "web02.lan" }));
  expect(start).toBeDisabled();
  fireEvent.click(screen.getByLabelText(/every file of the host restored onto is replaced/));
  fireEvent.click(screen.getByLabelText(/Shut web01.lan down/));
  await waitFor(() => expect(start).not.toBeDisabled());
  fireEvent.click(start);
  await waitFor(() => expect(restoreToHost).toHaveBeenCalledWith("h1", {
    snapshot: "20261201T030000Z", target_host_id: "h2", packages: true, reboot: true,
    source_action: "shutdown", acknowledge_unsigned: false, acknowledge_overwrite: true,
    keep_network: true,
  }));
  expect(await screen.findByText(/The restore has started/)).toBeInTheDocument();
  expect(screen.getAllByText("web02.lan").length).toBeGreaterThan(0);
});

test("the host restored onto can take the snapshot's network settings instead", async () => {
  render(<RestoreToHostButton hostId="h1" fqdn="web01.lan" />);
  fireEvent.click(screen.getByRole("button", { name: "Restore to another host" }));
  const start = await screen.findByRole("button", { name: "Restore" });
  fireEvent.mouseDown(screen.getByLabelText("Host to restore onto"));
  fireEvent.click(await screen.findByRole("option", { name: "web02.lan" }));
  const keep = screen.getByLabelText(/Keep the network settings of the host restored onto/);
  expect(keep).toBeChecked();
  expect(screen.getByText(/including any fixed address the old host had/)).toBeInTheDocument();
  fireEvent.click(keep);
  fireEvent.click(screen.getByLabelText(/every file of the host restored onto is replaced/));
  await waitFor(() => expect(start).not.toBeDisabled());
  fireEvent.click(start);
  await waitFor(() => expect(restoreToHost).toHaveBeenCalledWith("h1",
    expect.objectContaining({ keep_network: false })));
});

test("without Enterprise the restore dialog says what needs it", async () => {
  vi.mocked(useModuleLicensed).mockReturnValue(false);
  render(<RestoreToHostButton hostId="h1" fqdn="web01.lan" />);
  fireEvent.click(screen.getByRole("button", { name: "Restore to another host" }));
  expect(await screen.findByText(/need SysManage Enterprise/)).toBeInTheDocument();
});

test("a dead host is rebuilt as itself onto its own machine by default", async () => {
  render(<RebuildButton hostId="h1" fqdn="web01.lan" />);
  fireEvent.click(screen.getByRole("button", { name: "Rebuild over PXE" }));
  const start = await screen.findByRole("button", { name: "Rebuild" });
  await waitFor(() => expect(start).not.toBeDisabled());
  fireEvent.click(start);
  await waitFor(() => expect(rebuildHost).toHaveBeenCalledWith("h1", {
    snapshot: "20261201T030000Z", install_source_id: "s1", mac: "aa:bb:cc:dd:ee:01",
    identity: "keep", name: null, source_action: "leave", wipe_source_id: null,
    keep_network: false,
  }));
});

test("a rebuild onto another machine keeps that machine's network unless told not to", async () => {
  render(<RebuildButton hostId="h1" fqdn="web01.lan" />);
  fireEvent.click(screen.getByRole("button", { name: "Rebuild over PXE" }));
  const start = await screen.findByRole("button", { name: "Rebuild" });
  await waitFor(() => expect(start).not.toBeDisabled());
  const keep = screen.getByLabelText(/Keep the network settings the installer sets up/);
  expect(keep).not.toBeChecked(); // its own machine: the snapshot's network
  fireEvent.change(screen.getByLabelText("Or its MAC address"), { target: { value: "00:1b:21:aa:bb:cc" } });
  await waitFor(() => expect(keep).toBeChecked());
  fireEvent.click(keep); // the operator's choice sticks
  fireEvent.change(screen.getByLabelText("Or its MAC address"), { target: { value: "aa:bb:cc:dd:ee:01" } });
  expect(keep).not.toBeChecked();
  fireEvent.click(keep);
  fireEvent.click(start);
  await waitFor(() => expect(rebuildHost).toHaveBeenCalledWith("h1",
    expect.objectContaining({ mac: "aa:bb:cc:dd:ee:01", keep_network: true })));
});

test("no rebuild button without the provisioning engine", () => {
  vi.mocked(useModuleLicensed).mockReturnValue(false);
  const { container } = render(<RebuildButton hostId="h1" fqdn="web01.lan" />);
  expect(container).toBeEmptyDOMElement();
});

test("no restore drill button without the Enterprise engines", () => {
  // Phase 27 edition audit (2026-12-03): every Enterprise entry point hides.
  vi.mocked(useModuleLicensed).mockReturnValue(false);
  const { container } = render(<RestoreDrillButton hostId="h1" fqdn="web01.lan" />);
  expect(container).toBeEmptyDOMElement();
});

test("the recoveries card shows each step and cancels one under way", async () => {
  vi.mocked(listRecoveries).mockResolvedValue([{
    id: "c1", kind: "restore_to", state: "restoring", source_host_id: "h1", source: "web01.lan",
    target: "web02.lan", new_host: null, snapshot: "s", name: null, source_action: "shutdown",
    source_state: null, message: null, result: null, mac: null, requested_by: "a",
    approved_by: null, created_at: null, finished_at: null,
  }]);
  vi.mocked(cancelRecovery).mockResolvedValue({} as never);
  render(<BackupRecoveriesCard canRestore />);
  expect(await screen.findByText("Restore to another host")).toBeInTheDocument();
  expect(screen.getByText("Restoring")).toBeInTheDocument();
  expect(screen.getByText("To be shut down")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  await waitFor(() => expect(cancelRecovery).toHaveBeenCalledWith("c1"));
});

test("a drill is saved with its checks", async () => {
  vi.mocked(getDrill).mockResolvedValue({ drill: null, hypervisors: [{ id: "k1", fqdn: "kvm.lan" }], drills: [] });
  vi.mocked(putDrill).mockResolvedValue({ enabled: true, interval_days: 30, hypervisor_host_id: "k1", network: "default", probes: [] });
  render(<RestoreDrillButton hostId="h1" fqdn="web01.lan" />);
  fireEvent.click(screen.getByRole("button", { name: "Restore drills" }));
  const save = await screen.findByRole("button", { name: "Save" });
  await waitFor(() => expect(save).not.toBeDisabled());
  fireEvent.click(screen.getByRole("button", { name: "Add a check" }));
  fireEvent.change(screen.getByLabelText("systemd unit"), { target: { value: "nginx.service" } });
  fireEvent.click(save);
  await waitFor(() => expect(putDrill).toHaveBeenCalledWith("h1", {
    enabled: true, interval_days: 30, hypervisor_host_id: "k1", network: null,
    probes: [{ kind: "service", unit: "nginx.service" }],
  }));
  expect(screen.getByText(/fenced so it can reach only/)).toBeInTheDocument();
});

test("a drill on a named network says it is not isolated", async () => {
  vi.mocked(getDrill).mockResolvedValue({ drill: null, hypervisors: [{ id: "k1", fqdn: "kvm.lan" }], drills: [] });
  render(<RestoreDrillButton hostId="h1" fqdn="web01.lan" />);
  fireEvent.click(screen.getByRole("button", { name: "Restore drills" }));
  await screen.findByRole("button", { name: "Save" });
  fireEvent.change(screen.getByLabelText("Network"), { target: { value: "lab-net" } });
  expect(await screen.findByText(/This drill is not isolated: the copy joins lab-net/)).toBeInTheDocument();
});
