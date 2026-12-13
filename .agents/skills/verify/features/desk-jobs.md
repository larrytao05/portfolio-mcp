# Scheduled desk jobs

No dashboard surface: this is a backend check, not a browser journey. Run it when `portfolio_mcp/desk_jobs.py`, `market_calendar.py`, `desk_alerts.py`, the `desk_job_runs`, `strategy_schedules` or `desk_alerts` tables, `.github/workflows/desk-jobs.yml`, or anything the jobs call (mandate runs, reconciliation, the price store) changes.

## Sub-features

- `tick`: `GET /api/jobs/tick` is the only entry point. The `Desk jobs` GitHub Actions workflow (`.github/workflows/desk-jobs.yml`) calls it every 5 minutes on weekdays with `Authorization: Bearer $CRON_SECRET`; the owner can `POST` it. GitHub may start a scheduled run some minutes late, so a job runs at the first tick at or after its time. A strategy whose first tick lands at or after the close is recorded `missed` and sends nothing, so set `run_at` at least 30 minutes before the close (earlier closes on half days included). Each call runs the jobs that are due and have not run that trading day, in this order: `sync_bars`, `refresh`, `memo_check` (08:30 New York), `reconcile`, each `strategy` at its `run_at`, `summary` (35 minutes after the close, once reconciliation has stopped). `desk_job_runs` has one row per job per trading day, so a repeated or overlapping tick runs nothing twice.
- `calendar`: sessions come from Alpaca's market calendar (weekday fallback only without Alpaca). No session today, or no calendar answer, runs nothing.
- `strategy`: `PUT /api/strategy-schedules/{strategy_id}` (owner only) names a registered strategy, its parameters and a New York `run_at`. The job builds the strategy's `MarketView` from every stored daily bar through the previous session (`load_history`, the same call a backtest uses for its warm-up) and passes its target weights to the existing mandate run. The scheduler never chooses weights; `None` from a strategy means hold.
- `halts`: a strategy whose symbols lack the previous session's bar is `halted` with `stale_data` and sends nothing. An account with an order in `UNKNOWN` state halts its strategies with `unknown_order` until reconciliation resolves it. Risk breakers from the mandate run are recorded the same way. Orders the guard or mandate refuse make the run `refused`.
- `alerts`: plain code in the tick, never a bot. A job that ends `halted` (`stale_data`, `unknown_order`), trips a risk breaker (`daily_loss_limit_reached`, `drawdown_limit_reached`, `risk_state_unavailable`, whether it halted the plan or the guard refused the order), ends `failed`, or is still `running` 15 minutes after it started (`job_not_finished`), and a calendar outage (`calendar_unavailable`), each store one row in `desk_alerts`, unique per trading day, job, key and code, and the tick sends it through the configured channel. A strategy that halts for a different reason on each mandate alerts once per reason. A send that fails is retried on later ticks that day, one attempt per tick, up to 5 attempts. Email checks the mail server's certificate. `ok`, `refused` by the mandate or kill switch, `skipped` and `missed` do not alert. The channel comes only from environment variables (`ALERT_PUSHOVER_*` or `ALERT_SMTP_*` with `ALERT_EMAIL_TO`); no route sets it. `GET /api/jobs/alerts?trading_date=YYYY-MM-DD` (owner only) lists the day's alerts and whether each was sent.
- `reconcile`: while any order is open or unknown, each tick from the open until 30 minutes after the close reads the broker through the existing reconciliation service and records each order's state before and after.
- `memo_check`: logs whether today's analyst memos arrived and the latest regime. Nothing reads it to decide orders.
- `summary`: the day's job statuses, halts, unknown orders caught, and each mandate order with its fill. Read with `GET /api/jobs/runs?trading_date=YYYY-MM-DD` (owner only).

## How to verify

```sh
uv run python .agents/skills/verify/scripts/verify_desk_jobs.py
```

It builds the real FastAPI app on a scratch SQLite database with fixture portfolio and quotes, a fake clock, a fake Alpaca calendar, a fake daily-bar feed, a fake broker and a fake alert sender, then replays Friday 2026-09-11 through the tick route. It needs no secrets and touches no brokerage. Copy the `TICK` timeline and every check line into the summary:

