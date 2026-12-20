# HTTP API

[Wiki home](Home.md) · [Fixture setup](Getting-Started.md)

The [FastAPI application](../../portfolio_mcp/api/app.py) exposes interactive
documentation at `/docs` and the complete schema at `/openapi.json` on the
API port. The paths below are relative to `/api`. Start a fixture instance
before trying requests from the interactive docs.

## Portfolio and market data

| Method and path | Purpose |
| --- | --- |
| `GET /health` | Process health; not a brokerage readiness check. |
| `POST /refresh`, `GET /refreshes/latest` | Refresh and save the portfolio, or inspect the latest saved refresh result. |
| `GET /overview`, `GET /overview/history` | Backend-computed totals, allocations, and coverage, or saved portfolio history. |
| `GET /accounts`, `GET /accounts/{account_id}` | List included saved accounts or inspect a saved account. |
| `GET /accounts/{account_id}/positions`, `GET /accounts/{account_id}/daily-values` | Saved holdings or daily account values. |
| `GET /activity` | Saved transactions; filter by `account_id`, `provider`, `type`, `symbol`, `start_date`, and `end_date`. Uses `limit` and `offset` pagination. |
| `GET /instruments/search` | Search by `query`. |
| `GET /instruments/{instrument_id}/quote` | Read the provider quote. |
| `GET /instruments/{instrument_id}/intraday` | Request intraday history with optional `extended_hours`. Returns 501 when the provider does not support intraday. |

## Connections and readiness

| Method and path | Purpose |
| --- | --- |
| `GET /connections`, `POST /connections/{provider_route}` | Inspect your own account routes or connect a configured non-Alpaca provider. |
| `POST /connections/alpaca/paper`, `PUT /connections/{connection_id}/credentials` | Browser only. Link your Alpaca paper account with `api_key` and `secret_key`, or replace its keys with the current `credential_version` as `version`. Keys are checked read-only against Alpaca paper, stored encrypted and never returned; trading starts off. 422 rejected keys, 409 already linked or changed, 429 rate limited, 503 Alpaca or encryption unavailable. |
| `POST /connections/snaptrade/portal` | Request a SnapTrade connection or reconnect URL. |
| `POST /connections/{connection_id}/reactivate`, `POST /connections/{connection_id}/disconnect` | Change the local connection state. |
| `PUT /accounts/{account_id}/connection-settings` | Change either inclusion or trading permission, one at a time, with the current version. |
| `GET /trading/status`, `GET /accounts/{account_id}/capabilities` | Read provider health and account capabilities. |
| `GET /trading/settings`, `PUT /trading/settings` | Read or replace the owner trading settings. |
| `GET /schwab/mapping`, `GET /schwab/mapping/candidates`, `GET/POST/DELETE /schwab/mapping/{account_id}` | View mapping candidates and manage verified mappings. The candidates query requires `account_id`. |
| `GET /schwab/readiness`, `GET /schwab/readiness/{account_id}` | Inspect Schwab readiness for all applicable accounts or one account. |

## Drafts, orders, and cancellations

| Method and path | Purpose |
| --- | --- |
| `POST /order-drafts`, `GET /order-drafts/{draft_id}` | Create or read an order draft. |
| `POST /order-drafts/{draft_id}/confirm` | Confirm the reviewed draft for guarded submission. |
| `POST /order-drafts/{draft_id}/mcp-authorization` | Authorize a reviewed draft for one-time MCP submission. |
| `GET /orders`, `GET /orders/{order_id}`, `GET /order-audit` | Query local orders and audit events; the lists support cursor pagination. |
| `POST /orders/{order_id}/refresh`, `POST /orders/{order_id}/reconcile` | Refresh an order's state or reconcile an unknown order. |
| `POST /orders/{order_id}/cancel/confirm` | Confirm cancellation of a local order against the reviewed state and version. |
| `GET /cancellation-requests/{request_id}`, `POST /cancellation-requests/{request_id}/mcp-authorization` | Read an MCP cancellation request or issue its one-time code. |
| `GET /accounts/{account_id}/broker-orders` | Read provider order history scoped to an account, with required `symbol` and optional `status` (open, closed, or all). |
| `GET /accounts/{account_id}/unresolved-orders`, `GET /accounts/{account_id}/cancellations`, `GET /accounts/{account_id}/cancellation-attempts` | Inspect unresolved orders and cancellation records. |
| `POST /accounts/{account_id}/broker-orders/{broker_order_id}/cancel`, `POST /accounts/{account_id}/broker-orders/{broker_order_id}/reconcile-cancellation` | Confirm or reconcile cancellation of a broker order. |

## Bot tokens

Automated agents call the API with `Authorization: Bearer <token>`. Each bot
has one active token bound to a role; the value is shown once at creation and
only its SHA-256 hash is stored.

