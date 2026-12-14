import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { createBotToken, getBotTokenCalls, getBotTokens, revokeBotToken, type BotRole } from "./deskApi";

const ROLES: [BotRole, string][] = [["macro", "Macro analyst"], ["research", "Research analyst"], ["post_trade_review", "Post-trade reviewer"]];

function when(value: string) {
  return new Date(value).toLocaleString("en-US", { dateStyle: "medium", timeStyle: "short", timeZone: "America/New_York" });
}

export function BotTokensPanel() {
  const queryClient = useQueryClient();
  const tokensQuery = useQuery({ queryKey: ["bot-tokens"], queryFn: getBotTokens });
  const callsQuery = useQuery({ queryKey: ["bot-tokens", "calls"], queryFn: getBotTokenCalls });
  // The raw token exists only in this response: it is never fetched again.
  const [created, setCreated] = useState<{ name: string; token: string } | null>(null);
  const refresh = () => queryClient.invalidateQueries({ queryKey: ["bot-tokens"] });
  const create = useMutation({
    mutationFn: createBotToken,
    onSuccess: async (data) => {
      setCreated({ name: data.bot_token.name, token: data.token });
      await refresh();
    },
  });
  const revoke = useMutation({ mutationFn: revokeBotToken, onSuccess: refresh });
  const tokens = tokensQuery.data?.bot_tokens ?? [];
  const calls = callsQuery.data?.calls ?? [];

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setCreated(null);
    create.mutate({ name: String(form.get("name") ?? "").trim(), role: String(form.get("role")) as BotRole });
  }

  return (
    <section className="content-section" aria-labelledby="bot-tokens-heading">
      <div className="section-heading">
        <div><h2 id="bot-tokens-heading">Analyst bots</h2></div>
        <span className="muted">Read your desk and write only their own memo role</span>
      </div>
      <p className="muted">Bots cannot trade, change settings, manage credentials or run jobs.</p>
      <form className="filter-bar" aria-label="New bot token" onSubmit={submit}>
        <label>Name<input name="name" required maxLength={64} pattern="[A-Za-z0-9][A-Za-z0-9_.\-]{0,63}" /></label>
        <label>Role
          <select name="role" defaultValue="macro">
            {ROLES.map(([role, label]) => <option key={role} value={role}>{label}</option>)}
          </select>
        </label>
        <button type="submit" disabled={create.isPending}>{create.isPending ? "Creating…" : "Create token"}</button>
      </form>
      {create.isError && <p className="inline-alert" role="alert">Token not created: {create.error.message}</p>}
      {created &&
        <div className="stale-note" role="status">
          <p>Copy the token for {created.name} now. It is not shown again.</p>
          <code>{created.token}</code>
          <div className="backtest-form-actions">
            <button type="button" className="secondary-button" onClick={() => void navigator.clipboard?.writeText(created.token)}>Copy</button>
            <button type="button" className="secondary-button" onClick={() => setCreated(null)}>Done</button>
          </div>
        </div>}
      {tokensQuery.isPending ? <p className="state" role="status">Loading bot tokens…</p>
        : tokensQuery.isError ? <p className="inline-alert" role="alert">Bot tokens are unavailable.</p>
        : !tokens.length ? <p className="state state-empty">No bot token has been created.</p>
        : <div className="table-scroll"><table aria-label="Bot tokens">
          <thead><tr><th>Name</th><th>Role</th><th>Created</th><th>Status</th><th /></tr></thead>
          <tbody>
            {tokens.map((token) =>
              <tr key={token.id}>
                <td>{token.name}</td>
                <td>{ROLES.find(([role]) => role === token.role)?.[1] ?? token.role}</td>
                <td>{when(token.created_at)}</td>
                <td>{token.revoked_at ? `Revoked ${when(token.revoked_at)}` : "Active"}</td>
                <td>{!token.revoked_at &&
                  <button type="button" className="secondary-button" disabled={revoke.isPending} onClick={() => revoke.mutate(token.id)}>Revoke</button>}</td>
              </tr>)}
          </tbody>
        </table></div>}
      {revoke.isError && <p className="inline-alert" role="alert">Token not revoked: {revoke.error.message}</p>}
      <h3>Recent bot calls</h3>
      {callsQuery.isPending ? <p className="state" role="status">Loading bot calls…</p>
        : callsQuery.isError ? <p className="inline-alert" role="alert">Bot calls are unavailable.</p>
        : !calls.length ? <p className="state state-empty">No bot has called the desk yet.</p>
        : <div className="table-scroll"><table aria-label="Recent bot calls">
          <thead><tr><th>When</th><th>Bot</th><th>Call</th><th>Outcome</th></tr></thead>
          <tbody>
            {calls.map((call) =>
              <tr key={call.id}>
                <td>{when(call.occurred_at)}</td>
                <td>{call.token_name ?? "Unknown"}</td>
                <td>{call.method} {call.route ?? "unlisted route"}</td>
                <td>{call.outcome} · {call.status_code}</td>
              </tr>)}
          </tbody>
        </table></div>}
    </section>
  );
}