- `job-order`: jobs ran once each in schedule order.
- `calendar`: a Saturday, a holiday and a calendar outage run nothing.
- `strategy-under-mandate`: the 09:45 strategy's weights went through its mandate to exactly one broker submission on a fixture account.
- `unknown-order-caught`: the broker's reply to that submission is lost, the order is saved `UNKNOWN`, the next strategy on the account is halted, and the next tick's reconcile finds the order at the broker.
- `fills-reconciled`: after the fake broker fills the order, reconcile records the fill.
- `stale-data-halt`: the 15:30 strategy's symbol has no bar for the previous session, so it is halted and sends nothing.
- `memo-not-blocking`: no memo arrived and the first strategy still traded.
- `idempotent`: repeated ticks run nothing again.
- `summary`: the end-of-day summary lists the order, the three halts and the reconcile runs.
- `loss-limit-and-failure`: after the account falls 5% in the day the 10:30 strategy is halted with `daily_loss_limit_reached`; the 11:00 strategy's code raises and its job is `failed`; neither sends an order.
- `alerts-exactly-once`: the fake sender received exactly one alert for each of the unknown-order halt, the stale-data halt, the daily loss limit, the failed job and the calendar outage (two outage ticks, one alert), and nothing else.
- `alert-retried`: the sender is down when the stale-data halt happens; the alert is stored unsent and the next tick sends it once.
- `access`: bot tokens get 403 on tick, runs, alerts and schedules; a wrong or missing secret gets 401; the cron secret gets 401 on every other route, and its tick reply carries job names and statuses only (order and fill detail stays behind `GET /api/jobs/runs`).

Exit 0 with `RESULT: PASS` passes. The three tables are new, so also run the [Postgres suite](hosting.md#both-databases) for any change to them.

## Gotchas

- The registered `buy_and_hold` targets 100% of its symbol on every run, the same as in a backtest, so a scheduled `buy_and_hold` with an enabled mandate buys up to the mandate's limits. The replay registers its own fixed-weight strategy to choose smaller weights.
- A strategy must name every symbol it trades in its weights, with `0` to exit; a held symbol left out is never sold. Weights that break this fail the job with `invalid_target_weights`.
- A mandate is pinned to the strategy revision that was latest when it was created (or the one named in `strategy_revision`). After the schedule's strategy or parameters change, the job is `skipped` with `mandate_revision_mismatch` until the mandate is updated with the new `strategy_revision`. Mandates created before the strategy had a revision are not pinned.
- A job row left `running` by a crashed function is not retried that day. That is deliberate for strategy runs: a retry could send the same orders twice.
- With no alert channel configured, alerts are stored with `sent_at` empty and nothing is sent; the hosted app needs the `ALERT_*` variables before an alert reaches a phone. Setting both channels, or half of one, stops the app at startup.
- Only the current trading day's unsent alerts are retried, and only while ticks keep arriving. If the whole app or the GitHub schedule is down, no tick runs and nothing alerts.
- `sync_bars` is `skipped` without Alpaca data credentials; strategies then halt on stale data unless bars were loaded another way.
- GitHub schedules are UTC. `*/5 12-22 * * 1-5` covers 08:00 New York through the summary in both standard and daylight time. The workflow does nothing until the repository has a `CRON_SECRET` secret, and the hosted app refuses the call until the same value is set as `CRON_SECRET` in Vercel. Vercel's own cron is not used: the Hobby plan allows only daily cron jobs.

## One-time paper pilot

A pilot schedule is the owner's separate approval (`PUT /api/pilot-schedules/{strategy_id}`: revision, mandate, trading date) for one attempt by one strategy. The mandate must be a paper mandate pinned to that revision that allows only SPY. Once it exists the strategy's schedule runs only on that date, once, under that mandate alone, and may place one SPY buy of one share for at most $1,000; sells, other symbols and further orders are refused. The attempt is spent when the run starts, so a failed, refused or rejected attempt is never retried, and a spent approval cannot be re-approved. Every existing check still applies: trading enabled, kill switch, mandate terms, risk limits.

`pilot_only` in the trading settings narrows enabled trading to that pilot order: manual drafts and every other mandate get `pilot_only`. The pilot order itself is refused unless `pilot_only` is on, so it never runs while other orders are open. A settings save that leaves the field out keeps its value.

```sh
uv run python .agents/skills/verify/scripts/verify_pilot_schedule.py
```

It replays the pilot on scratch SQLite databases with a fake clock and the fixture broker and prints one `PASS`/`FAIL` line per check, ending `RESULT: PASS`.
