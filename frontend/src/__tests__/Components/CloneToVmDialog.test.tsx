// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Clone to a virtual machine (27.2, Enterprise): a snapshot, a KVM host and a
// new name; held for a second approver when four-eyes approval is on.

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
vi.mock("../../Services/backupClone", () => ({ getCloneOptions: vi.fn(), cloneToVm: vi.fn() }));
vi.mock("../../Services/backupRecovery", () => ({ getRebuildOptions: vi.fn() }));

import { useModuleLicensed } from "../../hooks/useModuleLicensed";
import { cloneToVm, getCloneOptions } from "../../Services/backupClone";
import { CloneToVmButton } from "../../Components/Backups/CloneToVmDialog";

const OPTIONS = {
  available: true,
  snapshots: ["20261129T030000Z"],
  hypervisors: [{ id: "k1", fqdn: "kvm.lan" }],
  defaults: { name: "web-clone", network: "default", iso_url: "https://x/ubuntu.iso" },
};

beforeEach(() => {
  vi.mocked(useModuleLicensed).mockReturnValue(true);
  vi.mocked(getCloneOptions).mockResolvedValue(OPTIONS);
  vi.mocked(cloneToVm).mockResolvedValue({ id: "r1", status: "queued", name: "web-clone" });
});

const open = async () => {
  render(<CloneToVmButton hostId="h1" fqdn="web.lan" />);
  fireEvent.click(screen.getByRole("button", { name: "Clone to a virtual machine" }));
  return screen.findByRole("button", { name: "Clone" });
};

test("nothing without the engine", () => {
  vi.mocked(useModuleLicensed).mockReturnValue(false);
  const { container } = render(<CloneToVmButton hostId="h1" fqdn="web.lan" />);
  expect(container).toBeEmptyDOMElement();
});

test("a clone of the newest snapshot to the first KVM host, sizes left to restate", async () => {
  const start = await open();
  await waitFor(() => expect(start).not.toBeDisabled());
  fireEvent.click(start);
  await waitFor(() => expect(cloneToVm).toHaveBeenCalledWith("h1", {
    snapshot: "20261129T030000Z", hypervisor_host_id: "k1", name: "web-clone",
    network: "default", memory_mib: null, vcpus: null,
    source_action: "leave", wipe_source_id: null, fresh_capture: false,
    keep_network: true, acknowledge_unsigned: false,
  }));
  expect(await screen.findByText(/is writing the installer seed/)).toBeInTheDocument();
});

test("the copy can take the snapshot's network settings instead", async () => {
  const start = await open();
  await waitFor(() => expect(start).not.toBeDisabled());
  const keep = screen.getByLabelText(/Keep the network settings the installer sets up/);
  expect(keep).toBeChecked();
  fireEvent.click(keep);
  fireEvent.click(start);
  await waitFor(() => expect(cloneToVm).toHaveBeenCalledWith("h1",
    expect.objectContaining({ keep_network: false })));
});

test("an unsigned snapshot is cloned only when acknowledged", async () => {
  const start = await open();
  await waitFor(() => expect(start).not.toBeDisabled());
  fireEvent.click(screen.getByLabelText(/Clone it even if the snapshot is not signed/));
  fireEvent.click(start);
  await waitFor(() => expect(cloneToVm).toHaveBeenCalledWith("h1",
    expect.objectContaining({ acknowledge_unsigned: true })));
});

test("a name that is not a host name cannot be cloned to", async () => {
  const start = await open();
  await waitFor(() => expect(start).not.toBeDisabled());
  fireEvent.change(screen.getByLabelText("Name of the new host"), { target: { value: "Web Clone" } });
  await waitFor(() => expect(start).toBeDisabled());
});

test("a held clone says it waits for a second person", async () => {
  vi.mocked(cloneToVm).mockResolvedValue({ status: "awaiting_approval", request_id: "q1" });
  const start = await open();
  await waitFor(() => expect(start).not.toBeDisabled());
  fireEvent.click(start);
  expect(await screen.findByText(/waits for a second person/)).toBeInTheDocument();
});

test("why nothing can be cloned is said", async () => {
  vi.mocked(getCloneOptions).mockResolvedValue({ available: false, refusal: "no_proxy",
    refusal_text: "The host's backup target must serve restate-proxy" });
  await open();
  expect(await screen.findByText(/must serve restate-proxy/)).toBeInTheDocument();
});
