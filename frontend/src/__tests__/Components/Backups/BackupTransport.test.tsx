// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// How hosts reach the storage (ROADMAP 25.5): restate-proxy, the only
// transport since 28.10, shown on the target card and changed in its own
// dialog; a saved CA is kept unless the operator removes it.  A target still
// on NFS is an error, switched to restate-proxy from here.

import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { vi, beforeEach, describe, test, expect } from "vitest";

vi.mock("react-i18next", async () => {
  const { t } = await import("../TimeSync/_i18nMock");
  return { useTranslation: () => ({ t, i18n: { language: "en" } }) };
});
vi.mock("../../../Services/backups", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../../Services/backups")>();
  return { ...actual, setTransport: vi.fn() };
});

import { setTransport } from "../../../Services/backups";
import type { BackupTarget } from "../../../Services/backups";
import BackupTransport from "../../../Components/Backups/BackupTransport";
import { warningSeverity, warningText } from "../../../Components/Backups/BackupStorageStatus";
import type { TFunction } from "i18next";

const target = (over: Partial<BackupTarget> = {}): BackupTarget => ({
  id: "t1",
  name: "nas",
  host_mount_point: "/mnt/backups",
  storage_host_id: "h9",
  storage_hostname: "nas.lab",
  storage_path: "/srv/backups/restate",
  storage_reason: null,
  max_concurrent: 2,
  max_concurrent_verify: 1,
  seal_mode: "none",
  zfs_dataset: null,
  btrfs_snapshot_dir: null,
  storage_fs: { type: null, mount_point: null, btrfs_subvolume: null, checked_at: null },
  storage_status: null,
  warnings: [],
  problem: false,
  ...over,
});

const proxyTarget = (ca = false) =>
  target({
    transport: {
      transport: "proxy", proxy_host: "nas.example.lan", proxy_port: 8443,
      proxy_pin_sha256: null, proxy_ca: ca, url: "https://nas.example.lan:8443",
    },
  });

describe("BackupTransport", () => {
  beforeEach(() => vi.clearAllMocks());

  test("a target still on NFS says it is no longer supported, and a manager switches it", async () => {
    const nfs = target({ transport: { transport: "nfs", retired: true } });
    const { rerender } = render(<BackupTransport target={nfs} canManage={false} onChanged={vi.fn()} />);
    expect(screen.getByText("NFS (no longer supported)")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Switch to restate-proxy" })).toBeNull();
    vi.mocked(setTransport).mockResolvedValue(proxyTarget());
    const changed = vi.fn();
    rerender(<BackupTransport target={nfs} canManage onChanged={changed} />);
    fireEvent.click(screen.getByRole("button", { name: "Switch to restate-proxy" }));
    // No choice of NFS any more: the proxy's settings, at the storage host.
    expect(screen.queryByText(/NFS \(each host mounts/)).toBeNull();
    expect(screen.queryByRole("combobox")).toBeNull();
    expect(screen.getByLabelText(/Proxy address hosts reach/)).toHaveValue("nas.lab");
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(changed).toHaveBeenCalled());
    expect(vi.mocked(setTransport).mock.calls[0][1]).toMatchObject({
      transport: "proxy", proxy_host: "nas.lab", proxy_port: 8443,
    });
  });

  test("its warning is an error that says to switch", () => {
    const nfs = target({ transport: { transport: "nfs", retired: true }, warnings: ["nfs_retired"] });
    expect(warningSeverity("nfs_retired", nfs)).toBe("error");
    const text = String(warningText(((_k: string, d: string) => d) as unknown as TFunction, nfs, [], "nfs_retired"));
    expect(text).toContain("SysManage no longer supports NFS for backups");
    expect(text).toContain("Switch this target to restate-proxy");
  });

  test("a proxy target shows where hosts reach it", () => {
    render(<BackupTransport target={proxyTarget()} canManage={false} onChanged={vi.fn()} />);
    expect(screen.getByText("https://nas.example.lan:8443")).toBeTruthy();
  });

  test("saving the proxy sends its address and keeps a saved CA", async () => {
    vi.mocked(setTransport).mockResolvedValue(proxyTarget(true));
    const changed = vi.fn();
    render(<BackupTransport target={proxyTarget(true)} canManage onChanged={changed} />);
    fireEvent.click(screen.getByRole("button", { name: "Change" }));
    fireEvent.change(screen.getByLabelText("Port"), { target: { value: "9443" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(changed).toHaveBeenCalled());
    expect(setTransport).toHaveBeenCalledWith("t1", {
      transport: "proxy", proxy_host: "nas.example.lan", proxy_port: 9443,
      proxy_pin_sha256: null, proxy_ca_pem: null, remove_proxy_ca: false,
    });
  });

  test("a saved CA is removed only when asked", async () => {
    vi.mocked(setTransport).mockResolvedValue(proxyTarget());
    render(<BackupTransport target={proxyTarget(true)} canManage onChanged={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "Change" }));
    fireEvent.click(screen.getByLabelText("Remove the saved CA and trust the system store"));
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(setTransport).toHaveBeenCalled());
    expect(vi.mocked(setTransport).mock.calls[0][1].remove_proxy_ca).toBe(true);
  });

  test("the proxy's certificate from the SysManage CA is shown, or that it is awaited", () => {
    const issued = target({ transport: { ...proxyTarget().transport!,
      certificate: { expires: "2027-11-10T00:00:00+00:00", current: true } } });
    const { rerender } = render(<BackupTransport target={issued} canManage={false} onChanged={vi.fn()} />);
    expect(screen.getByText(/Certificate from the SysManage CA, valid until/)).toBeTruthy();
    rerender(<BackupTransport target={proxyTarget()} canManage={false} onChanged={vi.fn()} />);
    expect(screen.getByText("Waiting for the storage host to ask for its certificate")).toBeTruthy();
    // A site CA of the operator's own: SysManage issues nothing, says nothing.
    rerender(<BackupTransport target={proxyTarget(true)} canManage={false} onChanged={vi.fn()} />);
    expect(screen.queryByText(/SysManage CA|Waiting for the storage host/)).toBeNull();
  });

  test("a proxy target with no proxy address yet says not set up, never NFS", () => {
    const pending = target({ transport: { transport: "proxy", pending: true, proxy_port: 8443 } });
    render(<BackupTransport target={pending} canManage={false} onChanged={vi.fn()} />);
    const line = screen.getByText(/How hosts reach the storage/).textContent ?? "";
    expect(line).toContain("restate-proxy (not set up yet: choose the storage host that runs restate-proxy)");
    expect(line).not.toContain("NFS");
    // No certificate is awaited for a proxy that has no address yet.
    expect(screen.queryByText(/Waiting for the storage host/)).toBeNull();
  });

  test("its warning is an attention item, not an error", () => {
    const pending = target({ transport: { transport: "proxy", pending: true }, warnings: ["proxy_not_set_up"] });
    expect(warningSeverity("proxy_not_set_up", pending)).toBe("warning");
    const text = String(warningText(((_k: string, d: string) => d) as unknown as TFunction, pending, [], "proxy_not_set_up"));
    expect(text).toContain("restate-proxy is not set up yet");
    expect(text).not.toContain("NFS");
  });

  test("a refusal is shown in the dialog", async () => {
    vi.mocked(setTransport).mockRejectedValue({ response: { data: { detail: "The proxy port must be between 1 and 65535" } } });
    render(<BackupTransport target={proxyTarget()} canManage onChanged={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "Change" }));
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("The proxy port must be between 1 and 65535")).toBeTruthy();
  });
});
