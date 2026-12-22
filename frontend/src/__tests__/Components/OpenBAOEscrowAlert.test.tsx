// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * OpenBAO's unseal material escrow warning (ROADMAP 28.5, 2026-12-22): shown
 * while nobody confirmed saving the current material or it changed since;
 * the confirm button only for Start Vault / Stop Vault holders.
 */

import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { vi, beforeEach, test, expect } from "vitest";

vi.mock("react-i18next", () => {
  const t = (key: string, fallback?: string) => fallback || key;
  return { useTranslation: () => ({ t, i18n: { language: "en" } }) };
});

vi.mock("../../Services/api", () => ({
  default: { get: vi.fn(), post: vi.fn() },
}));

vi.mock("../../Services/permissions", () => ({
  hasPermission: vi.fn(),
  SecurityRoles: { START_VAULT: "Start Vault", STOP_VAULT: "Stop Vault" },
}));

import axiosInstance from "../../Services/api";
import { hasPermission } from "../../Services/permissions";
import OpenBAOEscrowAlert from "../../Components/OpenBAOEscrowAlert";

const CONFIRM = "I have saved the current unseal material";

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(hasPermission).mockResolvedValue(true);
});

test("warns when nobody confirmed, and confirming clears it", async () => {
  vi.mocked(axiosInstance.get).mockResolvedValue({ data: { state: "unconfirmed", warn: true } });
  vi.mocked(axiosInstance.post).mockResolvedValue({ data: { state: "ok", warn: false } });

  render(<OpenBAOEscrowAlert />);
  expect(await screen.findByTestId("openbao-escrow-warning")).toBeInTheDocument();
  fireEvent.click(await screen.findByText(CONFIRM));

  await waitFor(() =>
    expect(axiosInstance.post).toHaveBeenCalledWith("/api/v1/openbao/unseal-escrow/confirm"),
  );
  await waitFor(() => expect(screen.queryByTestId("openbao-escrow-warning")).toBeNull());
});

test("a changed material names who confirmed the old one", async () => {
  vi.mocked(axiosInstance.get).mockResolvedValue({
    data: { state: "changed", warn: true, confirmed_by: "ops@example.com", confirmed_at: "2026-12-19T10:00:00Z" },
  });
  render(<OpenBAOEscrowAlert />);
  expect(await screen.findByText(/has changed since/)).toBeInTheDocument();
});

test("no confirm button without a vault role", async () => {
  vi.mocked(hasPermission).mockResolvedValue(false);
  vi.mocked(axiosInstance.get).mockResolvedValue({ data: { state: "unconfirmed", warn: true } });
  render(<OpenBAOEscrowAlert />);
  await screen.findByTestId("openbao-escrow-warning");
  expect(screen.queryByText(CONFIRM)).toBeNull();
});

test("nothing when it is saved, unknown (by default) or refused", async () => {
  vi.mocked(axiosInstance.get).mockResolvedValueOnce({ data: { state: "ok", warn: false } });
  const { container, unmount } = render(<OpenBAOEscrowAlert />);
  await waitFor(() => expect(axiosInstance.get).toHaveBeenCalled());
  expect(container).toBeEmptyDOMElement();
  unmount();

  vi.mocked(axiosInstance.get).mockRejectedValueOnce(new Error("403"));
  const refused = render(<OpenBAOEscrowAlert />);
  await waitFor(() => expect(axiosInstance.get).toHaveBeenCalledTimes(2));
  expect(refused.container).toBeEmptyDOMElement();
  refused.unmount();

  vi.mocked(axiosInstance.get).mockResolvedValueOnce({ data: { state: "unknown", warn: false } });
  render(<OpenBAOEscrowAlert showUnknown />);
  expect(await screen.findByTestId("openbao-escrow-unknown")).toBeInTheDocument();
});
