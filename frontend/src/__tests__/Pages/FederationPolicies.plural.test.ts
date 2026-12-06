// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// The federation Assign dialog's push-status line once read "(1 attempts)":
// the real English catalog must pick the singular for one attempt.
import { describe, expect, it } from "vitest";
import i18next from "i18next";
import en from "../../../public/locales/en/translation.json";

describe("policies.assign.statusLineWithAttempts plural", () => {
  it("is singular for one attempt and plural otherwise", async () => {
    const i18n = i18next.createInstance();
    await i18n.init({ lng: "en", resources: { en: { translation: en } } });
    const line = (n: number) =>
      i18n.t("policies.assign.statusLineWithAttempts", { status: "dead", attempts: n, count: n });
    expect(line(1)).toBe("Push status: dead (1 attempt)");
    expect(line(5)).toBe("Push status: dead (5 attempts)");
  });
});
