export type Account = {
  id: string;
  provider: string;
  label: string;
  account_type: string;
  currency: string;
  is_stale: boolean;
  source_refreshed_at: string;
  scope?: PortfolioScope;
  read_only?: boolean;
};

type AccountsResponse = {
  accounts: Account[];
};

export type RefreshResult = {
  id: number;
  status: string;
  started_at: string;
  completed_at: string;
  accounts_refreshed: number;
  positions_refreshed: number;
  daily_snapshots_recorded: number;
  error_code: string | null;
  error_message: string | null;
  provider_outcomes: ProviderRefreshOutcome[];
  warnings: string[];
};

export type ProviderRefreshOutcome = {
  provider: string;
  status: string;
  accounts_refreshed: number;
  stale_accounts: number;
  excluded_accounts: number;
  warning: string | null;
};

export type Position = {
  account_id: string;
  as_of: string;
  symbol: string;
  name: string;
  asset_class: string;
  quantity: string;
  current_price: string | null;
  market_value: string | null;
  cost_basis: string | null;
  gain_loss: string | null;
  currency: string;
  is_stale: boolean;
  source_refreshed_at: string;
};

export type AccountDetail = Account & {
  refreshed_at: string;
  as_of: string | null;
  balances: {
    market_value: string | null;
    cost_basis: string | null;
    currency: string;
  };
  positions: Position[];
};

export type Activity = {
  id: number;
  account: { id: string; label: string };
  provider: string;
  occurred_on: string;
  occurred_at: string | null;
  type: string;
  symbol: string | null;
  description: string;
  quantity: string | null;
  amount: string;
  fees: string;
  currency: string;
  imported_at: string;
};

export type ActivityFilters = {
  account_id?: string;
  provider?: string;
  type?: string;
  symbol?: string;
  start_date?: string;
  end_date?: string;
  limit?: number;
  offset?: number;
};

export type Instrument = {
  id: string;
  symbol: string;
  name: string;
  asset_class: string;
  exchange: string | null;
  currency: string | null;
};

export type Quote = {
  feed?: string | null;
  delay_seconds?: number;
  trade_observed_at?: string | null;
  instrument: Instrument;
  source: string;
  observed_at: string;
  last_price: string | null;
  bid_price: string | null;
  ask_price: string | null;
  currency: string | null;
};

export type CapabilityBlock = {
  code: string;
  message: string;
  recovery_action: string | null;
};

export type ProviderHealth = {
  provider: string;
  state: string;
  observed_at: string | null;
  last_success_at: string | null;
  blocks: CapabilityBlock[];
};

export type AccountCapability = {
  account_id: string;
  provider: string;
  asset_classes: string[];
  supported_sides: string[];
  order_types: string[];
  time_in_force: string[];
  sizing_modes: string[];
  preview_supported: boolean;
  cancellation_supported: boolean;
  observed_at: string | null;
  last_success_at: string | null;
  source: string;
  blocks: CapabilityBlock[];
  is_stale: boolean;
  is_trade_capable: boolean;
  schwab_mapping_eligible?: boolean;
};

export type TradingSettings = {
  live_trading_enabled: boolean;
  kill_switch_active: boolean;
  pilot_only: boolean;
  max_order_shares: string | null;
  max_order_notional_usd: string | null;
  updated_at: string | null;
  version: number;
  effective_state: string;
  emergency_stop_active: boolean;
  block_reasons: { code: string; message: string }[];
  orders_environment: "live" | "paper";
};

export type OrderDraft = {
  id: string;
  execution_environment?: "live" | "paper";
  account: { id: string; label: string; provider: string };
  instrument: { id: string; symbol: string; name: string; asset_class: string };
  instruction: {
    side: string;
    type: string;
    quantity: string;
    limit_price: string | null;
    time_in_force: string;
  };
  quote: {
    observed_at: string | null;
    last_price: string | null;
    bid_price: string | null;
    ask_price: string | null;
    source: string | null;
  };
  safety: {
    estimated_notional: string | null;
    account_refreshed_at: string | null;
    capability_observed_at: string | null;
    capability_last_success_at: string | null;
  };
  warnings: string[];
  fingerprint: string;
  created_at: string;
  expires_at: string;
};

