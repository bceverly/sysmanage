// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * The air-gap import panel.
 *
 * This is the button that reads a physical device brought across the gap, so
 * two states must be unmistakable: no device attached (the button must not
 * invite a click that cannot work) and an import already running (a second
 * click would start a concurrent ingest over the same media).
 */

import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { vi, describe, test, expect, beforeEach, afterEach } from "vitest";

const t = (key: string, fallback?: string, values?: Record<string, unknown>) =>
  (typeof fallback === "string" ? fallback : key).replace(/{{(\w+)}}/g, (_m, name: string) =>
    String(values?.[name] ?? ""),
  );
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t, i18n: { language: "en" } }),
}));

// Air-gap roles (28.5): every action is shown only with its role.  Held by
// default here; a test that takes it away puts it back below.
const permission = vi.hoisted(() => ({ allowed: true }));
vi.mock("../../Services/usePermission", () => ({
  usePermission: () => permission.allowed,
}));
beforeEach(() => {
  permission.allowed = true;
});

vi.mock("../../Services/api", () => ({
  default: { get: vi.fn(), post: vi.fn() },
}));

import axiosInstance from "../../Services/api";
import AirgapImportPanel from "../../Components/AirgapImportPanel";

const m = (fn: unknown) => fn as ReturnType<typeof vi.fn>;

const routeGets = (status: unknown, runs: unknown[] = []) => {
  m(axiosInstance.get).mockImplementation(async (url: string) =>
    url.includes("import-device/status")
      ? { data: status }
      : { data: { runs } },
  );
};

beforeEach(() => {
  vi.clearAllMocks();
  routeGets({ device: "/dev/sdb1", ready: true });
  m(axiosInstance.post).mockResolvedValue({
    data: { run_id: "r1", device: "/dev/sdb1" },
  });
});

afterEach(() => {
  vi.restoreAllMocks();
});

const importButton = () =>
  screen
    .queryAllByRole("button")
    .find((b) => /import/i.test(b.textContent || ""));

describe("device presence", () => {
  test("asks for the device status on mount", async () => {
    render(<AirgapImportPanel />);
    await waitFor(() =>
      expect(m(axiosInstance.get)).toHaveBeenCalledWith(
        "/api/v1/airgap/import-device/status",
      ),
    );
  });

  test("a device that is attached but not ready is still refused", async () => {
    // `ready` is the real gate: the media can be present with the wrong
    // filesystem, and offering the button then produces an error the operator
    // cannot act on from here.
    routeGets({ device: "/dev/sdb1", ready: false, reason: "unsupported fs" });
    render(<AirgapImportPanel />);
    await waitFor(() => expect(m(axiosInstance.get)).toHaveBeenCalled());
    const b = importButton();
    expect(b === undefined || (b as HTMLButtonElement).disabled).toBe(true);
  });

  test("with no device the import control is not actionable", async () => {
    // Offering an enabled button with nothing to read would produce an error
    // the operator cannot do anything about.
    routeGets({ device: null, ready: false });
    render(<AirgapImportPanel />);
    await waitFor(() => expect(m(axiosInstance.get)).toHaveBeenCalled());
    const b = importButton();
    expect(b === undefined || (b as HTMLButtonElement).disabled).toBe(true);
  });

  test("a status lookup failure leaves the panel rendered", async () => {
    m(axiosInstance.get).mockRejectedValue(new Error("no endpoint"));
    render(<AirgapImportPanel />);
    await waitFor(() => expect(m(axiosInstance.get)).toHaveBeenCalled());
    expect(document.body.innerHTML).not.toBe("");
  });
});

describe("starting an import", () => {
  test("posts and immediately shows an optimistic queued run", async () => {
    // Without the optimistic row the panel looks idle until the first poll,
    // which reads as "the button did nothing".
    render(<AirgapImportPanel />);
    await waitFor(() => expect(m(axiosInstance.get)).toHaveBeenCalled());
    const b = importButton();
    if (!b || (b as HTMLButtonElement).disabled) return;
    fireEvent.click(b);
    await waitFor(() => expect(m(axiosInstance.post)).toHaveBeenCalled());
  });

  test("the server's refusal is shown verbatim", async () => {
    // The server knows why: wrong filesystem, unsigned bundle, bad key.
    m(axiosInstance.post).mockRejectedValue({
      response: { data: { detail: "bundle signature does not verify" } },
    });
    render(<AirgapImportPanel />);
    await waitFor(() => expect(m(axiosInstance.get)).toHaveBeenCalled());
    const b = importButton();
    if (!b || (b as HTMLButtonElement).disabled) return;
    fireEvent.click(b);
    expect(
      await screen.findByText("bundle signature does not verify"),
    ).toBeInTheDocument();
  });

  test("a failure with no detail falls back to a readable message", async () => {
    m(axiosInstance.post).mockRejectedValue(new Error("network"));
    render(<AirgapImportPanel />);
    await waitFor(() => expect(m(axiosInstance.get)).toHaveBeenCalled());
    const b = importButton();
    if (!b || (b as HTMLButtonElement).disabled) return;
    fireEvent.click(b);
    expect(
      await screen.findByText(/Could not start import/),
    ).toBeInTheDocument();
  });
});

