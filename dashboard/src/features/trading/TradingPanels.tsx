import { useEffect, useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import {
  ApiError,
  confirmOrderDraft,
  createOrderDraft,
  deleteSchwabMapping,
  getSchwabMapping,
  getSchwabMappingCandidates,
  getSchwabReadiness,
  getTradingSettings,
  getTradingStatus,
  getUnresolvedOrders,
  reconcileOrder,
  saveSchwabMapping,
  searchInstruments,
  updateTradingSettings,
  type Account,
  type Order,
  type OrderDraft,
  type TradingSettings,
} from "../../api/client";
import { OwnerReview } from "../../components/OwnerReview";
import { capabilityLabel } from "../../lib/capabilityLabel";
import { quoteSourceLabel } from "../../lib/portfolioDisplay";
import { readErrorMessage, retryProviderRead } from "../../lib/providerErrors";

export function ExecutionStatus({
  status,
  loading,
  unavailable,
}: {
  status: Awaited<ReturnType<typeof getTradingStatus>> | undefined;
  loading: boolean;
  unavailable: boolean;
}) {
  return (
    <section className="content-section" id="settings" aria-labelledby="settings-heading">
      <div className="section-heading">
        <div><h2 id="settings-heading">Execution status</h2></div>
        <span className="muted">Saved capability observations</span>
      </div>
      {loading && !status && <p className="state">Loading execution status…</p>}
      {unavailable && !status && <p className="state state-error">Execution status is unavailable. Refresh to check provider status.</p>}
      {status?.accounts.length === 0 && <p className="state state-empty">No saved capability observations yet. Refresh your portfolio first.</p>}
      {status?.providers.map((provider) => (
        <div className="stale-note" key={provider.provider}>
          <p>
            <strong>{provider.provider}</strong> · Connection state: {provider.state}
          </p>
          <p>
            Last successful observation: {provider.last_success_at ? new Date(provider.last_success_at).toLocaleString() : "never"}
          </p>
          {provider.blocks.map((block) => (
            <p className="inline-alert" key={block.code} role="alert">
              {block.message}{block.recovery_action ? ` ${block.recovery_action}` : ""}
            </p>
          ))}
        </div>
      ))}
      {status?.accounts.map((capability) => (
        <article className="account-record" key={capability.account_id}>
          <div className="account-body">
            <h3>{capability.provider}</h3>
            <p>Public account ID: {capability.account_id}</p>
            <p><strong>{capabilityLabel(capability)}</strong> · Observed {capability.observed_at ? new Date(capability.observed_at).toLocaleString() : "never"}</p>
            <p>Supports: {capability.asset_classes.join(", ") || "no execution actions"} · {capability.order_types.join(", ") || "no order types"}</p>
            <p>Sides: {capability.supported_sides.join(", ") || "unavailable"} · Time in force: {capability.time_in_force.join(", ") || "unavailable"} · Sizing: {capability.sizing_modes.join(", ") || "unavailable"}</p>
            <p>Preview: {capability.preview_supported ? "available" : "unavailable"} · Cancellation: {capability.cancellation_supported ? "available" : "unavailable"}</p>
            {capability.blocks.map((block) => <p className="inline-alert" key={block.code} role="alert">{block.message}{block.recovery_action ? ` ${block.recovery_action}` : ""}</p>)}
            {Boolean(capability.schwab_mapping_eligible) && (
              <SchwabAccountMappingItem accountId={capability.account_id} />
            )}
          </div>
        </article>
      ))}
    </section>
  );
}

export function SchwabAccountMappingItem({ accountId }: { accountId: string }) {
  const queryClient = useQueryClient();
  const [showMappingFlow, setShowMappingFlow] = useState(false);
  const [selectedCandidateId, setSelectedCandidateId] = useState<string>("");
  const [confirmedCandidateId, setConfirmedCandidateId] = useState<string>("");
  const confirmed = selectedCandidateId !== "" && confirmedCandidateId === selectedCandidateId;
  const [actionError, setActionError] = useState<string | null>(null);

  const mappingQuery = useQuery({
    queryKey: ["schwab", "mapping", accountId],
    queryFn: async () => {
      try {
        const res = await getSchwabMapping(accountId);
        return res.mapping;
      } catch (error) {
        if (error instanceof ApiError && error.status === 404) return null;
        throw error;
      }
    },
  });

  const readinessQuery = useQuery({
    queryKey: ["schwab", "readiness", accountId],
    queryFn: async () => {
      const res = await getSchwabReadiness(accountId);
      return res.readiness;
    },
  });

  const candidatesQuery = useQuery({
    queryKey: ["schwab", "candidates", accountId],
    queryFn: async () => {
      const res = await getSchwabMappingCandidates(accountId);
      return res.candidates;
    },
    enabled: showMappingFlow,
  });

  const saveMutation = useMutation({
    mutationFn: async () => {
      if (!selectedCandidateId || !confirmed) {
        throw new Error("Candidate selection and confirmation are required");
      }
      return await saveSchwabMapping(accountId, {
        candidate_id: selectedCandidateId,
        confirmed: true,
      });
    },
    onSuccess: async () => {
      setShowMappingFlow(false);
      setConfirmedCandidateId("");
      setSelectedCandidateId("");
      setActionError(null);
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["schwab", "mapping", accountId] }),
        queryClient.invalidateQueries({ queryKey: ["schwab", "readiness", accountId] }),
        queryClient.invalidateQueries({ queryKey: ["schwab", "candidates", accountId] }),
        queryClient.invalidateQueries({ queryKey: ["trading", "status"] }),
      ]);
    },
    onError: (err: unknown) => {
      setActionError(err instanceof Error ? err.message : "Failed to save mapping");
    },
  });

  const deleteMutation = useMutation({
    mutationFn: async () => {
      return await deleteSchwabMapping(accountId);
    },
    onSuccess: async () => {
      setShowMappingFlow(false);
      setActionError(null);
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["schwab", "mapping", accountId] }),
        queryClient.invalidateQueries({ queryKey: ["schwab", "readiness", accountId] }),
        queryClient.invalidateQueries({ queryKey: ["schwab", "candidates", accountId] }),
        queryClient.invalidateQueries({ queryKey: ["trading", "status"] }),
      ]);
    },
    onError: (err: unknown) => {
      setActionError(err instanceof Error ? err.message : "Failed to revoke mapping");
    },
  });

  const mapping = mappingQuery.data;
  const readiness = readinessQuery.data;

  return (
    <div className="schwab-mapping-container" style={{ marginTop: "1rem", paddingTop: "0.75rem", borderTop: "1px solid var(--border-subtle, #e2e8f0)" }}>
      <h4>Schwab Execution Readiness & Mapping</h4>
      {readinessQuery.isError && <p className="inline-alert" role="alert">{readinessQuery.error.message}</p>}
      {readiness && !readinessQuery.isError && (
        <p>
          Status: <strong>{readiness.state.replace("_", " ").toUpperCase()}</strong> · {readiness.message}
        </p>
      )}
      {mappingQuery.isLoading ? (
        <p className="state">Loading Schwab account mapping…</p>
      ) : mappingQuery.isError ? (
        <p className="inline-alert" role="alert">{mappingQuery.error.message}</p>
      ) : mapping ? (
        <div className="mapped-details">
          <p>
            Mapped to Schwab account: <strong>{mapping.masked_account_number}</strong>
          </p>
          <button
            type="button"
            className="button button-danger"
            disabled={deleteMutation.isPending}
            onClick={() => deleteMutation.mutate()}
          >
            {deleteMutation.isPending ? "Revoking…" : "Revoke Schwab mapping"}
          </button>
        </div>
      ) : (
        <div className="unmapped-details">
          {!showMappingFlow ? (
            <button
              type="button"
              className="button button-secondary"
              onClick={() => setShowMappingFlow(true)}
            >
              Map to Schwab account
            </button>
          ) : (
            <div className="mapping-selection-form" style={{ marginTop: "0.5rem" }}>
              <h5>Select Schwab Candidate Account</h5>
              {candidatesQuery.isLoading && <p className="state">Loading Schwab candidate accounts…</p>}
              {candidatesQuery.isError && (
                <p className="inline-alert" role="alert">
                  {candidatesQuery.error.message || "Failed to load candidate accounts"}
                </p>
              )}
              {candidatesQuery.data && candidatesQuery.data.length === 0 && (
                <p className="state state-empty">No Schwab accounts found via API.</p>
              )}
              {candidatesQuery.data?.map((cand) => (
                <div key={cand.candidate_id} style={{ marginBottom: "0.5rem" }}>
                  <label style={{ display: "flex", alignItems: "center", gap: "0.5rem" }}>
                    <input
                      type="radio"
                      name={`schwab-cand-${accountId}`}
                      value={cand.candidate_id}
                      checked={selectedCandidateId === cand.candidate_id}
                      disabled={cand.is_mapped && cand.mapped_to_account_id !== accountId}
                      onChange={() => {
                        setSelectedCandidateId(cand.candidate_id);
                      }}
                    />
                    <span>
                      {cand.masked_account_number}
                      {cand.suggested && <strong style={{ marginLeft: "0.5rem", color: "#16a34a" }}>[Suggested match]</strong>}
                      {cand.is_mapped && cand.mapped_to_account_id !== accountId && (
                        <span style={{ marginLeft: "0.5rem", color: "#dc2626" }}>(Already mapped)</span>
                      )}
                    </span>
                  </label>
                </div>
              ))}
              <div style={{ marginTop: "0.75rem" }}>
                <label style={{ display: "flex", alignItems: "center", gap: "0.5rem" }}>
                  <input
                    type="checkbox"
                    checked={confirmed}
                    onChange={(e) => setConfirmedCandidateId(e.target.checked ? selectedCandidateId : "")}
                  />
                  <span>I confirm this is the correct Schwab trading account</span>
                </label>
              </div>
              {actionError && <p className="inline-alert" role="alert">{actionError}</p>}
              <div style={{ display: "flex", gap: "0.5rem", marginTop: "0.75rem" }}>
                <button
                  type="button"
                  className="button button-primary"
                  disabled={!selectedCandidateId || !confirmed || saveMutation.isPending}
                  onClick={() => saveMutation.mutate()}
                >
                  {saveMutation.isPending ? "Saving…" : "Confirm and save mapping"}
                </button>
                <button
                  type="button"
                  className="button button-secondary"
                  onClick={() => {
                    setShowMappingFlow(false);
                    setSelectedCandidateId("");
                    setConfirmedCandidateId("");
                    setActionError(null);
                  }}
                >
                  Cancel
                </button>
              </div>
            </div>
          )}
        </div>
      )}
      {actionError && !showMappingFlow && <p className="inline-alert" role="alert">{actionError}</p>}
    </div>
  );
}

