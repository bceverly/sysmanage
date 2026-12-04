// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Until a threat model exists, every page says so (2026-12-04), with no way to
// dismiss it.  It says nothing when the answer is not known: signed out, an
// unlicensed Advisor, or a failed check.

import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { vi, beforeEach, afterEach, describe, test, expect } from "vitest";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (_k: string, fallback: string) => fallback }),
}));
vi.mock("../../Services/postureService", () => ({
  postureService: { getThreatModel: vi.fn() },
}));
vi.mock("../../Services/permissions", () => ({ getUserPermissions: vi.fn() }));

import { postureService } from "../../Services/postureService";
import { getUserPermissions } from "../../Services/permissions";
import ThreatModelBanner from "../../Components/ThreatModelBanner";

const posture = vi.mocked(postureService);
const permissions = vi.mocked(getUserPermissions);

const page = () =>
  render(
    <MemoryRouter initialEntries={["/hosts"]}>
      <ThreatModelBanner />
      <Routes>
        <Route path="/hosts" element={<div>hosts page</div>} />
        <Route path="/advisor" element={<div>advisor page</div>} />
      </Routes>
    </MemoryRouter>,
  );

describe("ThreatModelBanner", () => {
  beforeEach(() => {
    localStorage.setItem("bearer_token", "t");
    permissions.mockResolvedValue({ is_admin: true, permissions: {} });
  });
  afterEach(() => localStorage.removeItem("bearer_token"));

  test("an administrator without a threat model is sent to the questionnaire", async () => {
    posture.getThreatModel.mockResolvedValue({ current: null, versions: [] });
    page();
    expect(await screen.findByText("No threat model yet")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /close/i })).toBeNull();
    fireEvent.click(screen.getByText("Describe your installation"));
    expect(await screen.findByText("advisor page")).toBeInTheDocument();
  });

  test("someone else is told to ask an administrator", async () => {
    posture.getThreatModel.mockResolvedValue({ current: null, versions: [] });
    permissions.mockResolvedValue({ is_admin: false, permissions: {} });
    page();
    expect(await screen.findByText(/Ask an administrator/)).toBeInTheDocument();
    expect(screen.queryByText("Describe your installation")).toBeNull();
  });

  test("says nothing once a threat model exists", async () => {
    posture.getThreatModel.mockResolvedValue({ current: { model_version: 1 } as never, versions: [] });
    page();
    await waitFor(() => expect(posture.getThreatModel).toHaveBeenCalled());
    expect(screen.queryByTestId("threat-model-banner")).toBeNull();
  });

  test("says nothing when the check fails (an unlicensed Advisor) or no one is signed in", async () => {
    posture.getThreatModel.mockRejectedValue(new Error("403"));
    page();
    await waitFor(() => expect(posture.getThreatModel).toHaveBeenCalled());
    expect(screen.queryByTestId("threat-model-banner")).toBeNull();
    localStorage.removeItem("bearer_token");
    posture.getThreatModel.mockClear();
    page();
    expect(posture.getThreatModel).not.toHaveBeenCalled();
  });
});
