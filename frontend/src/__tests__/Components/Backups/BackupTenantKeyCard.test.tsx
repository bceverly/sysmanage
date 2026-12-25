// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// A tenant's own backup key: shown only where it applies, saved only after
// the lost-key warning is confirmed, and the missing escrow copy said loudly.

import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { vi, describe, test, expect, beforeEach } from "vitest";

vi.mock("react-i18next", async () => {
  const { t } = await import("../TimeSync/_i18nMock");
  return { useTranslation: () => ({ t, i18n: { language: "en" } }) };
});
vi.mock("../../../Services/backupTenantKey", () => ({
  getTenantKey: vi.fn(),
  saveTenantKey: vi.fn(),
  retireTenantKey: vi.fn(),
  saveTenantKeyEscrow: vi.fn(),
  removeTenantKeyEscrow: vi.fn(),
}));

import {
  getTenantKey, saveTenantKey, saveTenantKeyEscrow, removeTenantKeyEscrow,
} from "../../../Services/backupTenantKey";
import BackupTenantKeyCard from "../../../Components/Backups/BackupTenantKeyCard";

const KEY = {
  id: "k1", fingerprint: "T".repeat(40), kind: "openpgp", uid: "Tenant", public_key: "pub",
  saved_at: "2026-12-24T10:00:00Z", saved_by: "ops@example.com", retired_at: null, retired_by: null,
  escrow: null,
};
const OPERATOR = { fingerprint: "O".repeat(40), uid: "Operator", public_key: "operator-pub" };

describe("BackupTenantKeyCard", () => {
  beforeEach(() => vi.clearAllMocks());

  test("nothing on a single-tenant server", async () => {
    vi.mocked(getTenantKey).mockResolvedValue({ applies: false });
    const { container } = render(<BackupTenantKeyCard canManage />);
    await waitFor(() => expect(getTenantKey).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });

  test("a key is saved only once the lost-key warning is confirmed", async () => {
    vi.mocked(getTenantKey).mockResolvedValue({ applies: true, key: null, hosts: 0 });
    vi.mocked(saveTenantKey).mockResolvedValue({ applies: true, key: KEY, hosts: 0, lost_key_risk: true });
    render(<BackupTenantKeyCard canManage />);
    fireEvent.click(await screen.findByText("Set a backup key"));
    fireEvent.change(screen.getByLabelText("Your PUBLIC key (OpenPGP, or a restate post-quantum .pub)"), {
      target: { value: "-----BEGIN PGP PUBLIC KEY BLOCK-----" },
    });
    const save = screen.getByText("Save key").closest("button") as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    fireEvent.click(screen.getByLabelText("I understand that a lost key means backups nobody can restore"));
    fireEvent.click(save);
    await waitFor(() =>
      expect(saveTenantKey).toHaveBeenCalledWith("-----BEGIN PGP PUBLIC KEY BLOCK-----", true),
    );
    expect(await screen.findByText(/No sealed copy is with the operator/)).toBeTruthy();
  });

  test("a sealed copy can be left with the operator and removed", async () => {
    vi.mocked(getTenantKey).mockResolvedValue({
      applies: true, key: KEY, hosts: 2, operator_escrow: OPERATOR, lost_key_risk: true,
    });
    const kept = { ...KEY, escrow: { recipient: OPERATOR.fingerprint, saved_at: "2026-12-24", saved_by: "ops" } };
    vi.mocked(saveTenantKeyEscrow).mockResolvedValue({
      applies: true, key: kept, hosts: 2, operator_escrow: OPERATOR, lost_key_risk: false,
    });
    vi.mocked(removeTenantKeyEscrow).mockResolvedValue({
      applies: true, key: KEY, hosts: 2, operator_escrow: OPERATOR, lost_key_risk: true,
    });
    render(<BackupTenantKeyCard canManage />);
    fireEvent.click(await screen.findByText("Leave a sealed copy with the operator"));
    fireEvent.change(screen.getByLabelText("The sealed copy (-----BEGIN PGP MESSAGE-----)"), {
      target: { value: "-----BEGIN PGP MESSAGE-----" },
    });
    fireEvent.click(screen.getByText("Save sealed copy"));
    await waitFor(() => expect(saveTenantKeyEscrow).toHaveBeenCalledWith("-----BEGIN PGP MESSAGE-----"));
    fireEvent.click(await screen.findByText("Remove sealed copy"));
    await waitFor(() => expect(removeTenantKeyEscrow).toHaveBeenCalled());
  });

  test("without an operator escrow key, it says no copy can be left; read-only users see no buttons", async () => {
    vi.mocked(getTenantKey).mockResolvedValue({ applies: true, key: KEY, hosts: 1, operator_escrow: null });
    render(<BackupTenantKeyCard canManage={false} />);
    expect(await screen.findByText(/has not set up an escrow key/)).toBeTruthy();
    expect(screen.queryByText("Change key")).toBeNull();
  });

  test("hosts not yet on the tenant key are counted", async () => {
    vi.mocked(getTenantKey).mockResolvedValue({ applies: true, key: KEY, hosts: 1, waiting: 2, lost_key_risk: true });
    render(<BackupTenantKeyCard canManage />);
    expect(await screen.findByText(/Hosts still backing up to a repository the service can read: 2\./)).toBeTruthy();
  });

  test("no count once every host is on the tenant key", async () => {
    vi.mocked(getTenantKey).mockResolvedValue({ applies: true, key: KEY, hosts: 3, waiting: 0, lost_key_risk: true });
    render(<BackupTenantKeyCard canManage />);
    await screen.findByText(/3 host\(s\) use it/);
    expect(screen.queryByText(/Hosts still backing up/)).toBeNull();
  });
});
