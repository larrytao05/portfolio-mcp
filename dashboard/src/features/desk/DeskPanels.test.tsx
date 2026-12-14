import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../../api/client";
import { BotTokensPanel } from "./BotTokensPanel";
import { DeskPreferencesPanel } from "./DeskPreferencesPanel";
import type { DeskPreferences } from "./deskApi";

const api = vi.hoisted(() => ({
  getDeskPreferences: vi.fn(), saveDeskPreferences: vi.fn(),
  getBotTokens: vi.fn(), createBotToken: vi.fn(), revokeBotToken: vi.fn(), getBotTokenCalls: vi.fn(),
}));
vi.mock("./deskApi", () => api);

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
}

const paused: DeskPreferences = {
  automation_enabled: false, email_alerts_enabled: false, contact: null, version: 0, updated_at: null,
};

afterEach(cleanup);
beforeEach(() => vi.resetAllMocks());

describe("DeskPreferencesPanel", () => {
  it("starts paused and saves the opened version", async () => {
    api.getDeskPreferences.mockResolvedValue({ preferences: paused });
    api.saveDeskPreferences.mockResolvedValue({ preferences: { ...paused, automation_enabled: true, version: 1 } });
    wrap(<DeskPreferencesPanel />);

    expect(await screen.findByText("Paused")).toBeTruthy();
    expect(screen.getByText(/opting in uses your verified sign-in email/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Run scheduled jobs" }));

    await screen.findByText("Running");
    expect(api.saveDeskPreferences).toHaveBeenCalledWith({ automation_enabled: true, email_alerts_enabled: false, version: 0 });
  });

  it("shows only the masked contact and holds alerts when it changed", async () => {
    api.getDeskPreferences.mockResolvedValue({
      preferences: { ...paused, email_alerts_enabled: true, contact: { masked: "l***@example.com", status: "changed" }, version: 2 },
    });
    wrap(<DeskPreferencesPanel />);

    expect(await screen.findByText(/l\*\*\*@example.com · Changed since opt-in/)).toBeTruthy();
  });

  it("explains a conflict and reloads the saved values", async () => {
    api.getDeskPreferences.mockResolvedValue({ preferences: paused });
    api.saveDeskPreferences.mockRejectedValue(new ApiError(409, "stale"));
    wrap(<DeskPreferencesPanel />);

    fireEvent.click(await screen.findByRole("button", { name: "Email me alerts" }));

    expect(await screen.findByText(/changed elsewhere/)).toBeTruthy();
    await waitFor(() => expect(api.getDeskPreferences).toHaveBeenCalledTimes(2));
  });
});

describe("DeskPreferencesPanel opt-in", () => {
  it("explains that a verified paper account comes first and shows the refusal", async () => {
    api.getDeskPreferences.mockResolvedValue({ preferences: paused });
    api.saveDeskPreferences.mockRejectedValue(
      new ApiError(422, "Link a verified paper account before running scheduled jobs"),
    );
    wrap(<DeskPreferencesPanel />);

    expect(await screen.findByText(/only after you link a verified paper account/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Run scheduled jobs" }));
    expect(await screen.findByText(/Link a verified paper account before running/)).toBeTruthy();
    expect(screen.getByText("Paused")).toBeTruthy();
  });
});

describe("BotTokensPanel", () => {
  it("shows a new token once and lists scoped calls", async () => {
    const token = { id: "t1", name: "macro-bot", role: "macro", scopes: [], created_at: "2026-12-14T15:00:00Z", revoked_at: null };
    api.getBotTokens.mockResolvedValueOnce({ bot_tokens: [] }).mockResolvedValue({ bot_tokens: [token] });
    api.getBotTokenCalls.mockResolvedValue({
      calls: [{ id: 1, token_id: "t1", token_name: "macro-bot", role: "macro", method: "POST", route: "/api/memos/{memo_role}", outcome: "allowed", status_code: 201, occurred_at: "2026-12-14T15:01:00Z" }],
      next_before_id: null,
    });
    api.createBotToken.mockResolvedValue({ bot_token: token, token: "pmcp_secret-once" });
    api.revokeBotToken.mockResolvedValue({ bot_token: { ...token, revoked_at: "2026-12-14T16:00:00Z" } });
    wrap(<BotTokensPanel />);

    expect(await screen.findByText("POST /api/memos/{memo_role}")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "macro-bot" } });
    fireEvent.click(screen.getByRole("button", { name: "Create token" }));

    expect(await screen.findByText("pmcp_secret-once")).toBeTruthy();
    expect(api.createBotToken.mock.calls[0][0]).toEqual({ name: "macro-bot", role: "macro" });
    fireEvent.click(screen.getByRole("button", { name: "Done" }));
    expect(screen.queryByText("pmcp_secret-once")).toBeNull();

    fireEvent.click(await screen.findByRole("button", { name: "Revoke" }));
    await waitFor(() => expect(api.revokeBotToken).toHaveBeenCalled());
    expect(api.revokeBotToken.mock.calls[0][0]).toBe("t1");
  });
});
