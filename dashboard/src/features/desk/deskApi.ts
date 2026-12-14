import { getJson } from "../../api/client";

export type DeskContact = { masked: string; status: "verified" | "changed" | "unavailable" };

export type DeskPreferences = {
  automation_enabled: boolean;
  email_alerts_enabled: boolean;
  contact: DeskContact | null;
  version: number;
  updated_at: string | null;
};

export type DeskPreferencesInput = Pick<DeskPreferences, "automation_enabled" | "email_alerts_enabled" | "version">;

export type BotRole = "macro" | "research" | "post_trade_review";

export type BotToken = {
  id: string;
  name: string;
  role: BotRole;
  scopes: string[];
  created_at: string;
  revoked_at: string | null;
};

export type BotTokenCall = {
  id: number;
  token_id: string | null;
  token_name: string | null;
  role: string | null;
  method: string;
  route: string | null;
  outcome: string;
  status_code: number;
  occurred_at: string;
};

const json = { "content-type": "application/json" };

export function getDeskPreferences(): Promise<{ preferences: DeskPreferences }> {
  return getJson("/api/desk/preferences");
}

export function saveDeskPreferences(input: DeskPreferencesInput): Promise<{ preferences: DeskPreferences }> {
  return getJson("/api/desk/preferences", { method: "PUT", headers: json, body: JSON.stringify(input) });
}

export function getBotTokens(): Promise<{ bot_tokens: BotToken[] }> {
  return getJson("/api/bot-tokens");
}

export function createBotToken(input: { name: string; role: BotRole }): Promise<{ bot_token: BotToken; token: string }> {
  return getJson("/api/bot-tokens", { method: "POST", headers: json, body: JSON.stringify(input) });
}

export function revokeBotToken(tokenId: string): Promise<{ bot_token: BotToken }> {
  return getJson(`/api/bot-tokens/${encodeURIComponent(tokenId)}/revoke`, { method: "POST" });
}

export function getBotTokenCalls(): Promise<{ calls: BotTokenCall[]; next_before_id: number | null }> {
  return getJson("/api/bot-token-calls?limit=20");
}