export type Order = {
  id: string;
  draft_id: string;
  instrument?: { symbol: string };
  fingerprint: string;
  state: "ACCEPTED" | "REJECTED" | "UNKNOWN" | string;
  result: { code: string | null; message: string | null };
};

export type OverviewAccountContribution = {
  account_id: string;
  label: string;
  provider: string;
  account_type: string;
  currency: string;
  market_value: string | null;
  is_stale: boolean;
  percentage_of_total: string | null;
  percentage_of_total_display?: string | null;
};

export type AllocationSlice = {
  key: string;
  label: string;
  amount: string;
  percentage: string;
  percentage_display?: string;
  position_count: number;
};

export type AllocationGroup = {
  group_by: string;
  denominator: string;
  slices: AllocationSlice[];
  included_count: number;
  excluded_count: number;
};

export type GainLossCoverage = {
  unrealized_gain_loss: string | null;
  cost_basis: string | null;
  market_value: string | null;
  included_count: number;
  excluded_count: number;
};

export type OverviewExclusion = {
  reason: string;
  symbol: string | null;
  account_id: string | null;
  details: string;
};

export type DailyRecordedPoint = {
  date: string;
  snapshot_date?: string;
  value: string;
  currency: string;
  accounts_count: number;
  accounts_total: number;
  is_complete: boolean;
};

export type PortfolioOverview = {
  total_known_usd_value: string | null;
  cash_usd?: string | null;
  buying_power_usd?: string | null;
  as_of: string | null;
  refreshed_at: string | null;
  status: "fresh" | "stale" | "partial" | "empty" | string;
  accounts: OverviewAccountContribution[];
  allocations: {
    account?: AllocationGroup;
    asset_class?: AllocationGroup;
    security_type?: AllocationGroup;
    [key: string]: AllocationGroup | undefined;
  };
  gain_loss: GainLossCoverage;
  exclusions: OverviewExclusion[];
  warnings: string[];
  history: DailyRecordedPoint[];
};

export type OverviewResponse = {
  overview: PortfolioOverview;
};

export type HistoryResponse = {
  history: DailyRecordedPoint[];
};
export class ApiError extends Error {
  status: number;
  code?: string;

