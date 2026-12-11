#!/usr/bin/env python3
"""Give a running fixture verify run a mandate and backtest runs to display."""

# ruff: noqa: E402

import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT))

from check_bot_tokens import call, expect

from portfolio_mcp.backtest import BuyAndHold, run_backtest
from portfolio_mcp.database import Database
from portfolio_mcp.price_store import read_bars_csv, sync_universe, upsert_daily_bars

BARS = ROOT / "tests/fixtures/daily_bars_2023_2024.csv"
RUNS = (
    ("SPY", date(2023, 1, 1), date(2024, 12, 31)),
    ("QQQ", date(2023, 1, 1), date(2024, 12, 31)),
    ("QQQ", date(2024, 1, 1), date(2024, 12, 31)),
)
OWNER_ONLY = (
    "/api/strategies",
    "/api/backtest-runs",
    "/api/backtest-runs/1",
    "/api/performance",
)
BACKTEST = {
    "strategy": BuyAndHold.name,
    "params": {"symbol": "SPY"},
    "start_date": "2023-01-01",
    "end_date": "2024-12-31",
    "initial_cash": "100000",
    "fee_bps": "1",
    "slippage_bps": "5",
}
RULES = {
    "version": 1,
    "universe": ["SPY"],
    "entry": [],
    "exit": [],
    "rank": None,
    "weight": {"kind": "equal_slots"},
    "rebalance": "monthly",
}
AUTHORING = (
    ("/api/strategy-rules/review", {"rules": RULES}),
    ("/api/strategies", {"id": "bot-made", "description": "x", "rules": RULES}),
)
MANDATE = {
    "strategy_id": BuyAndHold.name,
    "allowed_symbols": ["QQQ", "SPY"],
    "max_position_weight": "0.5",
    "max_daily_notional_usd": "1000",
    "max_daily_orders": 2,
    "max_daily_loss_pct": "3",
    "max_drawdown_pct": "10",
    "market_hours_only": True,
    "enabled": True,
}


def seed(run_dir: Path, api: str) -> int:
    expect("refresh", call(api, "POST", "/api/refresh", payload={})[0], 200)
    account_id = call(api, "GET", "/api/accounts")[1]["accounts"][0]["id"]
    status, _ = call(
        api, "POST", "/api/mandates", payload={**MANDATE, "account_id": account_id}
    )
    expect("create mandate", status, 200)

    database = Database(f"sqlite:///{run_dir / 'portfolio.sqlite'}")
    sync_universe(database)
    bars = read_bars_csv(BARS)
    for symbol in sorted({bar.symbol for bar in bars}):
        upsert_daily_bars(
            database, symbol, [bar for bar in bars if bar.symbol == symbol]
        )
    for symbol, start, end in RUNS:
        run_backtest(database, BuyAndHold(symbol), start, end)

    strategies = call(api, "GET", "/api/strategies")[1]["strategies"]
    seeded = next(entry for entry in strategies if entry["id"] == BuyAndHold.name)
    expect("mandates", len(seeded["mandates"]), 1)
    expect("backtest runs", seeded["backtest_run_count"], len(RUNS))
    deny_bots(api)
    return len(RUNS)


def deny_bots(api: str) -> None:
    status, body = call(
        api,
        "POST",
        "/api/bot-tokens",
        payload={"name": "verify-desk-views", "role": "research"},
    )
    expect("create bot token", status, 201)
    try:
        for path in OWNER_ONLY:
            expect(f"bot GET {path}", call(api, "GET", path, body["token"])[0], 403)
        status, _ = call(
            api, "POST", "/api/backtest-runs", body["token"], payload=BACKTEST
        )
        expect("bot POST /api/backtest-runs", status, 403)
        for path, payload in AUTHORING:
            status, _ = call(api, "POST", path, body["token"], payload=payload)
            expect(f"bot POST {path}", status, 403)
    finally:
        call(api, "POST", f"/api/bot-tokens/{body['bot_token']['id']}/revoke")


def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: seed_desk.py RUN_DIR")
    run_dir = Path(sys.argv[1])
    state = json.loads((run_dir / "state.json").read_text())
    if state.get("mode") != "fixture":
        raise SystemExit("Seed desk data on a fixture run, not --paper.")
    runs = seed(run_dir, f"http://127.0.0.1:{state['api_port']}")
    print(
        f"Seeded 1 {BuyAndHold.name} mandate and {runs} backtest runs; "
        f"a bot token got 403 on {len(OWNER_ONLY)} owner-only desk reads "
        "and on POST /api/backtest-runs, /api/strategy-rules/review "
        "and /api/strategies."
    )


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as error:
        print(f"Desk seeding failed: {error}", file=sys.stderr)
        raise SystemExit(1) from None
