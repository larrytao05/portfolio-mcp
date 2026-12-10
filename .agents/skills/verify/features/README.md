# Portfolio verification map

Run the common path in [verify](../SKILL.md), then every sub-feature relevant to the change. Use fixture data and the new isolated run only.

| Feature | Journeys |
| --- | --- |
| [Overview and accounts](overview-accounts.md) | Totals, chart ranges, inspection, gaps/coverage, disclosures, refresh/persistence |
| [Connections](connections.md) | Account discovery, hide/include, disconnect/reconnect, permissions and persistence |
| [Positions](positions.md) | Cross-account ownership, search/account/asset filters, exact sorting, stale/failed loads |
| [Activity](activity.md) | Saved feed, filters, pagination, empty/failure states |
| [Market data](market-data.md) | Search, intraday chart, quotes, positions, open/history orders, pagination and coverage |
| [Strategies](strategies.md) | Shipped strategy list, real mandates, persisted backtest run against SPY, run picker, metrics, owner-only Run backtest form, no-data and no-backtest states (`seed_desk.py`) |
| [Research](research.md) | Bot memos with scores and confidence, memo-type filter, empty state (after `check_memos.py`) |
| [Performance](performance.md) | Daily equity and drawdown per environment, paper/live kept apart, slippage, incomplete days, empty states (`--history`) |
| [Trading safety](trading-safety.md) | Readiness, blocked safeguards, draft validation, fixture-only order review |
| [Hosting](hosting.md) | Suite on Postgres, owner sign-in/sign-out, closed-by-default hosted API |
| [Bot tokens](bot-tokens.md) | Per-role read scopes, rejected order/cancel/mandate/credential paths, revocation, call audit |
| [Risk limits and mandates](mandates.md) | Owner-only mandate create/update, hard limits, guard-blocked run, bot denial (scripted) |
| [Analyst memos](memos.md) | Own-role writes only, malformed/injected memos rejected and not stored, owner reads of stored values (scripted) |
| [Daily price store](price-store.md) | Universe, Alpaca daily-bar backfill and idempotency, frozen bar fixture (scripted, paper keys) |
| [Backtester](backtester.md) | Golden buy-and-hold SPY return, next-open fills with costs, look-ahead and holdout rejection, trial count (scripted, no secrets) |
| [Scheduled desk jobs](desk-jobs.md) | Fake-clock trading day: job order, strategy under mandate, unknown order caught, fill reconciled, stale-data halt, loss limit, failed job, exactly one alert per case through a fake sender, cron-secret and bot denial (scripted, no secrets) |

A journey without its required fixture/precondition is `BLOCKED`, not passed. The default fixture has nine positions and six activities; it cannot prove a second activity page without extra fixture setup. A single refreshed day cannot prove a multi-day chart. The `--history` run supplies chart gaps and partial coverage; component/API tests cover additional failure states and must be labeled as that evidence.