| Method and path | Purpose |
| --- | --- |
| `GET /bot-tokens`, `POST /bot-tokens` | List tokens, or issue one with `name` and `role` (`macro`, `research`, `post_trade_review`). A bot with an active token must be revoked first. |
| `POST /bot-tokens/{token_id}/revoke` | Revoke a token; its next call returns 401. |
| `GET /bot-token-calls` | Newest-first audit of every call made with a bot token, including denied, revoked and unknown tokens. Page older entries with `limit` and `before_id` (`next_before_id` from the previous page). |

`python -m portfolio_mcp.bot_tokens create --name NAME --role ROLE`, `list`
and `revoke TOKEN_ID` do the same against `PORTFOLIO_DATABASE_URL`.

| Role | May call |
| --- | --- |
| `macro` | `GET /health`, instrument search/quote/intraday, `GET /overview`, `GET /overview/history`, `GET /refreshes/latest` |
| `research` | The above, plus `GET /accounts`, one account, its positions and daily values, `GET /activity`, `GET /trading/status` |
| `post_trade_review` | The above, plus `GET /orders`, `GET /orders/{order_id}`, `GET /order-audit` |

Each role may also `POST /memos/{memo_role}` for its own role (see
[Analyst memos](#analyst-memos)). Everything else returns 403 for every bot token: drafts,
confirmations, MCP authorizations, cancellations, refresh and reconcile,
trading settings, connections, Schwab mapping and readiness, broker orders,
token management, and any route not listed in `ROUTE_SCOPES` in
[bot_tokens.py](../../portfolio_mcp/bot_tokens.py), so new endpoints (such as
mandates) are closed to bots until listed.

When Google sign-in is configured, every request except
`GET /api/auth/session` and the sign-in redirects needs the owner's session
cookie or a bot token, and each acts only on its own user's data.
`GET /api/auth/google/start` sends the browser to Google,
`GET /api/auth/google/callback` finishes sign-in and sets the session cookie,
and `POST /api/auth/logout` revokes it. Writes made with the cookie are refused
when they come from another site. Without Google sign-in (local runs only),
requests without a bearer token act as the bound local owner; never expose such
an instance beyond loopback.

Order actions can affect a live account when its route and owner safeguards
allow it. See [Trading safety](Trading-Safety.md) before using these endpoints.
Clients should follow the response shape for the endpoint: several custom
handlers return an `error` object with `code` and `message`, while standard
FastAPI HTTP errors use `detail`.


## Analyst memos

The analyst bots post their research here. A memo is checked against a fixed
schema before anything is stored: unknown fields, wrong types (a score sent as
a string), out-of-range numbers, unknown regimes, control characters and
non-http sources are rejected with 422 `invalid_memo`, and a rejected memo
stores nothing. Scores are logged only; no order path reads them.

| Method and path | Purpose |
| --- | --- |
| `POST /memos/{memo_role}` | Bot token only, and only for the token's own role. Returns 201 with the stored rows. The owner cannot write memos. |
| `GET /memos` | Owner only. Newest first; filter with `memo_role` and `symbol`, page with `limit` and `before_id` (`next_before_id`). |
| `GET /memos/{memo_id}` | Owner only. One stored row. |

| Role | Body |
| --- | --- |
| `macro` | `as_of`, `regime` (`risk_on`, `neutral`, `defensive`), `confidence` (0 to 1), `summary`, optional `sources` |
| `research` | `as_of`, `theses`: 1 to 60 entries with distinct symbols, each `symbol`, `score` (-1 to 1), `earnings_flag`, `confidence`, `thesis`, optional `bull_catalysts`, `bear_catalysts`, `invalidation`, `sources`. One bad entry rejects the whole memo. |
| `post_trade_review` | `as_of`, `memo`, optional `sources` |

`as_of` is an ISO date no later than tomorrow. Numbers must be JSON numbers.

## Scheduled jobs

The paper trading desk runs from one route that the `Desk jobs` GitHub Actions workflow calls every 5 minutes
on weekdays. It takes no input: it runs whichever jobs are due for the trading
day (bar sync, portfolio refresh, memo check, order reconciliation, each
scheduled strategy under its mandate, end-of-day summary) and records each in
`desk_job_runs` so nothing runs twice.

GitHub can start a call some minutes late. A strategy whose first call lands at
or after the close is recorded `missed` and sends nothing, so set `run_at` at
least 30 minutes before the close.

| Route | Caller | Purpose |
| --- | --- | --- |
| `GET /jobs/tick` | `CRON_SECRET` bearer or owner | Run due jobs |
| `POST /jobs/tick` | Owner | Run due jobs by hand |
| `GET /jobs/runs?trading_date=` | Owner | Job runs and the day's summary |
| `GET /jobs/alerts?trading_date=` | Owner | Urgent alerts raised that day and whether each was sent |
| `GET /strategy-schedules` | Owner | Scheduled strategies |
| `PUT /strategy-schedules/{strategy_id}` | Owner | Set a strategy, its parameters and New York `run_at` |

A strategy is halted for the day when its daily bars are stale or its account
has an order in an unknown state. A halt, a tripped risk limit, a failed or
unfinished job, or a calendar outage sends one urgent alert through the channel
set in [Configuration](Configuration.md). Bot tokens cannot call any of these routes.
