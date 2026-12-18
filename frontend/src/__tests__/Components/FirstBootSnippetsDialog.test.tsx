// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// "Use in your images" (ROADMAP 28.27): single- and multi-tenant forms, the
// request each sends, the tabs, copying (audited) and the Hosts-page button.

import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { vi, beforeEach, test, expect, describe } from "vitest";

vi.mock("react-i18next", () => {
  const value = {
    t: (k: string, f?: string | Record<string, unknown>) => (typeof f === "string" ? f : k),
    i18n: { language: "en" },
  };
  return { useTranslation: () => value };
});

vi.mock("../../Services/firstBootSnippets", () => ({
  firstBootSnippetsService: { context: vi.fn(), generate: vi.fn(), copied: vi.fn() },
}));

const writeText = vi.hoisted(() => vi.fn());
vi.mock("../../utils/clipboard", () => ({ copyToClipboard: writeText }));

vi.mock("../../Services/permissions", () => ({
  hasPermission: vi.fn(),
  SecurityRoles: { APPROVE_HOST_REGISTRATION: "Approve Host Registration", MANAGE_TENANTS: "Manage Tenants" },
}));

import { firstBootSnippetsService } from "../../Services/firstBootSnippets";
import type { FirstBootContext, FirstBootSnippets } from "../../Services/firstBootSnippets";
import { hasPermission } from "../../Services/permissions";
import FirstBootSnippetsDialog, { buildRequest } from "../../Components/FirstBootSnippetsDialog";
import FirstBootSnippetsButton from "../../Components/FirstBootSnippetsButton";

const SINGLE: FirstBootContext = {
  multitenant: false,
  server_url: "https://sm.example.com",
  recipe_source: "engine",
  families: ["ubuntu"],
  can_generate_token: false,
  credential: "registration_key",
};
const MULTI: FirstBootContext = { ...SINGLE, multitenant: true, can_generate_token: true, credential: "enrollment_token" };

const RESULT: FirstBootSnippets = {
  server_url: "https://sm.example.com",
  multitenant: false,
  credential: "none",
  token: null,
  token_generated: false,
  requires_approval: true,
  recipe_source: "engine",
  families: ["ubuntu"],
  cloud_config: "#cloud-config\nwrite_files: []\n",
  powershell: "$ErrorActionPreference = 'Stop'\n",
  shell: "#!/bin/sh\nset -u\n",
};

beforeEach(() => {
  vi.mocked(firstBootSnippetsService.context).mockReset();
  vi.mocked(firstBootSnippetsService.generate).mockReset();
  vi.mocked(firstBootSnippetsService.copied).mockReset().mockResolvedValue(undefined);
  writeText.mockReset().mockResolvedValue(true);
});