  constructor(status: number, message: string, code?: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

export const SESSION_REJECTED_EVENT = "session-rejected";
const SESSION_PATH = "/api/auth/session";

const SESSION_ENDING_CODES = new Set([
  "sign_in_required",
  "invalid_session",
  "not_invited",
  "awaiting_access",
  "account_disabled",
  "owner_binding_missing",
]);

// True while a signed-in session is on screen; ending it discards its requests.
let sessionGuarded = false;
let sessionGeneration = 0;
let sessionAbort = new AbortController();

export function setSessionGuard(guarded: boolean) {
  if (guarded === sessionGuarded) return;
  sessionAbort.abort();
  sessionAbort = new AbortController();
  sessionGuarded = guarded;
  sessionGeneration += 1;
}

function rejectSession(code: string) {
  window.dispatchEvent(
    new CustomEvent(SESSION_REJECTED_EVENT, { detail: code }),
  );
}

function linkedSignal(session: AbortSignal, own?: AbortSignal | null) {
  if (!own) return session;
  const controller = new AbortController();
  const abort = () => controller.abort();
  if (session.aborted || own.aborted) abort();
  session.addEventListener("abort", abort, { once: true });
  own.addEventListener("abort", abort, { once: true });
  return controller.signal;
}

function staleSession(): ApiError {
  return new ApiError(
    0,
    "The session changed; request discarded",
    "stale_session",
  );
}

export async function getJson<T>(path: string, init?: RequestInit): Promise<T> {
  const generation = sessionGeneration;
  const guarded = sessionGuarded;
  const signal = linkedSignal(sessionAbort.signal, init?.signal);
  let response: Response;
  try {
    // The session is an HttpOnly cookie; it only ever goes to this origin.
    response = await fetch(path, { ...init, credentials: "same-origin", signal });
  } catch (error) {
    if (generation !== sessionGeneration) throw staleSession();
    throw error;
  }
  if (generation !== sessionGeneration) throw staleSession();
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    if (generation !== sessionGeneration) throw staleSession();
    const message =
      body?.error?.message ??
      (typeof body?.detail === "string" ? body.detail : undefined);
    const code = body?.error?.code;
    if (
      guarded &&
      path !== SESSION_PATH &&
      typeof code === "string" &&
      SESSION_ENDING_CODES.has(code)
    ) {
      rejectSession(code);
    }
    throw new ApiError(
      response.status,
      typeof message === "string"
        ? message
        : `Request failed with status ${response.status}`,
      typeof code === "string" ? code : undefined,
    );
  }

  let body: T;
  try {
    body = (await response.json()) as T;
  } catch (error) {
    if (generation !== sessionGeneration) throw staleSession();
    throw error;
  }
  if (generation !== sessionGeneration) throw staleSession();
  return body;
}

export function getHealth(): Promise<{ status: string }> {
  return getJson("/api/health");
}

export function getAccounts(): Promise<AccountsResponse> {
  return getJson("/api/accounts");
}

export function getAccount(
  accountId: string,
): Promise<{ account: AccountDetail }> {
  return getJson(`/api/accounts/${encodeURIComponent(accountId)}`);
}

export function getLatestRefresh(): Promise<{ refresh: RefreshResult | null }> {
  return getJson("/api/refreshes/latest");
}

export function getTradingStatus(): Promise<{
  providers: ProviderHealth[];
  accounts: AccountCapability[];
}> {
  return getJson("/api/trading/status");
}

export function getTradingSettings(): Promise<{ settings: TradingSettings }> {
  return getJson("/api/trading/settings");
}

export function updateTradingSettings(
  input: Pick<
    TradingSettings,
    | "live_trading_enabled"
    | "kill_switch_active"
    | "pilot_only"
    | "max_order_shares"
    | "max_order_notional_usd"
    | "version"
  >,
): Promise<{ settings: TradingSettings }> {
  return getJson("/api/trading/settings", {
    method: "PUT",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(input),
  });
}

export function refreshPortfolio(): Promise<{ refresh: RefreshResult }> {
  return getJson("/api/refresh", { method: "POST" });
}

export function getActivity(filters: ActivityFilters = {}): Promise<{
  activities: Activity[];
  pagination: { limit: number; offset: number; total: number };
}> {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(filters)) {
    if (value !== undefined && value !== "") {
      params.set(key, String(value));
    }
  }
  const query = params.toString();
  return getJson(`/api/activity${query ? `?${query}` : ""}`);
}

export function searchInstruments(
  query: string,
): Promise<{ instruments: Instrument[] }> {
  return getJson(`/api/instruments/search?query=${encodeURIComponent(query)}`);
}

export function getQuote(instrumentId: string): Promise<{ quote: Quote }> {
  return getJson(`/api/instruments/${encodeURIComponent(instrumentId)}/quote`);
}

export function createOrderDraft(input: {
  account_id: string;
  instrument_id: string;
  side: string;
  order_type: string;
  quantity: string;
  limit_price?: string | null;
}): Promise<{ draft: OrderDraft }> {
  return getJson("/api/order-drafts", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(input),
  });
}

export function confirmOrderDraft(
  draftId: string,
  expectedFingerprint: string,
): Promise<{ order: Order }> {
  return getJson(`/api/order-drafts/${encodeURIComponent(draftId)}/confirm`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({
      expected_fingerprint: expectedFingerprint,
      confirmed: true,
    }),
  });
}

export function getUnresolvedOrders(
  accountId: string,
): Promise<{ orders: Order[] }> {
  return getJson(
    `/api/accounts/${encodeURIComponent(accountId)}/unresolved-orders`,
  );
}