export function TradingSettingsPanel() {
  const settingsQuery = useQuery({
    queryKey: ["trading", "settings"],
    queryFn: getTradingSettings,
  });
  const settings = settingsQuery.data?.settings;
  const queryClient = useQueryClient();
  const [form, setForm] = useState<TradingSettings | null>(null);
  const [confirmed, setConfirmed] = useState(false);
  useEffect(() => {
    if (settings) setForm(settings);
  }, [settings]);
  const update = useMutation({
    mutationFn: updateTradingSettings,
    onSuccess: async () => {
      setConfirmed(false);
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["trading", "settings"] }),
        queryClient.invalidateQueries({ queryKey: ["trading", "status"] }),
      ]);
    },
  });
  if (!form && settingsQuery.isError) {
    return <p className="state state-error" role="alert">Trading safeguards are unavailable. Reload to try again.</p>;
  }
  if (!form) return <p className="state">Loading trading safeguards…</p>;
  const submittedForm = form;
  const requiresConfirmation =
    (!settings?.live_trading_enabled && form.live_trading_enabled) ||
    (settings?.kill_switch_active && !form.kill_switch_active) ||
    (settings?.pilot_only && !form.pilot_only);
  const ordersLabel = settings?.orders_environment === "live" ? "Enable live trading" : "Enable paper orders";
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (requiresConfirmation && !confirmed) return;
    update.mutate({
      live_trading_enabled: submittedForm.live_trading_enabled,
      kill_switch_active: submittedForm.kill_switch_active,
      pilot_only: submittedForm.pilot_only,
      max_order_shares: submittedForm.max_order_shares || null,
      max_order_notional_usd: submittedForm.max_order_notional_usd || null,
      version: submittedForm.version,
    });
  }
  return (
    <section className="content-section" aria-labelledby="safeguards-heading">
      <div className="section-heading">
        <div><h2 id="safeguards-heading">Trading safeguards</h2></div>
        <span className="muted">Your account's controls</span>
      </div>
      <p role="status"><strong>{settings?.effective_state}</strong></p>
      {settings?.block_reasons.length ? (
        <ul aria-label="Why orders are blocked">
          {settings.block_reasons.map((reason) => <li key={reason.code}>{reason.message}</li>)}
        </ul>
      ) : null}
      <form className="filter-bar" onSubmit={submit}>
        <label>
          Maximum shares per order
          <input aria-label="Maximum shares per order" inputMode="decimal" value={form.max_order_shares ?? ""} onChange={(event) => setForm({ ...form, max_order_shares: event.target.value || null })} />
        </label>
        <label>
          Maximum USD notional per order
          <input aria-label="Maximum USD notional per order" inputMode="decimal" value={form.max_order_notional_usd ?? ""} onChange={(event) => setForm({ ...form, max_order_notional_usd: event.target.value || null })} />
        </label>
        <label>
          <input checked={form.live_trading_enabled} onChange={(event) => setForm({ ...form, live_trading_enabled: event.target.checked })} type="checkbox" />
          {ordersLabel}
        </label>
        <label>
          <input checked={form.kill_switch_active} onChange={(event) => setForm({ ...form, kill_switch_active: event.target.checked })} type="checkbox" />
          Kill switch active
        </label>
        <label>
          <input checked={form.pilot_only} onChange={(event) => setForm({ ...form, pilot_only: event.target.checked })} type="checkbox" />
          Pilot order only
        </label>
        {requiresConfirmation && (
          <label>
            <input checked={confirmed} onChange={(event) => setConfirmed(event.target.checked)} type="checkbox" />
            I confirm this increases trading authority
          </label>
        )}
        <button disabled={update.isPending || (requiresConfirmation && !confirmed)} type="submit">Save safeguards</button>
      </form>
      {update.isError && <p className="inline-alert" role="alert">Safeguards were not changed. Reload the latest settings and try again.</p>}
    </section>
  );
}
function outcomeMessage(order: Order | null, alpaca: boolean): string | null {
  if (order === null) return null;
  const provider = alpaca ? "Alpaca" : "Fake execution";
  if (order.state === "UNKNOWN") {
    return "The outcome is unknown. Reconciliation is required; do not resubmit.";
  }
  if (order.state === "REJECTED") {
    return `${provider} rejected the order. Review the result before creating a new draft.`;
  }
  if (order.state === "ACCEPTED") {
    return `${provider} accepted the order.`;
  }
  if (order.state === "PARTIALLY_FILLED") {
    return `${provider} partially filled the order. Monitor the remaining quantity.`;
  }
  if (order.state === "FILLED") {
    return `${provider} filled the order.`;
  }
  return null;
}

