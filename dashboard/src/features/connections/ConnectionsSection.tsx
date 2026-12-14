import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { connectProvider, disconnectProvider, getConnections, getSnapTradePortal, reactivateConnection, refreshPortfolio, updateAccountConnection, type ConnectionAccount } from "../../api/client";
import { AlpacaPaperForm } from "./AlpacaPaperForm";

export function ConnectionsSection() {
  const client = useQueryClient();
  const connections = useQuery({ queryKey: ["connections"], queryFn: getConnections });
  const [portal, setPortal] = useState<string | null>(null);
  const [disconnecting, setDisconnecting] = useState<string | null>(null);
  const [relinking, setRelinking] = useState<string | null>(null);
  const [linkForm, setLinkForm] = useState(0);
  const refresh = async () => { await client.invalidateQueries(); };
  const connect = useMutation({
    mutationFn: async (provider: string) => {
      await connectProvider(provider);
      await refreshPortfolio().catch(() => undefined);
    },
    onSuccess: refresh,
  });
  const reactivate = useMutation({ mutationFn: reactivateConnection, onSuccess: refresh, onError: refresh });
  const disconnect = useMutation({ mutationFn: disconnectProvider, onSuccess: async () => { setDisconnecting(null); await refresh(); } });
  const update = useMutation({ mutationFn: ({ account, change }: { account: ConnectionAccount; change: { included: boolean } | { trade_enabled: boolean } }) => updateAccountConnection(account, change), onSuccess: refresh, onError: refresh });
  const portalRequest = useMutation({ mutationFn: getSnapTradePortal, onSuccess: (result) => setPortal(result.url) });
  const configured = connections.data?.configured;
  const linked = async () => {
    setRelinking(null);
    setLinkForm((n) => n + 1);
    await refreshPortfolio().catch(() => undefined);
    await refresh();
  };
  const alpacaAccounts = connections.data?.accounts.filter((account) => account.provider_route === "alpaca") ?? [];
  return <section id="connections" aria-labelledby="connections-heading">
    <p className="kicker">Your accounts</p><h2 id="connections-heading">Connections</h2>
    <p>Link your own accounts. Paper keys are stored encrypted on this server and never shown again.</p>
    {connections.isError && <p role="alert">Connections are unavailable.</p>}
    <div>
      <h3>Alpaca paper trading</h3>
      {connections.isSuccess && configured?.alpaca_paper !== false && alpacaAccounts.length === 0 && <p>No Alpaca paper account linked yet. Paste the API key ID and secret from your Alpaca paper dashboard.</p>}
      {connections.isSuccess && configured?.alpaca_paper === false && <p>Account linking is not configured on this server.</p>}
      {connections.isSuccess && configured?.alpaca_paper !== false && <AlpacaPaperForm key={`link:${linkForm}`} target={null} onDone={linked} />}
      {configured?.snaptrade && <>
        <h3>Schwab and Fidelity</h3><p>SnapTrade configured</p>
        <button type="button" disabled={portalRequest.isPending} onClick={() => portalRequest.mutate(undefined)}>Open connection portal</button>
        {portal && <p><a href={portal} target="_blank" rel="noreferrer">Continue to SnapTrade</a></p>}
        <button type="button" disabled={connect.isPending} onClick={() => connect.mutate("snaptrade")}>Find connected accounts</button>
      </>}
      {configured?.fixture && <button type="button" disabled={connect.isPending} onClick={() => connect.mutate("fixture")}>Connect fixture accounts</button>}
    </div>
    {(connect.isError || reactivate.isError || disconnect.isError || update.isError || portalRequest.isError) && <p role="alert">Connection action failed. Check your configuration and try again.</p>}
    {connections.data?.accounts.map((account) => <article key={account.account_id}>
      <h3>{account.label} {account.environment === "paper" && <span className="badge">Paper</span>}</h3>
      {account.relink_required && <p role="status">Relink required. Enter this account's paper keys again; trading stays off until you re-enable it.</p>}
      <p>{account.active ? "Connected" : "Disconnected"} · {account.included ? "Included" : "Hidden"} · {account.trade_enabled ? "Account trading permission enabled" : "Account trading permission disabled"}</p>
      {account.active && <>
        <button type="button" disabled={update.isPending || disconnect.isPending} onClick={() => update.mutate({ account, change: { included: !account.included } })}>{account.included ? "Hide account" : "Include account"}</button>
        <button type="button" disabled={update.isPending || disconnect.isPending} onClick={() => update.mutate({ account, change: { trade_enabled: !account.trade_enabled } })}>{account.trade_enabled ? "Disable trading" : "Enable trading"}</button>
        {account.provider_route === "alpaca" && <button type="button" disabled={update.isPending || disconnect.isPending} onClick={() => setRelinking(account.connection_id)}>Replace keys</button>}
        <button type="button" disabled={update.isPending || disconnect.isPending} onClick={() => setDisconnecting(account.connection_id)}>Disconnect provider</button>
      </>}
      {!account.active && account.provider_route === "snaptrade" && <><button type="button" onClick={() => portalRequest.mutate(account.connection_id.replace(/^snaptrade:/, ""))}>Reconnect in SnapTrade</button><button type="button" disabled={reactivate.isPending} onClick={() => reactivate.mutate(account.connection_id)}>Verify and restore connection</button></>}
      {!account.active && account.provider_route === "alpaca" && account.credential_version !== undefined && <button type="button" onClick={() => setRelinking(account.connection_id)}>Relink paper account</button>}
      {!account.active && account.provider_route === "fixture" && <button type="button" onClick={() => connect.mutate(account.provider_route)}>Reconnect</button>}
      {relinking === account.connection_id && account.credential_version !== undefined && <AlpacaPaperForm key={`${account.connection_id}:${account.credential_version}`} target={{ connectionId: account.connection_id, version: account.credential_version }} onDone={linked} onCancel={() => setRelinking(null)} />}
    </article>)}
    {disconnecting && <div role="group" aria-label="Confirm disconnect">
      <p>Disconnect this connection? These accounts will be hidden and their trading permissions disabled:</p>
      <ul>{connections.data?.accounts.filter((account) => account.connection_id === disconnecting).map((account) => <li key={account.account_id}>{account.label}</li>)}</ul>
      <p>Local access stops and stored keys are deleted. This does not revoke provider access or cancel outstanding orders; review open orders at the provider.</p>
      <button type="button" disabled={disconnect.isPending} onClick={() => disconnect.mutate(disconnecting)}>Confirm disconnect</button>
      <button type="button" disabled={disconnect.isPending} onClick={() => setDisconnecting(null)}>Cancel</button>
    </div>}
    <p>Disconnecting disables local access; it does not revoke access at the provider or cancel orders.</p>
  </section>;
}
