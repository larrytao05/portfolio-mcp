# Risk limits and mandates

Run when the risk engine, mandates, mandate runs, or the order guard change. Use a fixture run started with `start --history`; never `--paper`.

```sh
python3 .agents/skills/verify/scripts/check_mandates.py RUN_DIR
```

It drives the running FastAPI app over HTTP on the blocked run: refreshes the fixture portfolio, rejects malformed mandates, creates one, checks duplicate and stale-version refusals, updates it, runs target weights and confirms every planned order is refused by the shared guard with no order saved, sets and re-reads the hard risk limits, disables the mandate, and confirms a bot token gets 403 on every mandate and risk route. Record its exit code and printed line.

A mandate always carries a daily loss limit, which needs a saved account value from an earlier day. A run without `--history` has none, so there the script instead confirms the run stops with `risk_state_unavailable` and no orders, and prints that the guard refusal was not exercised; that line is not evidence for the guard. Run `doctor` afterward; safeguards must still be blocked.

Also confirm by hand:

1. `uv run pytest tests/test_portfolio_risk.py tests/test_mandates.py` passes. The Hypothesis properties there are the evidence that no planned or submitted order set exceeds a position cap or a mandate's symbols, daily notional or daily order count, and that the daily loss limit and drawdown breaker stop a run regardless of the mandate.
2. `scripts/postgres_suite.py` passes, since mandates and risk limits are persisted.

Accepted mandate orders need trading enabled and a current capability, which the blocked run does not have; they are covered by the API tests only and must be labeled as that evidence. Do not enable trading on the verify run to exercise them.
