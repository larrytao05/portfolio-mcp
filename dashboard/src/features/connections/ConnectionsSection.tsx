import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { connectProvider, disconnectProvider, getConnections, getSnapTradePortal, reactivateConnection, refreshPortfolio, updateAccountConnection, type Account, type ConnectionAccess, type ConnectionAccount, type ConnectionOption } from "../../api/client";
import { AlpacaPaperForm } from "./AlpacaPaperForm";
import { SnapTradeSetupForm } from "./SnapTradeSetupForm";

const ACCESS: Record<ConnectionAccess, string> = {
  paper: "Paper only",
  read_only: "Read-only",
  sample: "Sample data",
  manual_snapshot: "Manual snapshot",
};
const SETUP: Record<ConnectionOption["setup_status"], string> = {
  ready: "Ready",
  needs_setup: "Needs setup",
  not_supported: "Not set up",
  planned: "Planned",
};
const GROUPS: { access: ConnectionAccess; title: string; note: string }[] = [
  { access: "read_only", title: "Real accounts", note: "Read-only. Orders can never be sent to these accounts, and their value is never added to paper money." },
  { access: "paper", title: "Paper accounts", note: "Simulated money. Only these accounts can be used for strategies and orders." },
  { access: "sample", title: "Sample accounts", note: "Built-in sample data for local testing." },
];
const BROKERS: Record<string, "SCHWAB" | "FIDELITY"> = { schwab: "SCHWAB", fidelity: "FIDELITY" };

function accessOf(account: ConnectionAccount): ConnectionAccess {
  if (account.access) return account.access;
  if (account.environment === "paper") return "paper";
  return account.provider_route === "fixture" ? "sample" : "read_only";
}

function lastSync(account: ConnectionAccount): string {
  if (!account.last_synced_at) return "Not synced yet";
  return `Last synced ${new Date(account.last_synced_at).toLocaleString()}`;
}