export function getUnresolvedCancellations(
  accountId: string,
): Promise<{ cancellations: { broker_order_id: string; state: string }[] }> {
  return getJson(
    `/api/accounts/${encodeURIComponent(accountId)}/cancellations`,
  );
}

export function reconcileOrder(orderId: string): Promise<{ order: Order }> {
  return getJson(`/api/orders/${encodeURIComponent(orderId)}/reconcile`, {
    method: "POST",
  });
}

export function cancelBrokerOrder(
  accountId: string,
  orderId: string,
): Promise<{ state: string }> {
  return getJson(
    `/api/accounts/${encodeURIComponent(accountId)}/broker-orders/${encodeURIComponent(orderId)}/cancel`,
    {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ confirmed: true }),
    },
  );
}

export function reconcileCancellation(
  accountId: string,
  orderId: string,
): Promise<{ state: string }> {
  return getJson(
    `/api/accounts/${encodeURIComponent(accountId)}/broker-orders/${encodeURIComponent(orderId)}/reconcile-cancellation`,
    { method: "POST" },
  );
}

export type PortfolioScope = "real" | "paper" | "sample";

export function getOverview(scope?: PortfolioScope): Promise<OverviewResponse> {
  return getJson(`/api/overview${scope ? `?scope=${scope}` : ""}`);
}

export function getOverviewHistory(
  scope?: PortfolioScope,
): Promise<HistoryResponse> {
  return getJson(`/api/overview/history${scope ? `?scope=${scope}` : ""}`);
}

export type IntradayBar = {
  time: string;
  open: string;
  high: string;
  low: string;
  close: string;
  volume: string;
};

export type IntradayHistory = {
  session_date: string;
  extended_hours: boolean;
  source: string;
  feed: string;
  delay_seconds: number;
  available_through: string;
  bars: IntradayBar[];
};

export type BrokerOrderHistory = {
  execution_environment?: "live" | "paper";
  account: Pick<Account, "id" | "label" | "provider">;
  coverage: "open_and_executed" | "executed_only" | "unsupported";
  freshness: string;
  warning: string;
  synced_at: string | null;
  lookback_days: number | null;
  source: string;
  truncated: boolean;
  orders: {
    id: string;
    account_id: string;
    leg_id: string | null;
    client_order_id: string | null;
    filled_avg_price: string | null;
    symbol: string;
    side: string;
    order_type: string;
    quantity: string | null;
    filled_quantity: string | null;
    status: string;
    limit_price: string | null;
    time_placed: string | null;
    time_executed: string | null;
  }[];
};

export function getIntraday(
  instrumentId: string,
  extendedHours: boolean,
): Promise<{ history: IntradayHistory }> {
  return getJson(
    `/api/instruments/${encodeURIComponent(instrumentId)}/intraday?extended_hours=${extendedHours}`,
  );
}

export function getBrokerOrders(
  accountId: string,
  symbol: string,
  status: "open" | "closed" | "all" = "all",
): Promise<{ history: BrokerOrderHistory }> {
  return getJson(
    `/api/accounts/${encodeURIComponent(accountId)}/broker-orders?symbol=${encodeURIComponent(symbol)}&status=${status}`,
  );
}

export type ConnectionAccount = {
  account_id: string;
  label: string;
  connection_id: string;
  provider_route: string;
  active: boolean;
  included: boolean;
  trade_enabled: boolean;
  version: number;
  environment?: string;
  credential_version?: number;
  relink_required?: boolean;
  access?: ConnectionAccess;
  brokerage?: string;
  account_number_masked?: string | null;
  nickname?: string | null;
  broker_label?: string;
  last_synced_at?: string | null;
  is_stale?: boolean;
};

export type ConnectionAccess =
  | "paper"
  | "read_only"
  | "sample"
  | "manual_snapshot";