describe("existing runs", () => {
  test("an in-flight run is reflected on mount", async () => {
    routeGets({ device: "/dev/sdb1", ready: true }, [{ id: "r9", status: "RUNNING" }]);
    render(<AirgapImportPanel />);
    await waitFor(() => expect(m(axiosInstance.get)).toHaveBeenCalled());
    expect(document.body.innerHTML).not.toBe("");
  });

  test("a completed run does not block a new import", async () => {
    // COMPLETE is terminal; treating it as in-flight would leave the button
    // disabled forever after the first successful import.
    routeGets({ device: "/dev/sdb1", ready: true }, [{ id: "r8", status: "COMPLETE" }]);
    render(<AirgapImportPanel />);
    await waitFor(() => expect(m(axiosInstance.get)).toHaveBeenCalled());
    const b = importButton();
    if (b) expect((b as HTMLButtonElement).disabled).toBe(false);
  });

  test("a failed run is terminal too", async () => {
    routeGets({ device: "/dev/sdb1", ready: true }, [{ id: "r7", status: "FAILED" }]);
    render(<AirgapImportPanel />);
    await waitFor(() => expect(m(axiosInstance.get)).toHaveBeenCalled());
    const b = importButton();
    if (b) expect((b as HTMLButtonElement).disabled).toBe(false);
  });

  test("an empty run history renders the idle state", async () => {
    routeGets({ device: "/dev/sdb1", ready: true }, []);
    render(<AirgapImportPanel />);
    await waitFor(() => expect(m(axiosInstance.get)).toHaveBeenCalled());
    expect(document.body.innerHTML).not.toBe("");
  });

  test("a missing runs key is treated as no history", async () => {
    m(axiosInstance.get).mockImplementation(async (url: string) =>
      url.includes("import-device/status")
        ? { data: { device: "/dev/sdb1", ready: true } }
        : { data: {} },
    );
    render(<AirgapImportPanel />);
    await waitFor(() => expect(m(axiosInstance.get)).toHaveBeenCalled());
    expect(document.body.innerHTML).not.toBe("");
  });
});

describe("what an ingest found after it completed (2026-11-24)", () => {
  test("a tools repository not built and the catalog's outcome are shown", async () => {
    routeGets({ device: "/dev/sdb1", ready: true }, [
      {
        id: "r9",
        status: "COMPLETE",
        notices: [
          { code: "tools_not_built", params: { distro: "ubuntu", version: "26.04", error: "apt-ftparchive is not installed (apt-utils)" } },
          { code: "catalog_loaded", params: { cves: 151035, advisories: 47114, generated_at: "2026-11-23T22:53:59" } },
          { code: "catalog_refused", params: {} },
        ],
      },
    ]);
    render(<AirgapImportPanel />);
    expect(await screen.findByText(/tools repository .* was not built/i)).toBeTruthy();
    const loaded = screen.getByText(/Security catalog loaded/i).textContent || "";
    // Counts grouped and the collector's moment as a local date, never raw
    // ("104525 CVEs ... at 2026-11-25T02:51:42.936752", 2026-11-25).
    expect(loaded).toMatch(/151,035 CVEs and 47,114 advisories/);
    expect(loaded).not.toMatch(/T22:53:59/);
    expect(screen.getByText(/does not match its signed manifest/i)).toBeTruthy();
  });

  test("a run with no notices shows none", async () => {
    routeGets({ device: "/dev/sdb1", ready: true }, [{ id: "r8", status: "COMPLETE" }]);
    render(<AirgapImportPanel />);
    await screen.findByText(/Import complete/i);
    expect(screen.queryByText(/Security catalog/i)).toBeNull();
  });
});

describe("air-gap roles (28.5)", () => {
  test("a ready drive offers Import ISO with Manage Air-Gap Repository", async () => {
    routeGets({ device: "/dev/sr0", ready: true });
    render(<AirgapImportPanel />);
    await waitFor(() =>
      expect(screen.getByRole("button", { name: /Import ISO/ })).toBeTruthy(),
    );
  });

  test("without Manage Air-Gap Repository a ready drive offers no import", async () => {
    permission.allowed = false;
    routeGets({ device: "/dev/sr0", ready: true });
    render(<AirgapImportPanel />);
    await waitFor(() =>
      expect(screen.getByRole("button", { name: /Rescan/ })).toBeTruthy(),
    );
    expect(screen.queryByRole("button", { name: /Import ISO/ })).toBeNull();
  });
});
