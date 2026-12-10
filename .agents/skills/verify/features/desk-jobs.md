# Scheduled desk jobs

No dashboard surface: this is a backend check, not a browser journey. Run it when `portfolio_mcp/desk_jobs.py`, `market_calendar.py`, the `desk_job_runs` or `strategy_schedules` tables, `.github/workflows/desk-jobs.yml`, or anything the jobs call (mandate runs, reconciliation, the price store) changes.

## Sub-features

- `tick`: `GET /api/jobs/tick` is the only entry point. The `Desk jobs` GitHub Actions workflow (`.github/workflows/desk-jobs.yml`) calls it every 5 minutes on weekdays with `Authorization: Bearer $CRON_SECRET`; the owner can `POST` it. GitHub may start a scheduled run some minutes late, so a job runs at the first tick at or after its time. A strategy whose first tick lands at or after the close is recorded `missed` and sends nothing, so set `run_at` at least 30 minutes before the close (earlier closes on half days included). Each call runs the jobs that are due and have not run that trading day, in this order: `sync_bars`, `refresh`, `memo_check` (08:30 New York), `reconcile`, each `strategy` at its `run_at`, `summary` (35 minutes after the close, once reconciliation has stopped). `desk_job_runs` has one row per job per trading day, so a repeated or overlapping tick runs nothing twice.
- `calendar`: sessions come from Alpaca's market calendar (weekday fallback only without Alpaca). No session today, or no calendar answer, runs nothing.
- `strategy`: `PUT /api/strategy-schedules/{strategy_id}` (owner only) names a registered strategy, its parameters and a New York `run_at`. The job builds the strategy's `MarketView` from stored daily bars through the previous session and passes its target weights to the existing mandate run. The scheduler never chooses weights; `None` from a strategy means hold.
- `halts`: a strategy whose symbols lack the previous session's bar is `halted` with `stale_data` and sends nothing. An account with an order in `UNKNOWN` state halts its strategies with `unknown_order` until reconciliation resolves it. Risk breakers from the mandate run are recorded the same way. Orders the guard or mandate refuse make the run `refused`.
- `reconcile`: while any order is open or unknown, each tick from the open until 30 minutes after the close reads the broker through the existing reconciliation service and records each order's state before and after.
- `memo_check`: logs whether today's analyst memos arrived and the latest regime. Nothing reads it to decide orders.
- `summary`: the day's job statuses, halts, unknown orders caught, and each mandate order with its fill. Read with `GET /api/jobs/runs?trading_date=YYYY-MM-DD` (owner only).

## How to verify

```sh
uv run python .agents/skills/verify/scripts/verify_desk_jobs.py
```

It builds the real FastAPI app on a scratch SQLite database with fixture portfolio and quotes, a fake clock, a fake Alpaca calendar, a fake daily-bar feed and a fake broker, then replays Friday 2026-09-11 through the tick route. It needs no secrets and touches no brokerage. Copy the `TICK` timeline and every check line into the summary:

- `job-order`: jobs ran once each in schedule order.
- `calendar`: a Saturday, a holiday and a calendar outage run nothing.
- `strategy-under-mandate`: the 09:45 strategy's weights went through its mandate to exactly one broker submission on a fixture account.
- `unknown-order-caught`: the broker's reply to that submission is lost, the order is saved `UNKNOWN`, the next strategy on the account is halted, and the next tick's reconcile finds the order at the broker.
- `fills-reconciled`: after the fake broker fills the order, reconcile records the fill.
- `stale-data-halt`: the 15:30 strategy's symbol has no bar for the previous session, so it is halted and sends nothing.
- `memo-not-blocking`: no memo arrived and the first strategy still traded.
- `idempotent`: repeated ticks run nothing again.
- `summary`: the end-of-day summary lists the order, both halts and the reconcile runs.
- `access`: bot tokens get 403 on tick, runs and schedules; a wrong or missing secret gets 401; the cron secret gets 401 on every other route, and its tick reply carries job names and statuses only (order and fill detail stays behind `GET /api/jobs/runs`).

Exit 0 with `RESULT: PASS` passes. The two tables are new, so also run the [Postgres suite](hosting.md#both-databases) for any change to them.

## Gotchas

- The registered `buy_and_hold` returns weights only when its symbol has a single stored bar, so on real history it holds and sends no orders. The replay registers its own fixed-weight strategy for that reason.
- A job row left `running` by a crashed function is not retried that day. That is deliberate for strategy runs: a retry could send the same orders twice.
- `sync_bars` is `skipped` without Alpaca data credentials; strategies then halt on stale data unless bars were loaded another way.
- GitHub schedules are UTC. `*/5 12-22 * * 1-5` covers 08:00 New York through the summary in both standard and daylight time. The workflow does nothing until the repository has a `CRON_SECRET` secret, and the hosted app refuses the call until the same value is set as `CRON_SECRET` in Vercel. Vercel's own cron is not used: the Hobby plan allows only daily cron jobs.
