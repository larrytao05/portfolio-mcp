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
| `GET /connections`, `POST /connections/{provider_route}` | Inspect account routes or connect a configured provider. |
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

Order actions can affect a live account when its route and owner safeguards
allow it. See [Trading safety](Trading-Safety.md) before using these endpoints.
Clients should follow the response shape for the endpoint: several custom
handlers return an `error` object with `code` and `message`, while standard
FastAPI HTTP errors use `detail`.
