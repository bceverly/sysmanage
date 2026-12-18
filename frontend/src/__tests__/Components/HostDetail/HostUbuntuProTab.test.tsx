// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import { render, screen } from "@testing-library/react";
import { vi, describe, test, expect } from "vitest";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, fallback?: string) =>
      typeof fallback === "string" ? fallback : key,
    i18n: { language: "en" },
  }),
}));

vi.mock("../../../utils/locale", () => ({ appLocale: () => "en-US" }));

import HostUbuntuProTab from "../../../Components/HostDetail/HostUbuntuProTab";
import type { SysManageHost, UbuntuProInfo } from "../../../Services/hosts";

const info: UbuntuProInfo = {
  available: true,
  attached: true,
  version: "32",
  expires: null,
  account_name: "acct",
  contract_name: "contract",
  tech_support_level: "essential",
  services: [
    {
      name: "esm-infra",
      description: "",
      available: true,
      status: "enabled",
      entitled: true,
    },
  ],
};

const renderTab = (canAttachUbuntuPro: boolean) =>
  render(
    <HostUbuntuProTab
      host={{ is_agent_privileged: true } as SysManageHost}
      ubuntuProInfo={info}
      ubuntuProAttaching={false}
      ubuntuProDetaching={false}
      canAttachUbuntuPro={canAttachUbuntuPro}
      canDetachUbuntuPro={false}
      servicesEditMode={false}
      servicesSaving={false}
      servicesMessage=""
      editedServices={{}}
      handleUbuntuProAttach={vi.fn()}
      handleUbuntuProDetach={vi.fn()}
      handleServicesEditToggle={vi.fn()}
      handleServicesSave={vi.fn()}
      handleServiceToggle={vi.fn()}
      getEditedServiceLabel={() => ""}
    />,
  );

describe("HostUbuntuProTab service editing", () => {
  // The server refuses service enable/disable without ATTACH_UBUNTU_PRO
  // (ROADMAP 28.1), so the edit button is not offered without it.
  test("hides Edit services without the Attach Ubuntu Pro role", () => {
    renderTab(false);
    expect(screen.queryByTitle("Edit services")).toBeNull();
  });

  test("offers Edit services with the Attach Ubuntu Pro role", () => {
    renderTab(true);
    expect(screen.getByTitle("Edit services")).toBeTruthy();
  });
});