export type ConnectionOption = {
  id: string;
  name: string;
  access: ConnectionAccess;
  summary: string;
  available: boolean;
  setup_status: "ready" | "needs_setup" | "not_supported" | "planned";
  reason: string | null;
  next_steps: string[];
};

export type PaperKeys = { apiKey: string; secretKey: string };

export function linkAlpacaPaper(keys: PaperKeys): Promise<unknown> {
  return getJson("/api/connections/alpaca/paper", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ api_key: keys.apiKey, secret_key: keys.secretKey }),
  });
}

export function replaceConnectionCredentials(
  connectionId: string,
  version: number,
  keys: PaperKeys,
): Promise<unknown> {
  return getJson(
    `/api/connections/${encodeURIComponent(connectionId)}/credentials`,
    {
      method: "PUT",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({
        api_key: keys.apiKey,
        secret_key: keys.secretKey,
        version,
      }),
    },
  );
}

export function saveSnapTradeSetup(keys: {
  clientId: string;
  consumerKey: string;
}): Promise<unknown> {
  return getJson("/api/connections/snaptrade/setup", {
    method: "PUT",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({
      client_id: keys.clientId,
      consumer_key: keys.consumerKey,
    }),
  });
}

export function getConnections(): Promise<{
  configured: Record<string, boolean>;
  snaptrade_setup?: { can_edit: boolean; saved: boolean };
  options?: ConnectionOption[];
  accounts: ConnectionAccount[];
}> {
  return getJson("/api/connections");
}

export function connectProvider(provider: string): Promise<unknown> {
  return getJson(`/api/connections/${encodeURIComponent(provider)}`, {
    method: "POST",
  });
}

export function disconnectProvider(connectionId: string): Promise<unknown> {
  return getJson(
    `/api/connections/${encodeURIComponent(connectionId)}/disconnect`,
    { method: "POST" },
  );
}

export function updateAccountConnection(
  account: ConnectionAccount,
  change: { included: boolean } | { trade_enabled: boolean } | { nickname: string },
): Promise<unknown> {
  return getJson(
    `/api/accounts/${encodeURIComponent(account.account_id)}/connection-settings`,
    {
      method: "PUT",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ ...change, version: account.version }),
    },
  );
}

export function getSnapTradePortal(
  target: { reconnect?: string; broker?: "SCHWAB" | "FIDELITY" } = {},
): Promise<{ url: string }> {
  const params = new URLSearchParams();
  if (target.broker) params.set("broker", target.broker);
  if (target.reconnect) params.set("reconnect", target.reconnect);
  const query = params.size ? `?${params}` : "";
  return getJson(`/api/connections/snaptrade/portal${query}`, {
    method: "POST",
  });
}

export function reactivateConnection(connectionId: string): Promise<unknown> {
  return getJson(
    `/api/connections/${encodeURIComponent(connectionId)}/reactivate`,
    { method: "POST" },
  );
}

export type StoredOrder = {
  id: string;
  draft_id: string;
  fingerprint: string;
  account: {
    id: string;
    label: string;
  };
  provider: string;
  instrument: {
    id: string;
    symbol: string;
  };
  instruction: {
    side: "buy" | "sell" | string;
    type: "market" | "limit" | string;
    quantity: string;
    limit_price: string | null;
    time_in_force?: string;
  };
  state: string;
  broker_order_id: string | null;
  result: {
    code: string | null;
    message: string | null;
    source: string | null;
  };
  fill: {
    quantity: string;
    average_price: string | null;
  } | null;
  remaining_quantity?: string | null;
  provider_submission_started_at?: string | null;
  provider_updated_at: string | null;
  provider_status_label: string | null;
  created_at: string;
  updated_at: string;
  version: number;
  can_cancel?: boolean;
  blocking_reason?: string | null;
  warnings?: string[];
  draft?: {
    id: string;
    created_at: string;
    expires_at: string;
    instruction: {
      instrument_id: string;
      symbol: string;
      side: string;
      type: string;
      quantity: string;
      limit_price: string | null;
    };
    warnings?: string[];
  };

  reconciliation?: {
    status: string;
    source: string | null;
    provider_updated_at: string | null;
    next_refresh_at: string | null;
    target_order_id: string | null;
  };
};