describe("FirstBootSnippetsDialog", () => {
  test("single-tenant: no token, warning shown, snippets in tabs, copy audited", async () => {
    vi.mocked(firstBootSnippetsService.context).mockResolvedValue(SINGLE);
    vi.mocked(firstBootSnippetsService.generate).mockResolvedValue(RESULT);
    render(<FirstBootSnippetsDialog open onClose={vi.fn()} />);

    expect(await screen.findByDisplayValue("https://sm.example.com")).toBeInTheDocument();
    expect(screen.getByText(/contain a secret/)).toBeInTheDocument();
    expect(screen.getByText(/expires soon or allows a limited number of uses/)).toBeInTheDocument();
    expect(screen.getByText(/single-tenant, so there is no enrollment token/)).toBeInTheDocument();

    fireEvent.click(screen.getByText("Generate snippets"));
    await waitFor(() => expect(firstBootSnippetsService.generate).toHaveBeenCalledWith({
      server_url: "https://sm.example.com",
      registration_key: null,
    }));
    expect(await screen.findByText(/wait for approval on the Hosts page/)).toBeInTheDocument();
    expect(screen.getByTestId("first-boot-cloud_config")).toHaveValue(RESULT.cloud_config);

    fireEvent.click(screen.getByText("Windows (PowerShell)"));
    expect(screen.getByTestId("first-boot-powershell")).toHaveValue(RESULT.powershell);
    fireEvent.click(screen.getByText("Copy"));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(RESULT.powershell));
    expect(firstBootSnippetsService.copied).toHaveBeenCalledWith("powershell");
    expect(await screen.findByText("Copied")).toBeInTheDocument();

    fireEvent.click(screen.getByText("Shell script (BSD, macOS, kickstart)"));
    expect(screen.getByTestId("first-boot-shell")).toHaveValue(RESULT.shell);
  });

  test("a failed copy says so and is not audited", async () => {
    vi.mocked(firstBootSnippetsService.context).mockResolvedValue(SINGLE);
    vi.mocked(firstBootSnippetsService.generate).mockResolvedValue(RESULT);
    writeText.mockResolvedValue(false);
    render(<FirstBootSnippetsDialog open onClose={vi.fn()} />);
    fireEvent.click(await screen.findByText("Generate snippets"));
    fireEvent.click(await screen.findByText("Copy"));
    expect(await screen.findByText(/copy it by hand/)).toBeInTheDocument();
    expect(firstBootSnippetsService.copied).not.toHaveBeenCalled();
  });

  test("multi-tenant: generates a token for the tenant and shows it once", async () => {
    vi.mocked(firstBootSnippetsService.context).mockResolvedValue(MULTI);
    vi.mocked(firstBootSnippetsService.generate).mockResolvedValue({
      ...RESULT, multitenant: true, credential: "enrollment_token", token: "sme_NEW",
      token_generated: true, requires_approval: false,
    });
    render(<FirstBootSnippetsDialog open onClose={vi.fn()} tenantId="T1" />);
    fireEvent.click(await screen.findByText("Generate snippets"));
    await waitFor(() => expect(firstBootSnippetsService.generate).toHaveBeenCalledWith({
      server_url: "https://sm.example.com",
      generate: { tenant_id: "T1", label: "Image enrollment", expires_in_days: 7, never_expires: false, max_uses: null },
    }));
    expect(await screen.findByDisplayValue("sme_NEW")).toBeInTheDocument();
  });

  test("multi-tenant: a pasted token is sent as is", async () => {
    vi.mocked(firstBootSnippetsService.context).mockResolvedValue(MULTI);
    vi.mocked(firstBootSnippetsService.generate).mockResolvedValue(RESULT);
    render(<FirstBootSnippetsDialog open onClose={vi.fn()} initialToken="sme_HAVE" />);
    expect(await screen.findByDisplayValue("sme_HAVE")).toBeInTheDocument();
    fireEvent.click(screen.getByText("Generate snippets"));
    await waitFor(() => expect(firstBootSnippetsService.generate).toHaveBeenCalledWith({
      server_url: "https://sm.example.com",
      enrollment_token: "sme_HAVE",
    }));
  });

  test("errors from the server are shown", async () => {
    vi.mocked(firstBootSnippetsService.context).mockRejectedValue({
      response: { data: { detail: "Permission denied: MANAGE_TENANTS role required" } },
    });
    render(<FirstBootSnippetsDialog open onClose={vi.fn()} />);
    expect(await screen.findByText(/MANAGE_TENANTS role required/)).toBeInTheDocument();
  });

  test("a refused generation is shown", async () => {
    vi.mocked(firstBootSnippetsService.context).mockResolvedValue(SINGLE);
    vi.mocked(firstBootSnippetsService.generate).mockRejectedValue({});
    render(<FirstBootSnippetsDialog open onClose={vi.fn()} />);
    fireEvent.click(await screen.findByText("Generate snippets"));
    expect(await screen.findByText("Could not generate the snippets.")).toBeInTheDocument();
  });

  test("close forgets the snippets", async () => {
    const onClose = vi.fn();
    vi.mocked(firstBootSnippetsService.context).mockResolvedValue(SINGLE);
    render(<FirstBootSnippetsDialog open onClose={onClose} />);
    fireEvent.click(await screen.findByText("Close"));
    expect(onClose).toHaveBeenCalled();
  });
});

describe("buildRequest", () => {
  const form = {
    serverUrl: " https://x ", mode: "generate" as const, label: " img ", expiresInDays: "",
    maxUses: "5", token: "", registrationKey: " rk_1 ",
  };
  test("single-tenant sends only the registration key", () => {
    expect(buildRequest(form, SINGLE)).toEqual({ server_url: "https://x", registration_key: "rk_1" });
  });
  test("multi-tenant generate trims and converts", () => {
    expect(buildRequest(form, MULTI, null)).toEqual({
      server_url: "https://x",
      generate: { tenant_id: null, label: "img", expires_in_days: null, never_expires: true, max_uses: 5 },
    });
  });
  test("empty server URL means the default", () => {
    expect(buildRequest({ ...form, serverUrl: "" }, SINGLE).server_url).toBeNull();
  });
});

describe("FirstBootSnippetsButton", () => {
  test("shown to admins and opens the dialog", async () => {
    vi.mocked(hasPermission).mockImplementation(async (p) => p === "Approve Host Registration");
    vi.mocked(firstBootSnippetsService.context).mockResolvedValue(SINGLE);
    render(<FirstBootSnippetsButton />);
    fireEvent.click(await screen.findByText("Use in your images"));
    expect(await screen.findByText("Generate snippets")).toBeInTheDocument();
  });

  test("hidden without the permission", async () => {
    vi.mocked(hasPermission).mockReset().mockResolvedValue(false);
    render(<FirstBootSnippetsButton />);
    await waitFor(() => expect(hasPermission).toHaveBeenCalledWith("Manage Tenants"));
    expect(screen.queryByText("Use in your images")).toBeNull();
  });
});
