// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// What Equip for backup did about Microsoft Defender's scanning of restate,
// and the other antivirus products it never changes (2026-12-02).

import { render, screen } from "@testing-library/react";
import { vi, describe, test, expect } from "vitest";

vi.mock("react-i18next", async () => {
  const { t } = await import("../TimeSync/_i18nMock");
  return { useTranslation: () => ({ t, i18n: { language: "en" } }) };
});

import AntivirusExclusionNote from "../../../Components/Backups/AntivirusExclusionNote";
import type { BackupEquipState } from "../../../Services/backups";

const ok = (over: Partial<BackupEquipState>): BackupEquipState => ({
  status: "ok", reason: null, detail: null, installed: "3.6.0.0",
  requested_at: null, finished_at: null, ...over,
});

describe("AntivirusExclusionNote", () => {
  test.each(["added", "present"] as const)("an exclusion that is in place (%s)", (status) => {
    render(<AntivirusExclusionNote equip={ok({ defender_exclusion: status })} />);
    expect(screen.getByText(
      "Microsoft Defender: restate is excluded from real-time scanning (a process exclusion)",
    )).toBeInTheDocument();
    expect(screen.getAllByLabelText(/^A process exclusion stops real-time scanning/).length).toBeGreaterThan(0);
  });

  test("a blocked exclusion says so", () => {
    render(<AntivirusExclusionNote equip={ok({ defender_exclusion: "blocked", detail: "tamper" })} />);
    expect(screen.getByText(/tamper protection or a policy blocked the exclusion/)).toBeInTheDocument();
  });

  test("other products are named with what to do", () => {
    render(<AntivirusExclusionNote equip={ok({ defender_exclusion: "no_defender", antivirus_exclusions: [
      { product: "CrowdStrike Falcon Sensor", status: "manual" },
      { product: "Norton 360", status: "not_supported" },
    ] })} />);
    expect(screen.getByText(
      "CrowdStrike Falcon Sensor: add a process exclusion for restate in its management console",
    )).toBeInTheDocument();
    expect(screen.getByText(
      "Norton 360: SysManage cannot add an exclusion for restate to this product",
    )).toBeInTheDocument();
    expect(screen.queryByText(/Microsoft Defender/)).toBeNull();
  });

  test("nothing without a good Equip that reported something", () => {
    const { container, rerender } = render(<AntivirusExclusionNote equip={null} />);
    expect(container).toBeEmptyDOMElement();
    rerender(<AntivirusExclusionNote equip={ok({})} />);
    expect(container).toBeEmptyDOMElement();
    rerender(<AntivirusExclusionNote equip={ok({ defender_exclusion: "no_defender" })} />);
    expect(container).toBeEmptyDOMElement();
    rerender(<AntivirusExclusionNote equip={{ ...ok({ defender_exclusion: "added" }), status: "failed" }} />);
    expect(container).toBeEmptyDOMElement();
  });

  test("a console product with its vendor says where to exclude which file", () => {
    render(<AntivirusExclusionNote equip={ok({ antivirus_exclusions: [
      { product: "CrowdStrike Falcon", status: "manual", vendor: "crowdstrike", exclude: "/usr/sbin/restate" },
      { product: "Sophos", status: "manual", vendor: "sophos", exclude: "/usr/sbin/restate" },
      { product: "Trellix", status: "manual", vendor: "trellix", exclude: "/usr/sbin/restate" },
      { product: "SentinelOne", status: "manual", vendor: "sentinelone", exclude: "/usr/sbin/restate" },
      { product: "Symantec", status: "manual", vendor: "symantec", exclude: "C:\\Program Files\\restate\\restate.exe" },
      { product: "Cortex XDR", status: "manual" },
    ] })} />);
    expect(screen.getByText(/^CrowdStrike Falcon: in the Falcon console, .*\/usr\/sbin\/restate/)).toBeInTheDocument();
    expect(screen.getByText(/^Sophos: in Sophos Central/)).toBeInTheDocument();
    expect(screen.getByText(/^Trellix: in Trellix ePO/)).toBeInTheDocument();
    expect(screen.getByText(/^SentinelOne: in the SentinelOne management console/)).toBeInTheDocument();
    expect(screen.getByText(/^Symantec: in Symantec Endpoint Protection Manager/)).toBeInTheDocument();
    expect(screen.getByText("Cortex XDR: add a process exclusion for restate in its management console")).toBeInTheDocument();
  });
});