export type OrderRefreshGroup = {
  provider: string;
  account_id: string;
  target_order_id: string | null;
  next_refresh_at: string;
};

export type OrderListPage = {
  orders: StoredOrder[];
  next_cursor: string | null;
  refresh_groups: OrderRefreshGroup[];
  server_time: string;
};

export type OrderAuditEvent = {
  event_id: string;
  draft_id: string | null;
  order_id: string | null;
  account_id: string | null;
  type: string;
  actor: string;
  previous_state: string | null;
  next_state: string | null;
  code: string | null;
  details: Record<string, unknown>;
  occurred_at: string;
};

export type OrderAuditPage = {
  events: OrderAuditEvent[];
  next_cursor: string | null;
};

export type RefreshOrderResult = {
  order: StoredOrder;
  refresh: {
    status:
      "attempted" | "throttled" | "target_changed" | "not_refreshable" | string;
    provider_read_started: boolean;
    next_refresh_at: string | null;
    target_order_id: string | null;
    server_time: string;
  };
};

export type OrderListFilters = {
  account_id?: string;
  provider?: string;
  symbol?: string;
  state?: string[];
  start_date?: string;
  end_date?: string;
  limit?: number;
  cursor?: string;
};

export type OrderAuditFilters = OrderListFilters & {
  order_id?: string;
  draft_id?: string;
};

function orderQueryString(filters: OrderAuditFilters): string {
  const params = new URLSearchParams();
  for (const key of [
    "order_id",
    "draft_id",
    "account_id",
    "provider",
    "symbol",
    "start_date",
    "end_date",
    "cursor",
  ] as const) {
    const value = filters[key];
    if (value) params.set(key, value);
  }
  for (const state of filters.state ?? []) params.append("state", state);
  if (filters.limit) params.set("limit", String(filters.limit));
  const query = params.toString();
  return query ? `?${query}` : "";
}

export function getOrders(
  filters: OrderListFilters = {},
): Promise<OrderListPage> {
  return getJson(`/api/orders${orderQueryString(filters)}`);
}

export function getOrderAudit(
  filters: OrderAuditFilters = {},
): Promise<OrderAuditPage> {
  return getJson(`/api/order-audit${orderQueryString(filters)}`);
}

export function refreshOrder(
  orderId: string,
  mode: "scheduled" | "manual" = "manual",
): Promise<RefreshOrderResult> {
  return getJson(`/api/orders/${encodeURIComponent(orderId)}/refresh`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ mode }),
  });
}

export type ConfirmOrderCancellationInput = {
  expected_version: number;
  expected_state: string;
  confirmed: boolean;
};

export type ConfirmOrderCancellationResponse = {
  order: StoredOrder;
};

export function confirmOrderCancellation(
  orderId: string,
  input: ConfirmOrderCancellationInput,
): Promise<ConfirmOrderCancellationResponse> {
  return getJson(`/api/orders/${encodeURIComponent(orderId)}/cancel/confirm`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(input),
  });
}

export function getOrder(orderId: string): Promise<{ order: StoredOrder }> {
  return getJson(`/api/orders/${encodeURIComponent(orderId)}`);
}

export type CreateMcpAuthorizationResult = {
  authorization_id: string;
  code: string;
  expires_at: string;
  draft: {
    id: string;
    symbol: string;
    side: string;
    quantity: string;
    order_type: string;
    limit_price: string | null;
    fingerprint: string;
  };
};

export function getOrderDraft(draftId: string): Promise<{ draft: OrderDraft }> {
  return getJson(`/api/order-drafts/${encodeURIComponent(draftId)}`);
}

