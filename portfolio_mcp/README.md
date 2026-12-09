# Portfolio MCP backend

`portfolio_mcp/` is the Python application layer behind the dashboard and the
MCP server. It contains the domain model, SQLite stores, external-provider
adapters, refresh and overview services, safe fake-execution workflow, and
FastAPI routes.

## Entry points

- `../api_main.py` creates the FastAPI application for the browser dashboard.
- `../main.py` creates the MCP server for stdio-based MCP clients.
- `api/app.py` defines the HTTP routes and wires services together with the
  database and configured providers.

Run the HTTP API during dashboard development:

```sh
uv run uvicorn api_main:app --reload
```

Run the MCP server:

```sh
uv run python main.py
```

## Module map

- `models.py` — domain dataclasses such as `Account`, `Position`,
  `Transaction`, `Instrument`, and `Quote`. Decimal financial values are
  serialized as strings at API boundaries.
- `schema.py` contains SQLAlchemy table declarations and exact decimal and UTC storage types.
- `database.py` creates the engine, session factory, clock and submission locks.
- `portfolio_store.py` owns saved accounts, refresh coverage, capabilities,
  provider health and coherent portfolio reads. `portfolio_records.py` contains
  their returned records and serialization.
- `order_submission_store.py`, `order_cancellation_store.py`,
  `order_authorization_store.py` and `reconciliation_store.py` own complete
  trading transactions. Each operation commits its state, authorization and audit
  changes together. Committed cancellation refusals retain their invalidation.
- `order_query_store.py` owns saved order and audit queries. `stored_orders.py`
  and `authorization_records.py` contain the returned records. Shared record
  operations in `order_record_ops.py` use the caller's transaction.
- `trading_settings_store.py` and `schwab_mapping_store.py` own persisted trading
  configuration and their returned records.
- `refresh.py` — obtains provider snapshots, persists them, and records fresh,
  partial, or failed refresh outcomes.
- `overview.py` — produces the authoritative cross-account overview read model:
  known USD totals, coverage, exclusions, allocations, gain/loss, and recorded
  daily value history.
- `api/app.py` — FastAPI route definitions and error translation.
- `provider.py` — provider protocols and provider-specific error types.
- `snaptrade.py` — SnapTrade portfolio adapter.
- `schwab_market_data.py` — Schwab instrument-search and quote adapter.
- `fixtures.py` — deterministic offline portfolio and market-data providers.
- `bootstrap.py` and `config.py` — select providers and database configuration
  from the environment.
- `trading_service.py` and `execution.py` — validates drafts and performs only
  the guarded fake-order execution path.
- `backtest/` — daily-bar backtester: `engine.py` replays a strategy one
  session at a time with next-open fills, fee and slippage; `runs.py` records
  each run and its buy-and-hold SPY benchmark in `backtest_runs`; `strategies.py`
  holds the registered strategies. Run with `python -m portfolio_mcp.backtest`.
- `server.py` — MCP tool server construction.

## Request and persistence flow

```text
FastAPI route
  -> service
  -> domain store function
  -> SQLite

refresh route
  -> configured provider
  -> refresh service
  -> domain store function
  -> SQLite
```

Routes should stay thin: validate HTTP input, call a service or store operation, and
serialize the result. Business rules belong in services. SQLAlchemy persistence
details belong in the store modules. Services receive a `Database` and import
operations directly from the relevant store; they do not open sessions.
Overview and history inputs are materialized in one explicit SQLite read
transaction. Provider health uses the same read transaction boundary.

## Data and migrations

SQLite is the local source of saved portfolio state. The default database URL
points at the ignored `portfolio.db`; set `PORTFOLIO_DATABASE_URL` to override
it. Alembic migration configuration is at the repository root:

- `../alembic/env.py` — migration environment.
- `../alembic/versions/` — ordered schema migrations.

Persisted records include accounts, positions, transactions, refresh outcomes,
daily account values, and fake-order records. Missing prices, market values,
and cost bases remain `None`/`null` rather than becoming zero.

## Providers and secrets

Fixture providers are the safe default. Optional live integrations are
read-only:

`SCHWAB_CALLBACK_URL` defaults to `https://127.0.0.1:8182`; keep the explicit
setting below when it matches the callback URL registered with Schwab.

```sh
PORTFOLIO_PROVIDER=snaptrade
SNAPTRADE_CLIENT_ID=
SNAPTRADE_CONSUMER_KEY=

MARKET_DATA_PROVIDER=schwab
SCHWAB_CLIENT_ID=
SCHWAB_CLIENT_SECRET=
SCHWAB_REFRESH_TOKEN=
SCHWAB_CALLBACK_URL=https://127.0.0.1:8182
```

To replace an expired refresh token, run
`uv run --env-file .env python -m portfolio_mcp.schwab_oauth`. Open the printed
authorization URL, complete Schwab authorization, and paste the full redirect
URL when prompted. The command prints a replacement `SCHWAB_REFRESH_TOKEN`;
manually replace that value in `.env`.

Use an uncommitted `.env` file with `uv run --env-file .env ...`. Never commit
credentials or provider payloads containing private account data.

## Tests and quality checks

Backend tests live in `../tests/`. They cover API routes, refresh persistence,
overview aggregation, provider contracts, market data, execution, and server
behavior.

```sh
uv run ruff format --check .
uv run ruff check .
uv run pyright
uv run pytest
```

Run these checks after backend changes. The project targets Python 3.12 and
uses Ruff for formatting/linting, Pyright for static type checks, and Pytest
for behavior tests.