export function ConnectionsSection() {
  const client = useQueryClient();
  const connections = useQuery({ queryKey: ["connections"], queryFn: getConnections });
  const [portal, setPortal] = useState<{ option: string; url: string } | null>(null);
  const [disconnecting, setDisconnecting] = useState<string | null>(null);
  const [relinking, setRelinking] = useState<string | null>(null);
  const [linkForm, setLinkForm] = useState(0);
  const accounts = connections.data?.accounts ?? [];
  const refresh = async () => { await client.invalidateQueries(); };
  const connect = useMutation({
    mutationFn: async (provider: string) => {
      await connectProvider(provider);
      await refreshPortfolio().catch(() => undefined);
    },
    onSuccess: refresh,
  });
  const sync = useMutation({ mutationFn: refreshPortfolio, onSuccess: refresh, onError: refresh });
  const reactivate = useMutation({ mutationFn: reactivateConnection, onSuccess: refresh, onError: refresh });
  const disconnect = useMutation({
    mutationFn: disconnectProvider,
    onSuccess: async (_result, connectionId) => {
      const gone = new Set(accounts.filter((account) => account.connection_id === connectionId).map((account) => account.account_id));
      client.setQueryData<{ accounts: Account[] }>(["accounts"], (saved) => saved && { ...saved, accounts: saved.accounts.filter((account) => !gone.has(account.id)) });
      client.removeQueries({ predicate: ({ queryKey }) => ["account", "broker-orders", "cancellations"].includes(String(queryKey[0])) && gone.has(String(queryKey[1])) });
      setDisconnecting(null);
      await refresh();
    },
  });
  const update = useMutation({ mutationFn: ({ account, change }: { account: ConnectionAccount; change: { included: boolean } | { trade_enabled: boolean } | { nickname: string } }) => updateAccountConnection(account, change), onSuccess: refresh, onError: refresh });
  const portalRequest = useMutation({
    mutationFn: async ({ option, ...target }: { option: string; reconnect?: string; broker?: "SCHWAB" | "FIDELITY" }) => ({ option, url: (await getSnapTradePortal(target)).url }),
    onSuccess: setPortal,
  });
  const linked = async () => {
    setRelinking(null);
    setLinkForm((n) => n + 1);
    await refreshPortfolio().catch(() => undefined);
    await refresh();
  };
  const options = connections.data?.options ?? [];
  const busy = update.isPending || disconnect.isPending;
  const optionAction = (option: ConnectionOption) => {
    if (!option.available) return null;
    if (option.id === "alpaca_paper") return <>
      {!accounts.some((account) => account.provider_route === "alpaca") && <p>No Alpaca paper account linked yet. Paste the API key ID and secret from your Alpaca paper dashboard.</p>}
      <p>Linking another key pair adds a separate paper account. Linking the keys of a disconnected account restores it with its history.</p>
      <AlpacaPaperForm key={`link:${linkForm}`} target={null} onDone={linked} />
    </>;
    if (option.id in BROKERS) return <>
      <p>What is shared: account names, balances, positions and activity. Nothing here can place, change or cancel an order.</p>
      <ol>
        <li><button type="button" disabled={portalRequest.isPending} onClick={() => portalRequest.mutate({ option: option.id, broker: BROKERS[option.id] })}>Authorize {option.name}</button>
          {portal?.option === option.id && <> <a href={portal.url} target="_blank" rel="noreferrer">Continue to SnapTrade</a></>}</li>
        <li><button type="button" disabled={connect.isPending} onClick={() => connect.mutate("snaptrade")}>Find connected accounts</button> Accounts are added as read-only, with trading off.</li>
      </ol>
    </>;
    if (option.id === "fixture") return <button type="button" disabled={connect.isPending} onClick={() => connect.mutate("fixture")}>Connect fixture accounts</button>;
    return null;
  };
  const accountCard = (account: ConnectionAccount) => {
    const access = accessOf(account);
    const reconnectId = `reconnect:${account.connection_id}`;
    return <article key={account.account_id} className="connection-account">
      <h4>{account.label} <span className="badge">{access === "paper" ? "Paper" : ACCESS[access]}</span></h4>
      <p className="muted">{[account.brokerage, account.nickname && `Broker name: ${account.broker_label}`, account.account_number_masked ?? "Account number not provided by the broker", lastSync(account)].filter(Boolean).join(" · ")}</p>
      {account.is_stale && <p role="status">Last sync failed. Showing the last known balance from the time above, not zero.</p>}
      {account.relink_required && <p role="status">Relink required. Enter this account's paper keys again; trading stays off until you re-enable it.</p>}
      <p>{account.active ? "Connected" : "Disconnected"} · {!account.active ? "Not in totals" : account.included ? "Included" : "Hidden"} · {access === "read_only" ? "Read-only: trading is not available for this account" : account.trade_enabled ? "Account trading permission enabled" : "Account trading permission disabled"}</p>
      {account.active && <>
        <form className="rename" onSubmit={(event) => { event.preventDefault(); update.mutate({ account, change: { nickname: String(new FormData(event.currentTarget).get("nickname") ?? "") } }); }}>
          <label>Nickname <input key={account.version} name="nickname" maxLength={60} defaultValue={account.nickname ?? ""} placeholder={account.broker_label} /></label>
          <button type="submit" disabled={busy}>Save nickname</button>
        </form>
        {account.included && <button type="button" disabled={sync.isPending} onClick={() => sync.mutate()}>Refresh</button>}
        <button type="button" disabled={busy} onClick={() => update.mutate({ account, change: { included: !account.included } })}>{account.included ? "Hide account" : "Include account"}</button>
        {access !== "read_only" && <button type="button" disabled={busy} onClick={() => update.mutate({ account, change: { trade_enabled: !account.trade_enabled } })}>{account.trade_enabled ? "Disable trading" : "Enable trading"}</button>}
        {account.provider_route === "alpaca" && <button type="button" disabled={busy} onClick={() => setRelinking(account.connection_id)}>Replace keys</button>}
        <button type="button" disabled={busy} onClick={() => setDisconnecting(account.connection_id)}>Disconnect provider</button>
      </>}
      {!account.active && account.provider_route === "snaptrade" && <>
        <p>This brokerage login expired or was disconnected. Reconnecting restores this account and its history; trading stays unavailable.</p>
        <button type="button" disabled={portalRequest.isPending} onClick={() => portalRequest.mutate({ option: reconnectId, reconnect: account.connection_id.replace(/^snaptrade:/, "") })}>Reconnect in SnapTrade</button>
        {portal?.option === reconnectId && <> <a href={portal.url} target="_blank" rel="noreferrer">Continue to SnapTrade</a> </>}
        <button type="button" disabled={reactivate.isPending} onClick={() => reactivate.mutate(account.connection_id)}>Verify and restore connection</button>
      </>}
      {!account.active && account.provider_route === "alpaca" && account.credential_version !== undefined && <button type="button" onClick={() => setRelinking(account.connection_id)}>Relink paper account</button>}
      {!account.active && account.provider_route === "fixture" && <button type="button" onClick={() => connect.mutate(account.provider_route)}>Reconnect</button>}
      {relinking === account.connection_id && account.credential_version !== undefined && <AlpacaPaperForm key={`${account.connection_id}:${account.credential_version}`} target={{ connectionId: account.connection_id, version: account.credential_version }} onDone={linked} onCancel={() => setRelinking(null)} />}
    </article>;
  };
  return <section id="connections" aria-labelledby="connections-heading">
    <p className="kicker">Your accounts</p><h2 id="connections-heading">Connections</h2>
    <p>Every connection type is listed here, including the ones that are not set up yet. Real accounts are read-only; only paper accounts can trade (sample accounts use a built-in fake broker). Keys are stored encrypted on this server and never shown again.</p>
    {connections.isError && <p role="alert">Connections are unavailable.</p>}
    <h3>Add a connection</h3>
    <div className="connection-options">
      {options.map((option) => <article key={option.id} className="connection-option" aria-label={option.name}>
        <h4>{option.name}</h4>
        <p><span className="badge">Access: {ACCESS[option.access]}</span> <span className={`badge ${option.available ? "state-accepted" : ""}`}>Setup: {SETUP[option.setup_status]}</span></p>
        <p>{option.summary}</p>
        {option.reason && <p><strong>Unavailable:</strong> {option.reason}</p>}
        {option.next_steps.length > 0 && <><p>Next step:</p><ol>{option.next_steps.map((step) => <li key={step}>{step}</li>)}</ol></>}
        {optionAction(option)}
      </article>)}
    </div>
    {connections.data?.snaptrade_setup?.can_edit && <SnapTradeSetupForm saved={connections.data.snaptrade_setup.saved} onDone={refresh} />}
    {(connect.isError || sync.isError || reactivate.isError || disconnect.isError || update.isError || portalRequest.isError) && <p role="alert">Connection action failed. Check your configuration and try again.</p>}
    <h3>Your connections</h3>
    {connections.isSuccess && accounts.length === 0 && <p>No accounts connected yet.</p>}
    {GROUPS.map((group) => {
      const members = accounts.filter((account) => accessOf(account) === group.access);
      if (members.length === 0) return null;
      return <div key={group.access} role="group" aria-label={group.title}>
        <h3>{group.title}</h3><p className="muted">{group.note}</p>
        {members.map(accountCard)}
      </div>;
    })}
    {disconnecting && <div role="group" aria-label="Confirm disconnect">
      <p>Disconnect this connection? These accounts will be hidden and their trading permissions disabled:</p>
      <ul>{accounts.filter((account) => account.connection_id === disconnecting).map((account) => <li key={account.account_id}>{account.label}</li>)}</ul>
      <p>Local access stops and stored keys are deleted. Saved history is kept, and other connections keep syncing. This does not revoke provider access or cancel outstanding orders; review open orders at the provider.</p>
      <button type="button" disabled={disconnect.isPending} onClick={() => disconnect.mutate(disconnecting)}>Confirm disconnect</button>
      <button type="button" disabled={disconnect.isPending} onClick={() => setDisconnecting(null)}>Cancel</button>
    </div>}
    <p>Disconnecting disables local access; it does not revoke access at the provider or cancel orders.</p>
  </section>;
}
