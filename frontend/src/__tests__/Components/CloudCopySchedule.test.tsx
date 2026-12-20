// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import { fireEvent, render, screen, within } from "@testing-library/react";
import { vi, test, expect } from "vitest";
import type { TFunction } from "i18next";

const t = (key: string, fallback?: string, vars?: Record<string, unknown>) =>
  String(fallback ?? key).replace(/{{(\w+)}}/g, (_m, k) => String(vars?.[k] ?? ""));

vi.mock("react-i18next", () => ({ useTranslation: () => ({ t }) }));

import {
  IntervalField, ScheduleLines, coverageAttention, coverageText,
} from "../../Components/Backups/CloudCopySchedule";
import type { CloudCopy, CloudCopySchedule } from "../../Services/backupCloudCopy";

const T = t as unknown as TFunction;
const TB = 1024 ** 4;

const plan: CloudCopySchedule = {
  rate_bps: 8 * 1024 ** 2, measured: true, window_minutes: 660, night_bytes: 3e11,
  total_bytes: 8 * TB, first_copy_bytes: 6.8 * TB, first_copy_datasets: ["zfs-pool/gdr"],
  first_copy_nights: 22, cycle_nights: 26, cycle_too_slow: false, steady_hours_per_night: 3.9,
  monthly_usd_first_year: 17.5, monthly_usd_steady: 41.2, late: [], interval_days: 90, automatic: true,
  auto: { days: 90, fits: true, load_bytes: 1.1e11, night_bytes: 3.2e11, load_percent: 35,
          hours_per_night: 3.9, rate_bps: 8e6, measured: true, night_minutes: 660 },
};

const copy = (over: Partial<CloudCopy> = {}): CloudCopy => ({ id: "c1", schedule: plan, ...over } as CloudCopy);

test("the card names the automatic band and why", () => {
  render(<ScheduleLines copy={copy()} />);
  expect(screen.getByText("Full every 90 days (automatic): 8.00 TB at 8.0 MB/s needs about 3.9 h a night.")).toBeInTheDocument();
  expect(screen.getByText(/First copy still to send: 6\.80 TB \(nights needed at this rate: 22\)/)).toBeInTheDocument();
  expect(screen.getByText(/about \$17\.50 in the first year, \$41\.20/)).toBeInTheDocument();
});

test("a hand-set interval shows what automatic would choose, and a copy that cannot fit says so", () => {
  render(<ScheduleLines copy={copy({ schedule: { ...plan, automatic: false, interval_days: 30, cycle_too_slow: true,
                                                    auto: { ...plan.auto!, fits: false, load_percent: 140 } } })} />);
  expect(screen.getByText("Full every 30 days (set by hand; automatic would choose 90 days).")).toBeInTheDocument();
  expect(screen.getByText(/need 140% of the shortest night/)).toBeInTheDocument();
  expect(screen.getByText(/more than half of the full interval \(30 days\)/)).toBeInTheDocument();
});

test("no schedule (Community or an older engine) shows nothing", () => {
  const { container } = render(<ScheduleLines copy={copy({ schedule: null })} />);
  expect(container).toBeEmptyDOMElement();
});

test("coverage words name the pools and the datasets", () => {
  expect(coverageText(T, "offsite_missing", { pools: ["zfs-pool"], copy: false })).toMatch(/data pools \(zfs-pool\) have no off-site copy/);
  const gaps = { pools: [], copy: true, uncovered: [{ name: "zfs-pool/tmp", bytes: TB, reason: "excluded" as const }],
                 first_copy: [{ name: "zfs-pool/gdr", bytes: 2 * TB, bytes_sent: 1 }] };
  expect(coverageText(T, "offsite_uncovered", gaps)).toBe("Not backed up anywhere: zfs-pool/tmp (1.00 TB) on the storage host are not in the cloud copy.");
  const items = coverageAttention(T, copy({ coverage: gaps }), "nas: ");
  expect(items.map(i => i.severity)).toEqual(["error", "warning"]);
  expect(items[0].text).toMatch(/^nas: Not backed up anywhere: zfs-pool\/tmp .* Datasets to leave out/);
});

test("the interval field is Automatic by default and offers the bands and a number", () => {
  const onChange = vi.fn();
  const { rerender } = render(<IntervalField settings={{ full_every_days: "auto" } as never} suggested={90} onChange={onChange} />);
  fireEvent.mouseDown(screen.getByRole("combobox"));
  const list = within(screen.getByRole("listbox"));
  expect(list.getByText("Automatic (90 days now)")).toBeInTheDocument();
  fireEvent.click(list.getByText("Every 60 days"));
  expect(onChange).toHaveBeenCalledWith({ full_every_days: 60, full_every_manual: true });
  rerender(<IntervalField settings={{ full_every_days: 45, full_every_manual: true } as never} suggested={90} onChange={onChange} />);
  expect(screen.getByText("Automatic would choose 90 days.")).toBeInTheDocument();
  fireEvent.change(screen.getByRole("spinbutton"), { target: { value: "120" } });
  expect(onChange).toHaveBeenLastCalledWith({ full_every_days: 120, full_every_manual: true });
});