export function issueMcpAuthorization(
  draftId: string,
  expectedFingerprint: string,
  confirmed: boolean,
): Promise<CreateMcpAuthorizationResult> {
  return getJson(
    `/api/order-drafts/${encodeURIComponent(draftId)}/mcp-authorization`,
    {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({
        expected_fingerprint: expectedFingerprint,
        confirmed,
      }),
    },
  );
}

export type StoredCancellationRequest = {
  id: string;
  order_id: string;
  expected_version: number;
  expected_state: string;
  account_id: string;
  provider: string;
  symbol: string;
  broker_order_id: string | null;
  remaining_quantity: string;
  fingerprint: string;
  created_at: string;
  expires_at: string;
  status: string;
  invalidation_reason: string | null;
};

export type CreateCancellationMcpAuthorizationResult = {
  authorization_id: string;
  code: string;
  expires_at: string;
  cancellation_request: StoredCancellationRequest;
};

export function getCancellationRequest(
  requestId: string,
): Promise<{ cancellation_request: StoredCancellationRequest }> {
  return getJson(`/api/cancellation-requests/${encodeURIComponent(requestId)}`);
}

export function createCancellationMcpAuthorization(
  requestId: string,
  expectedFingerprint: string,
  confirmed: boolean,
): Promise<CreateCancellationMcpAuthorizationResult> {
  return getJson(
    `/api/cancellation-requests/${encodeURIComponent(requestId)}/mcp-authorization`,
    {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({
        expected_fingerprint: expectedFingerprint,
        confirmed,
      }),
    },
  );
}

export type StoredSchwabAccountMapping = {
  id: string;
  account_id: string;
  masked_account_number: string;
  created_at: string;
  updated_at: string;
};

export type SchwabAccountCandidate = {
  candidate_id: string;
  masked_account_number: string;
  is_mapped: boolean;
  mapped_to_account_id: string | null;
  suggested: boolean;
};

export type SchwabAccountReadiness = {
  account_id: string;
  state:
    | "ready"
    | "not_configured"
    | "not_opted_in"
    | "auth_failed"
    | "not_entitled"
    | "unmapped"
    | "account_unavailable"
    | "unsupported_account";
  ready: boolean;
  masked_account_number: string | null;
  message: string;
  details: Record<string, unknown>;
};

export function getSchwabMapping(
  accountId: string,
): Promise<{ mapping: StoredSchwabAccountMapping }> {
  return getJson(`/api/schwab/mapping/${encodeURIComponent(accountId)}`);
}

export function getSchwabMappingCandidates(
  accountId: string,
): Promise<{ account_id: string; candidates: SchwabAccountCandidate[] }> {
  return getJson(
    `/api/schwab/mapping/candidates?account_id=${encodeURIComponent(accountId)}`,
  );
}

export function saveSchwabMapping(
  accountId: string,
  data: {
    candidate_id: string;
    confirmed: boolean;
  },
): Promise<{ mapping: StoredSchwabAccountMapping }> {
  return getJson(`/api/schwab/mapping/${encodeURIComponent(accountId)}`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(data),
  });
}

export function deleteSchwabMapping(
  accountId: string,
): Promise<{ deleted: boolean; account_id: string }> {
  return getJson(`/api/schwab/mapping/${encodeURIComponent(accountId)}`, {
    method: "DELETE",
  });
}

export function getSchwabReadiness(
  accountId: string,
): Promise<{ readiness: SchwabAccountReadiness }> {
  return getJson(`/api/schwab/readiness/${encodeURIComponent(accountId)}`);
}

export type OwnerSession = {
  login_required: boolean;
  authenticated: boolean;
  provider?: "google" | null;
  mode?: "local" | "google";
  user_id?: string | null;
};

export const SIGN_IN_PATH = "/api/auth/google/start";

export function getOwnerSession(): Promise<OwnerSession> {
  return getJson<OwnerSession>(SESSION_PATH);
}

export async function signOut(): Promise<void> {
  const response = await fetch("/api/auth/logout", {
    method: "POST",
    credentials: "same-origin",
  });
  if (!response.ok) {
    throw new ApiError(response.status, "Sign-out failed");
  }
}
