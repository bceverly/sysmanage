// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Only a coordinator has sites: anywhere else GET /federation/sites answers
// 409, which the browser logged on every page load (2026-12-19).  The probe
// asks server-info for the role first.

import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";

vi.mock("../api", () => ({ default: { get: vi.fn() } }));

import axiosInstance from "../api";
import {
  _resetFederationLicensedCacheForTests,
  probeFederationLicensed,
} from "../federation";

const serverInfo = (body: unknown, ok = true) =>
  vi.spyOn(globalThis, "fetch").mockResolvedValue({
    ok,
    json: async () => body,
  } as Response);

describe("probeFederationLicensed", () => {
  beforeEach(() => {
    _resetFederationLicensedCacheForTests();
    localStorage.setItem("bearer_token", "x");
    vi.mocked(axiosInstance.get).mockReset();
  });
  afterEach(() => {
    vi.restoreAllMocks();
    localStorage.removeItem("bearer_token");
  });

  test("a server that is not a coordinator is never asked for sites", async () => {
    serverInfo({ federation_role: "none" });
    expect(await probeFederationLicensed()).toBe(false);
    expect(axiosInstance.get).not.toHaveBeenCalled();
  });

  test("a coordinator is asked, and its answer decides", async () => {
    serverInfo({ federation_role: "coordinator" });
    vi.mocked(axiosInstance.get).mockResolvedValue({ data: { licensed: true, sites: [] } });
    expect(await probeFederationLicensed()).toBe(true);
    expect(axiosInstance.get).toHaveBeenCalledWith("/api/v1/federation/sites");
  });

  test("when the role cannot be read, the sites answer decides", async () => {
    serverInfo({}, false);
    vi.mocked(axiosInstance.get).mockResolvedValue({ data: { licensed: false } });
    expect(await probeFederationLicensed()).toBe(false);
    expect(axiosInstance.get).toHaveBeenCalledTimes(1);
  });
});