function UnresolvedOrders({ account }: { account: Account }) {
  const client = useQueryClient();
  const query = useQuery({ queryKey: ["unresolved-orders", account.id], queryFn: () => getUnresolvedOrders(account.id) });
  const reconcile = useMutation({ mutationFn: (id: string) => reconcileOrder(id), onSuccess: () => client.invalidateQueries({ queryKey: ["unresolved-orders", account.id] }) });
  if (query.isError) return <p role="alert">Unresolved orders are unavailable for {account.label}. Do not resubmit.</p>;
  if (!query.data?.orders.length) return null;
  return <section aria-label={`Unresolved orders for ${account.label}`}><h3>Unresolved orders for {account.label}</h3><p>Reconcile these orders before placing another order for this account.</p>{query.data.orders.map((order) => <div key={order.id}><span>{order.instrument?.symbol ?? "Order"} · {order.state} · {order.id}</span> {order.state === "UNKNOWN" && <button type="button" disabled={reconcile.isPending} onClick={() => reconcile.mutate(order.id)}>Reconcile order</button>}</div>)}{reconcile.isError && <p role="alert">Reconciliation is unavailable. Do not resubmit.</p>}</section>;
}

export function TradeSection({ accounts }: { accounts: Account[] }) {
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState<OrderDraft | null>(null);
  const [order, setOrder] = useState<Order | null>(null);
  const [mcpDraftInput, setMcpDraftInput] = useState("");
  const [activeMcpDraftId, setActiveMcpDraftId] = useState<string | null>(null);
  const [instrumentQuery, setInstrumentQuery] = useState("");
  const [submittedInstrumentQuery, setSubmittedInstrumentQuery] = useState<
    string | null
  >(null);
  const [form, setForm] = useState({
    account_id: "",
    instrument_id: "",
    side: "buy",
    order_type: "limit",
    quantity: "1",
    limit_price: "333.33",
  });
  const createDraft = useMutation({
    mutationFn: createOrderDraft,
    onSuccess: ({ draft: nextDraft }) => {
      setDraft(nextDraft);
      setOrder(null);
    },
  });
  const instruments = useQuery({
    queryKey: ["trade-instrument-search", submittedInstrumentQuery],
    queryFn: () => searchInstruments(submittedInstrumentQuery ?? ""),
    enabled: submittedInstrumentQuery !== null,
    retry: retryProviderRead,
  });
  const confirm = useMutation({
    mutationFn: () =>
      draft === null
        ? Promise.reject(new Error("No draft to confirm"))
        : confirmOrderDraft(draft.id, draft.fingerprint),
    onSuccess: async ({ order: nextOrder }) => {
      setOrder(nextOrder);
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["unresolved-orders"] }),
        queryClient.invalidateQueries({ queryKey: ["orders"] }),
        queryClient.invalidateQueries({ queryKey: ["order-audit"] }),
      ]);
    },
  });
  const reconcile = useMutation({
    mutationFn: () => order ? reconcileOrder(order.id) : Promise.reject(new Error("No order")),
    onSuccess: async ({ order: nextOrder }) => {
      setOrder(nextOrder);
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["unresolved-orders"] }),
        queryClient.invalidateQueries({ queryKey: ["orders"] }),
        queryClient.invalidateQueries({ queryKey: ["order-audit"] }),
      ]);
    },
  });
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    createDraft.mutate({
      ...form,
      limit_price: form.order_type === "limit" ? form.limit_price : null,
    });
  }
  function search() {
    if (submittedInstrumentQuery === instrumentQuery) void instruments.refetch();
    setSubmittedInstrumentQuery(instrumentQuery);
  }
  const alpaca = draft?.account.provider.toLowerCase() === "alpaca";
  const selectedAlpaca = accounts.find((account) => account.id === form.account_id)?.provider.toLowerCase() === "alpaca";
  const executionLabel = draft?.execution_environment === "paper" ? "PAPER" : "LIVE";
  const outcome = outcomeMessage(order, alpaca);
  return (
    <section className="content-section" id="trade" aria-labelledby="trade-heading">
      <div className="section-heading">
        <div>
          <h2 id="trade-heading">Trade review</h2>
          <p className="muted">Review the account and order details before confirming.</p>
        </div>
      </div>
      {accounts.map((account) => <UnresolvedOrders key={account.id} account={account} />)}

      <form
        className="filter-bar"
        onSubmit={(event) => {
          event.preventDefault();
          if (mcpDraftInput.trim()) {
            setActiveMcpDraftId(mcpDraftInput.trim());
          }
        }}
      >
        <label>
          MCP Draft ID
          <input
            aria-label="MCP Draft ID"
            placeholder="e.g. draft-123"
            value={mcpDraftInput}
            onChange={(event) => setMcpDraftInput(event.target.value)}
          />
        </label>
        <button
          type="submit"
          disabled={!mcpDraftInput.trim()}
        >
          Review MCP draft
        </button>
      </form>

      {activeMcpDraftId && (
        <OwnerReview
          action="submit"
          draftId={activeMcpDraftId}
          onClose={() => setActiveMcpDraftId(null)}
        />
      )}

      <form className="filter-bar" onSubmit={submit}>
        <label>
          Account
          <select
            aria-label="Trade account"
            required
            value={form.account_id}
            onChange={(event) => setForm({ ...form, account_id: event.target.value })}
          >
            <option value="">Select an account</option>
            {accounts.map((account) => (
              <option key={account.id} value={account.id}>{account.label}</option>
            ))}
          </select>
        </label>
        <fieldset>
          <legend>Instrument</legend>
          <div className="search-bar">
            <label>
              Search trade instruments
              <input
                aria-label="Trade instrument search"
                onChange={(event) => setInstrumentQuery(event.target.value)}
                placeholder="e.g. VTI"
                value={instrumentQuery}
              />
            </label>
            <button onClick={search} type="button">Search trade instruments</button>
          </div>
          {instruments.isError && (
            <p className="inline-alert" role="alert">
              {readErrorMessage(instruments.error, "Instrument search is unavailable. Try the search again.")}
            </p>
          )}
          {instruments.data?.instruments.map((instrument) => (
            <button
              key={instrument.id}
              onClick={() => setForm({ ...form, instrument_id: instrument.id })}
              type="button"
            >
              Select {instrument.symbol} — {instrument.name}
            </button>
          ))}
          {form.instrument_id && <p>Selected canonical instrument: {form.instrument_id}</p>}
        </fieldset>
        <label>
          Side
          <select aria-label="Trade side" value={form.side} onChange={(event) => setForm({ ...form, side: event.target.value })}>
            <option value="buy">Buy</option>
            <option value="sell">Sell</option>
          </select>
        </label>
        <label>
          Type
          <select aria-label="Trade type" value={form.order_type} onChange={(event) => setForm({ ...form, order_type: event.target.value })}>
            <option value="limit">Limit</option>
            <option value="market">Market</option>
          </select>
        </label>
        <label>
          Whole shares
          <input aria-label="Trade quantity" inputMode="decimal" value={form.quantity} onChange={(event) => setForm({ ...form, quantity: event.target.value })} required />
        </label>
        {form.order_type === "limit" && (
          <label>
            Limit price
            <input aria-label="Limit price" inputMode="decimal" value={form.limit_price} onChange={(event) => setForm({ ...form, limit_price: event.target.value })} required />
          </label>
        )}
        <button type="submit" disabled={createDraft.isPending || accounts.length === 0 || !form.instrument_id}>
          {createDraft.isPending ? "Creating draft…" : selectedAlpaca ? "Review Alpaca order" : "Review fake order"}
        </button>
      </form>
      {createDraft.isError && <p className="inline-alert" role="alert">{createDraft.error.message}</p>}
      {draft !== null && (
        <article className="quote-card" aria-label="Order review">
          <div>
            <h3>{alpaca ? `Confirm ${executionLabel} Alpaca order` : "Confirm fake order"}</h3>
            <p>
              {alpaca ? `${executionLabel} Alpaca · ${draft.account.label} · account ••••${draft.account.id.slice(-4)}` : `Fake execution provider · ${draft.account.label}`} · {draft.instruction.side.toUpperCase()} {draft.instruction.quantity} {draft.instruction.type.toUpperCase()} · {draft.instruction.limit_price ?? "market price"}
            </p>
            <dl>
              <div><dt>Instrument</dt><dd>{draft.instrument.name} ({draft.instrument.symbol})</dd></div>
              <div><dt>Canonical instrument ID</dt><dd>{draft.instrument.id}</dd></div>
              <div><dt>Time in force</dt><dd>{draft.instruction.time_in_force.toUpperCase()}</dd></div>
              <div><dt>Quote</dt><dd>Last {draft.quote.last_price ?? "unavailable"} · Bid {draft.quote.bid_price ?? "unavailable"} · Ask {draft.quote.ask_price ?? "unavailable"}</dd></div>
              <div><dt>Quote source</dt><dd>{draft.quote.source === "alpaca_iex_single_exchange" ? "Alpaca IEX, live quote from one exchange (limited coverage)" : quoteSourceLabel(draft.quote.source)}</dd></div>
              <div><dt>Quote observed</dt><dd>{draft.quote.observed_at === null ? "unavailable" : new Date(draft.quote.observed_at).toLocaleString()}</dd></div>
              <div><dt>Estimated notional</dt><dd>{draft.safety.estimated_notional ?? "unavailable"}</dd></div>
              <div><dt>Account refreshed</dt><dd>{draft.safety.account_refreshed_at === null ? "unavailable" : new Date(draft.safety.account_refreshed_at).toLocaleString()}</dd></div>
              <div><dt>Capability observed</dt><dd>{draft.safety.capability_observed_at === null ? "unavailable" : new Date(draft.safety.capability_observed_at).toLocaleString()}</dd></div>
              <div><dt>Capability last confirmed</dt><dd>{draft.safety.capability_last_success_at === null ? "unavailable" : new Date(draft.safety.capability_last_success_at).toLocaleString()}</dd></div>
              <div><dt>Safeguard review</dt><dd>Permitted at draft creation; checked again before submission.</dd></div>
              <div><dt>Expires</dt><dd>{new Date(draft.expires_at).toLocaleString()}</dd></div>
              <div><dt>Fingerprint</dt><dd>{draft.fingerprint}</dd></div>
            </dl>
            {draft.warnings.length > 0 && <p>Warnings: {draft.warnings.join(", ")}</p>}
          </div>
          <button type="button" disabled={confirm.isPending || order !== null} onClick={() => confirm.mutate()}>
            {confirm.isPending ? "Confirming…" : alpaca ? `Confirm ${executionLabel} order` : "Confirm fake order"}
          </button>
        </article>
      )}
      {confirm.isError && <p className="inline-alert" role="alert">Confirmation was not accepted. Create a new draft if it expired or changed.</p>}
      {outcome !== null && <p className={order?.state === "UNKNOWN" ? "inline-alert" : "state"} role="status">{outcome}</p>}
      {order?.state === "UNKNOWN" && <button type="button" disabled={reconcile.isPending} onClick={() => reconcile.mutate()}>Reconcile order</button>}
      {reconcile.isError && <p className="inline-alert" role="alert">Reconciliation is unavailable. Do not resubmit.</p>}
      {order?.state === "REJECTED" && order.result.message !== null && (
        <p className="inline-alert" role="alert">{order.result.message}</p>
      )}
    </section>
  );
}
