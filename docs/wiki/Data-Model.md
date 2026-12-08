# Data model and migrations

[Wiki home](Home.md) · [Architecture](Architecture.md)

[schema.py](../../portfolio_mcp/schema.py) defines the SQLAlchemy records.
The application uses SQLite, with financial decimals stored as text to
preserve precision and timezone-aware timestamps normalized to UTC.

| Record group | What it stores |
| --- | --- |
| `accounts`, `positions`, `daily_account_values` | Saved accounts, one position per account and symbol, and one value per account and snapshot date. Refresh determines the snapshot date in America/New_York. Missing price, market value, or cost basis can be null. |
| `refresh_runs`, `refresh_provider_outcomes`, `activities` | Saved refresh status, provider outcomes, and transaction history. |
| `connections`, `account_routes`, `account_capabilities`, `schwab_account_mappings` | Connection and route state, account capabilities, and verified Schwab mappings. |
| `bot_tokens`, `bot_token_calls` | Hashed, revocable per-bot API tokens and the audit of every call made with one. |
| `trading_settings`, `order_drafts`, `orders`, `order_events` | Owner safeguards, reviewed order inputs, tracked orders, and their audit events. |
| `mcp_authorizations`, `order_authorizations`, `cancellation_requests`, `order_reconciliation_gates` | Authorization, pending cancellation requests, and reconciliation state. |
| `cancellation_attempts`, `imported_cancellation_events` | Cancellation state and event history for imported broker orders. |
| `research_theses` | Schema-checked analyst memos: one row per macro regime call, per-symbol research thesis (score from -1 to 1, earnings flag) or daily post-trade review, with the writing bot token. Check constraints enforce the regime values, score range and per-role shape. |
| `daily_bars`, `universe_symbols` | Daily price history for the fixed trading-desk universe: raw OHLCV plus adjusted close per symbol and session, and each symbol's asset class and average dollar volume. |

[Portfolio refresh](../../portfolio_mcp/refresh.py) and the
[portfolio store](../../portfolio_mcp/portfolio_store.py) handle persistence.
[Overview](../../portfolio_mcp/overview.py) derives totals, allocations, and
history from saved data. Incomplete or stale coverage should remain visible.

The [price store](../../portfolio_mcp/price_store.py) defines the universe and
the `DailyBarProvider` interface. `python -m portfolio_mcp.price_backfill`
fills `daily_bars` from Alpaca (history since 2016, completed sessions only)
into `PORTFOLIO_DATABASE_URL`; reruns update only bars whose values changed,
such as adjusted closes restated after a dividend. A run limited to recent
dates also rereads the latest stored bar before its start, and refreshes that
symbol's whole stored history when its adjusted close was restated.

## Schema changes

[Database startup](../../portfolio_mcp/database.py) runs Alembic upgrade to
head before setting up application sessions. Changes to persisted schema
need a revision in [alembic/versions](../../alembic/versions/) as well as the
appropriate model changes. Verify upgrades on an isolated database,
including existing data when the migration transforms it. The
[migration tests](../../tests/test_merge_migrations.py) cover migration paths
through the merged revision history.
