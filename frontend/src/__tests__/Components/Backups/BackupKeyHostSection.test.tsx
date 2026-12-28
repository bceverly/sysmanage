// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// The tenant's key host: chosen from the tenant's hosts, its state said
// plainly, and a moved host switched to the tenant's key only once confirmed.

import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { vi, describe, test, expect, beforeEach } from "vitest";

vi.mock("react-i18next", async () => {
  const { t } = await import("../TimeSync/_i18nMock");
  return { useTranslation: () => ({ t, i18n: { language: "en" } }) };
});
vi.mock("../../../Services/backupTenantKey", () => ({
  setKeyHost: vi.fn(),
  clearKeyHost: vi.fn(),
  checkKeyHost: vi.fn(),
  switchToTenantKey: vi.fn(),
}));

import { checkKeyHost, switchToTenantKey } from "../../../Services/backupTenantKey";
import type { TenantKeyStatus } from "../../../Services/backupTenantKey";
import BackupKeyHostSection from "../../../Components/Backups/BackupKeyHostSection";

const KEY = {
  id: "k1", fingerprint: "0011223344556677", kind: "post-quantum", uid: null, public_key: "pub",
  saved_at: null, saved_by: null, retired_at: null, retired_by: null, escrow: null,
};
const HOSTS = [{ id: "h1", fqdn: "keys.example.com", online: true }];

const status = (over: Partial<TenantKeyStatus> = {}): TenantKeyStatus => ({
  applies: true, key: KEY,
  key_host: { candidates: HOSTS, host: null, reason: "no_key_host" },
  switch_offers: [],
  ...over,
});

describe("BackupKeyHostSection", () => {
  beforeEach(() => vi.clearAllMocks());

  test("without a key host, restores are by hand", () => {
    const save = vi.fn();
    render(<BackupKeyHostSection status={status()} canManage save={save} />);
    expect(screen.getByText(/No key host is chosen/)).toBeTruthy();
    expect(screen.getByText(/\/etc\/restate\/tenant-key owned by root/)).toBeTruthy();
  });

  test("a key host that holds another key says so, and can be checked again", async () => {
    const save = vi.fn(async (action: () => Promise<TenantKeyStatus>) => { await action(); return true; });
    vi.mocked(checkKeyHost).mockResolvedValue(status());
    render(<BackupKeyHostSection canManage save={save} status={status({
      key_host: { candidates: HOSTS, host: HOSTS[0], reason: "mismatch", checked_at: "2026-12-27" },
    })} />);
    expect(screen.getByText(/The key on keys.example.com is not your current backup key/)).toBeTruthy();
    fireEvent.click(screen.getByText("Check again"));
    await waitFor(() => expect(checkKeyHost).toHaveBeenCalled());
  });

  test("a ready key host is said to be ready", () => {
    render(<BackupKeyHostSection canManage={false} save={vi.fn()} status={status({
      key_host: { candidates: HOSTS, host: HOSTS[0], ready: true, reason: null },
    })} />);
    expect(screen.getByText(/Ready: restores of backups on your key run on keys.example.com/)).toBeTruthy();
    expect(screen.queryByText("Use as key host")).toBeNull();
  });

  test("a moved host switches to the tenant key only after the confirmation", async () => {
    const save = vi.fn(async (action: () => Promise<TenantKeyStatus>) => { await action(); return true; });
    vi.mocked(switchToTenantKey).mockResolvedValue(status());
    render(<BackupKeyHostSection canManage save={save} status={status({
      switch_offers: [
        { host_id: "w1", fqdn: "web.example.com", reason: null },
        { host_id: "w2", fqdn: "db.example.com", reason: "moving" },
      ],
    })} />);
    expect(screen.getByText("Its move is still under way.")).toBeTruthy();
    fireEvent.click(screen.getByText("Switch to my key"));
    expect(switchToTenantKey).not.toHaveBeenCalled();
    expect(screen.getByText(/preview the rekey and start it/)).toBeTruthy();
    fireEvent.click(screen.getAllByText("Switch to my key").at(-1) as HTMLElement);
    await waitFor(() => expect(switchToTenantKey).toHaveBeenCalledWith("w1"));
  });

  test("a post-quantum repository says what the rewrap needs, then explains it", () => {
    render(<BackupKeyHostSection canManage save={vi.fn()} status={status({
      switch_offers: [
        { host_id: "p1", fqdn: "pq.example.com", reason: "restate_too_old_for_rewrap",
          rewrap: true, rewrap_version: "9.9.9.9" },
        { host_id: "p2", fqdn: "j.example.com", reason: "undo_journal_pending", rewrap: true },
        { host_id: "p3", fqdn: "e.example.com", reason: "engine_too_old_for_rewrap", rewrap: true },
        { host_id: "p4", fqdn: "ok.example.com", reason: null, rewrap: true },
      ],
    })} />);
    expect(screen.getByText(/needs restate 9.9.9.9 or later on this host/)).toBeTruthy();
    expect(screen.getByText(/still keeps its undo journal/)).toBeTruthy();
    expect(screen.getByText(/newer Professional\+ backup engine/)).toBeTruthy();
    fireEvent.click(screen.getByText("Switch to my key"));
    expect(screen.getByText(/reopens each file's header with that key/)).toBeTruthy();
  });
});
