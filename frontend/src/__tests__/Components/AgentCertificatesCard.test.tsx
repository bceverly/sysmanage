// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Agent certificates card (ROADMAP 25.10): shows the mode and who is not
// ready, and asks before enforcing when the server says hosts would be cut off.

import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { vi, beforeEach, test, expect } from "vitest";

vi.mock("react-i18next", () => {
  const value = {
    t: (k: string, f?: string | Record<string, unknown>) => (typeof f === "string" ? f : k),
    i18n: { language: "en" },
  };
  return { useTranslation: () => value };
});

vi.mock("../../Services/agentCertificates", () => ({
  agentCertificatesService: { get: vi.fn(), setMode: vi.fn(), requestCertificates: vi.fn() },
}));

import { agentCertificatesService } from "../../Services/agentCertificates";
import type { AgentCertificateSettings } from "../../Services/agentCertificates";
import AgentCertificatesCard from "../../Components/AgentCertificatesCard";

// The role this page needs (28.5): held unless a test says otherwise.
const role = vi.hoisted(() => ({ held: true }));
vi.mock('../../Services/usePermission', () => ({ usePermission: () => role.held }));

const SETTINGS: AgentCertificateSettings = {
  mode: "optional",
  modes: ["off", "optional", "enforced"],
  fleet: {
    approved: 3, presenting: 2, not_presenting: 1, expiring: 0, expired: 0,
    not_ready: [{ id: "h3", fqdn: "old-agent.example.com", status: "none" }],
  },
};

beforeEach(() => {
  vi.mocked(agentCertificatesService.get).mockResolvedValue(SETTINGS);
  vi.mocked(agentCertificatesService.setMode).mockReset();
});

const chooseEnforced = async () => {
  fireEvent.mouseDown(await screen.findByRole("combobox"));
  fireEvent.click(within(await screen.findByRole("listbox")).getByText("Enforced"));
};

test("shows the mode and the hosts that are not ready", async () => {
  render(<AgentCertificatesCard />);
  expect(await screen.findByText("old-agent.example.com")).toBeInTheDocument();
  expect(screen.getByRole("combobox")).toHaveTextContent("Optional");
});

test("asks before enforcing when hosts are not presenting, then enforces", async () => {
  vi.mocked(agentCertificatesService.setMode)
    .mockRejectedValueOnce({
      response: { status: 409, data: { detail: {
        code: "hosts_not_presenting", count: 1, message: "1 approved host(s) have not presented",
      } } },
    })
    .mockResolvedValueOnce({ ...SETTINGS, mode: "enforced" });
  render(<AgentCertificatesCard />);
  await chooseEnforced();
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(await screen.findByText("1 approved host(s) have not presented")).toBeInTheDocument();
  expect(agentCertificatesService.setMode).toHaveBeenLastCalledWith("enforced", false);
  fireEvent.click(screen.getByRole("button", { name: "Enforce anyway" }));
  await waitFor(() =>
    expect(agentCertificatesService.setMode).toHaveBeenLastCalledWith("enforced", true));
});

test("a failed save says so", async () => {
  vi.mocked(agentCertificatesService.setMode).mockRejectedValueOnce(new Error("down"));
  render(<AgentCertificatesCard />);
  await chooseEnforced();
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(await screen.findByText("Could not save the agent certificate setting.")).toBeInTheDocument();
});

// 28.4: new installations enforce; an existing one keeps its mode and is
// shown the recommendation.
test("an existing installation below the recommendation is told", async () => {
  vi.mocked(agentCertificatesService.get).mockResolvedValue({
    ...SETTINGS, recommended_mode: "enforced", installation_default: "existing",
    certificates_received: true,
  });
  render(<AgentCertificatesCard />);
  expect(await screen.findByText(/Recommended: Enforced/)).toBeInTheDocument();
});

test("no recommendation once enforced; default enforcement before nginx is proven says so", async () => {
  vi.mocked(agentCertificatesService.get).mockResolvedValue({
    ...SETTINGS, mode: "enforced", recommended_mode: "enforced",
    installation_default: "applied", certificates_received: false,
  });
  render(<AgentCertificatesCard />);
  expect(await screen.findByText(/nginx has not passed any agent certificate on yet/)).toBeInTheDocument();
  expect(screen.queryByText(/Recommended: Enforced/)).not.toBeInTheDocument();
});

test("asks the hosts not presenting for a certificate and names agents too old", async () => {
  vi.mocked(agentCertificatesService.requestCertificates).mockResolvedValueOnce({
    requested: 1, failed: 0,
    agent_too_old: [{ id: "h4", fqdn: "ancient.example.com", status: "" }],
  });
  render(<AgentCertificatesCard />);
  fireEvent.click(await screen.findByText("Ask these hosts for a certificate now"));
  await waitFor(() => expect(agentCertificatesService.requestCertificates).toHaveBeenCalledWith());
  expect(await screen.findByText("ancient.example.com", { exact: false })).toBeInTheDocument();
  expect(screen.getByText(/hosts asked for a certificate/)).toBeInTheDocument();
});

test("no request button without the role", async () => {
  role.held = false;
  render(<AgentCertificatesCard />);
  expect(await screen.findByText("old-agent.example.com")).toBeInTheDocument();
  expect(screen.queryByText("Ask these hosts for a certificate now")).toBeNull();
  role.held = true;
});

test("warns when nginx does not send this server's proxy secret", async () => {
  vi.mocked(agentCertificatesService.get).mockResolvedValue({
    ...SETTINGS, nginx_proxy_status: "not_sent",
  });
  render(<AgentCertificatesCard />);
  expect(await screen.findByText(/nginx does not send the proxy secret/)).toBeInTheDocument();
});

test("warns when the server has no proxy secret, and not when all is well", async () => {
  vi.mocked(agentCertificatesService.get).mockResolvedValue({
    ...SETTINGS, nginx_proxy_status: "not_configured",
  });
  const { unmount } = render(<AgentCertificatesCard />);
  expect(await screen.findByText(/This server has no nginx proxy secret/)).toBeInTheDocument();
  unmount();
  vi.mocked(agentCertificatesService.get).mockResolvedValue({ ...SETTINGS, nginx_proxy_status: "ok" });
  render(<AgentCertificatesCard />);
  expect(await screen.findByText("old-agent.example.com")).toBeInTheDocument();
  expect(screen.queryByText(/proxy secret/)).not.toBeInTheDocument();
});
