// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// What restate 4.1.0.5 skips on purpose -- cloud-only files and macOS
// protected paths -- is counted on the hosts table, quietly: the capture is
// complete.  Files it could not read stay the warning they were.

import React from "react";
import { render, screen } from "@testing-library/react";
import { vi, describe, test, expect } from "vitest";

vi.mock("react-i18next", async () => {
  const { t } = await import("../TimeSync/_i18nMock");
  return { useTranslation: () => ({ t, i18n: { language: "en" } }) };
});

import type { BackupHost, BackupRun } from "../../../Services/backups";
import { skippedOf } from "../../../Components/Backups/backupLabels";
import BackupStatusCell from "../../../Components/Backups/BackupStatusCell";

const capture = (result: Record<string, unknown>) =>
  ({ id: "c", action: "capture", status: "ok", result } as unknown as BackupRun);

const ONEDRIVE = "/Users/j/Library/CloudStorage/OneDrive-Home";

describe("skippedOf", () => {
  test("an older restate reports neither, and nothing is said", () => {
    expect(skippedOf(null)).toBeNull();
    expect(skippedOf(capture({ files: 3 }))).toBeNull();
    expect(skippedOf(capture({ skipped_cloud_only: { count: 0 } }))).toBeNull();
  });

  test("both counts, with the cloud folders then the paths for the tip", () => {
    expect(skippedOf(capture({
      skipped_cloud_only: { count: 11400, providers: [ONEDRIVE], first: [`${ONEDRIVE}/a.jpg`] },
      skipped_protected: { count: 2, first: [{ path: "/Library/x", reason: "Operation not permitted" }, "/y"] },
    }))).toEqual({
      cloudOnly: 11400,
      protectedPaths: 2,
      tip: [ONEDRIVE, `${ONEDRIVE}/a.jpg`, "/Library/x: Operation not permitted", "/y"],
    });
  });
});

const row = (result: Record<string, unknown>) =>
  ({
    host_id: "h", fqdn: "macbookair", equipped: true, status: "ok", running: null,
    last_good_capture: capture(result),
  } as unknown as BackupHost);

describe("the hosts table's status cell", () => {
  test("skipped files are counted with separators, not as a warning", () => {
    render(<BackupStatusCell storageHost={false} row={row({
      skipped_cloud_only: { count: 11400, providers: [ONEDRIVE], first: [] },
      skipped_protected: { count: 154, first: [] },
    })} />);
    const line = screen.getByText("Cloud-only files skipped: 11,400 · Protected files skipped: 154");
    expect(line).toBeInTheDocument();
  });

  test("only the count there is", () => {
    render(<BackupStatusCell storageHost={false} row={row({ skipped_cloud_only: { count: 9 } })} />);
    expect(screen.getByText("Cloud-only files skipped: 9")).toBeInTheDocument();
    expect(screen.queryByText(/Protected files skipped/)).toBeNull();
  });

  test("files restate could not read still come first", () => {
    render(<BackupStatusCell storageHost={false} row={row({
      unreadable: { count: 3, first: ["/a"] },
      skipped_cloud_only: { count: 9 },
    })} />);
    expect(screen.getByText("Files not read: 3")).toBeInTheDocument();
    expect(screen.queryByText(/Cloud-only/)).toBeNull();
  });
});
