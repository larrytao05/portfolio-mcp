import copy
import json
from datetime import date
from decimal import Decimal

import pytest

from portfolio_mcp import bot_tokens
from portfolio_mcp.backtest import (
    BacktestError,
    MovingAverageTrend,
    RulesStrategy,
    decide,
    list_backtest_runs,
    simulate,
)
from portfolio_mcp.backtest.rules import describe, parse_rules
from portfolio_mcp.desk_jobs import DeskJobStore
from portfolio_mcp.price_store import read_bars_csv, sync_universe, upsert_daily_bars
from portfolio_mcp.schema import StrategyRevisionRecord
from portfolio_mcp.strategy_revisions import latest_revision
from tests.test_backtest import FIXTURE, bars
from tests.test_mandates import OWNER, build

PRICE = {"indicator": "price"}


def average(days):
    return {"indicator": "moving_average", "days": days}


def rules(**changes):
    base = {
        "version": 1,
        "universe": ["SPY", "TLT"],
        "entry": [{"left": PRICE, "op": "above", "right": average(20)}],
        "exit": [],
        "rank": None,
        "weight": {"kind": "equal_slots"},
        "rebalance": "monthly",
    }
    return {**base, **changes}


def strategy(**changes):
    return RulesStrategy(json.dumps(rules(**changes)))


def fixture_bars(*symbols):
    frozen = read_bars_csv(FIXTURE)
    return {
        symbol: [bar for bar in frozen if bar.symbol == symbol] for symbol in symbols
    }


def load_fixture(ctx, *symbols):
    sync_universe(ctx.database)
    for symbol, series in fixture_bars(*symbols).items():
        upsert_daily_bars(ctx.database, symbol, series)


def save(client, **changes):
    body = {"id": "my-trend", "description": "Hold what is trending.", "rules": rules()}
    return client.post("/api/strategies", json={**body, **changes}, headers=OWNER)


def backtest(client, **changes):
    body = {
        "strategy": "my-trend",
        "params": {},
        "start_date": "2023-01-01",
        "end_date": "2024-12-31",
        "initial_cash": "100000",
        "fee_bps": "1",
        "slippage_bps": "5",
    }
    return client.post("/api/backtest-runs", json={**body, **changes}, headers=OWNER)


def test_rules_match_the_shipped_trend_strategy_on_the_frozen_fixture():
    data = fixture_bars("SPY", "TLT")
    start = date(2023, 6, 1)
    authored = simulate(
        strategy(entry=[{"left": PRICE, "op": "above", "right": average(50)}]),
        data,
        Decimal(100_000),
        start=start,
    )
    shipped = simulate(
        MovingAverageTrend("SPY,TLT", "50"), data, Decimal(100_000), start=start
    )
    assert authored.trades and authored.trades == shipped.trades
    assert authored.decisions == shipped.decisions
    assert authored.metrics == shipped.metrics


def test_a_failed_condition_is_an_explicit_zero_not_a_missing_symbol():
    flat, up, down = (10, 10), (12, 12), (8, 8)
    data = {
        "SPY": bars("SPY", [flat] * 20 + [up, up, down, down]),
        "TLT": bars("TLT", [flat] * 24),
    }
    result = simulate(strategy(), data, Decimal(1000), start=data["SPY"][19].bar_date)
    assert [targets for _, targets in result.decisions] == [
        {"SPY": Decimal(0), "TLT": Decimal(0)},
        {"SPY": Decimal("0.5"), "TLT": Decimal(0)},
        None,
        {"SPY": Decimal(0), "TLT": Decimal(0)},
    ]
    assert [(trade.symbol, trade.side) for trade in result.trades] == [
        ("SPY", "buy"),
        ("SPY", "sell"),
    ]


def test_a_cross_buys_once_and_a_sell_condition_exits_to_cash():
    closes = [10] * 5 + [12, 12, 12, 9, 9, 12, 12]
    data = {"SPY": bars("SPY", [(close, close) for close in closes])}
    built = strategy(
        universe=["SPY"],
        entry=[{"left": PRICE, "op": "crosses_above", "right": average(5)}],
        exit=[{"left": PRICE, "op": "below", "right": {"value": "9.5"}}],
        rebalance="on_change",
    )
    result = simulate(built, data, Decimal(1000), start=data["SPY"][4].bar_date)
    one, zero = {"SPY": Decimal(1)}, {"SPY": Decimal(0)}
    # Held from the cross until the sell condition, then bought on the next cross.
    assert [targets for _, targets in result.decisions] == [
        zero,
        one,
        None,
        None,
        zero,
        None,
        one,
    ]
    # A fresh view of the same history decides the same: nothing is remembered
    # that the bars do not imply.
    again = simulate(
        RulesStrategy(built.params["rules"]),
        data,
        Decimal(1000),
        start=data["SPY"][4].bar_date,
    )
    assert again.decisions == result.decisions


def test_top_n_holds_the_best_scores_and_zeroes_the_rest():
    data = {
        "SPY": bars("SPY", [(10, 10), (10, 11), (11, 12), (12, 12), (12, 12)]),
        "TLT": bars("TLT", [(10, 10), (10, 13), (13, 13), (13, 13), (13, 13)]),
        "GLD": bars("GLD", [(10, 10), (10, 9), (9, 9), (9, 20), (20, 20)]),
    }
    built = strategy(
        universe=["SPY", "TLT", "GLD"],
        entry=[],
        rank={"by": {"indicator": "momentum", "days": 1}, "order": "highest", "top": 1},
        weight={"kind": "fixed", "percent": "40"},
        rebalance="on_change",
    )
    result = simulate(built, data, Decimal(1000), start=data["SPY"][1].bar_date)
    held = [
        [symbol for symbol, weight in targets.items() if weight] if targets else None
        for _, targets in result.decisions
    ]
    assert held == [["TLT"], ["SPY"], ["GLD"]]
    assert result.decisions[0][1] == {
        "SPY": Decimal(0),
        "TLT": Decimal("0.4"),
        "GLD": Decimal(0),
    }


def test_volatility_and_price_versus_average_are_measured_in_percent():
    data = {"SPY": bars("SPY", [(100, 100), (100, 110), (110, 99), (99, 99)])}
    quiet = strategy(
        universe=["SPY"],
        entry=[
            {
                "left": {"indicator": "volatility", "days": 2},
                "op": "below",
                "right": {"value": "10"},
            }
        ],
        rebalance="daily",
    )
    # The last two daily returns decided on are +10% and -10%: far above 10% a year.
    assert simulate(quiet, data, Decimal(1000)).decisions[-1][1] == {"SPY": Decimal(0)}
    stretched = strategy(
        universe=["SPY"],
        entry=[
            {
                "left": {"indicator": "price_vs_average", "days": 2},
                "op": "above",
                "right": {"value": "4.7"},
            }
        ],
        rebalance="daily",
    )
    # 110 against a 2-day average of 105 is 4.76% above it.
    assert [
        targets["SPY"]
        for _, targets in simulate(stretched, data, Decimal(1000)).decisions
        if targets
    ] == [Decimal(0), Decimal(1), Decimal(0)]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"version": 2}, "version must be 1"),
        ({"universe": []}, "Choose 1 to 20 symbols"),
        ({"universe": ["SPY", "SPY"]}, "must not repeat"),
        ({"universe": ["SPY", "NOPE"]}, "Not in the universe: NOPE"),
        ({"code": "import os"}, "fields outside the menu: code"),
        ({"entry": [{"left": PRICE, "op": "eval", "right": average(20)}]}, "one of"),
        (
            {
                "entry": [
                    {
                        "left": {"indicator": "rsi", "days": 5},
                        "op": "above",
                        "right": PRICE,
                    }
                ]
            },
            "one of",
        ),
        (
            {"entry": [{"left": PRICE, "op": "above", "right": average(251)}]},
            "from 2 to 250",
        ),
        (
            {"entry": [{"left": PRICE, "op": "above", "right": average(True)}]},
            "from 2 to 250",
        ),
        (
            {"entry": [{"left": PRICE, "op": "above", "right": {"value": 5}}]},
            "written as text",
        ),
        (
            {"entry": [{"left": PRICE, "op": "above", "right": {"value": "NaN"}}]},
            "must be a number",
        ),
        (
            {"entry": [{"left": {"value": "1"}, "op": "above", "right": PRICE}]},
            "must be an indicator",
        ),
        ({"entry": [{"left": PRICE, "op": "above", "right": PRICE}]}, "with itself"),
        (
            {"entry": [{"left": PRICE, "op": "crosses_above", "right": average(20)}]},
            "needs at least one sell condition",
        ),
        ({"entry": [rules()["entry"][0]] * 2}, "repeats a condition"),
        ({"rank": {"by": PRICE, "order": "highest", "top": 3}}, "from 1 to 2"),
        ({"rank": {"by": {"value": "1"}, "order": "highest", "top": 1}}, "indicator"),
        ({"weight": {"kind": "fixed", "percent": "60"}}, "more than 100%"),
        ({"weight": {"kind": "fixed", "percent": "0"}}, "from 0.01 to 100"),
        ({"weight": {"kind": "equal_slots", "percent": "10"}}, "Only fixed weights"),
        ({"weight": {"kind": "leveraged"}}, "one of"),
        ({"rebalance": "hourly"}, "one of"),
    ],
)
def test_anything_outside_the_menu_is_refused(change, message):
    with pytest.raises(BacktestError, match=message):
        parse_rules(rules(**change))


def test_rules_are_normalized_and_read_back_exactly():
    parsed = parse_rules(
        rules(
            entry=[{"left": PRICE, "op": "above", "right": {"value": "010.50"}}],
            rank={
                "by": {"indicator": "momentum", "days": 60},
                "order": "highest",
                "top": 1,
            },
        )
    )
    assert parsed.entry[0].right.to_dict() == {"value": "10.5"}
    assert parse_rules(parsed.to_dict()) == parsed
    assert describe(parsed) == [
        "Universe: SPY, TLT.",
        "Hold a symbol only while all of these are true: its price is above 10.5. "
        "Otherwise its weight is 0 and the money stays in cash.",
        "Of the symbols that qualify, hold only the top 1 by highest 60-day return "
        "(%); the others get weight 0.",
        "Each symbol held gets 1/1 of the portfolio; unused shares stay in cash.",
        "It trades on its first decision, when the symbols held change and after "
        "the first close of each month. Decisions use adjusted closes after the "
        "close and fill at the next open. A measure without enough history counts "
        "as not true.",
    ]


def test_each_save_is_a_new_revision_and_old_ones_never_change(tmp_path):
    ctx, client = build(tmp_path, owner_token="owner-test-token")

    first = save(client).json()
    assert (first["id"], first["revision"]) == ("my-trend", 1)
    assert save(client).json()["detail"] == "Nothing changed since revision 1"
    changed = copy.deepcopy(rules())
    changed["entry"][0]["right"]["days"] = 50
    second = save(client, rules=changed, description="  Slower average.  ").json()
    assert (second["revision"], second["description"]) == (2, "Slower average.")
    # The same rules under a new description are still a revision of their own.
    assert save(client, rules=changed, description="Reworded.").json()["revision"] == 3

    listed = client.get("/api/strategies", headers=OWNER).json()
    entry = next(item for item in listed["strategies"] if item["id"] == "my-trend")
    assert (entry["authored"], entry["shipped"]) == (True, False)
    assert entry["description"] == "Reworded."
    assert [item["revision"] for item in entry["revisions"]] == [3, 2, 1]
    assert entry["revisions"][2] == {key: first[key] for key in entry["revisions"][2]}
    assert entry["revisions"][2]["rules"]["entry"][0]["right"]["days"] == 20
    assert "moving_average" in [
        item["name"] for item in listed["rule_menu"]["indicators"]
    ]
    with ctx.database.sessions() as session:
        stored = session.get_one(
            StrategyRevisionRecord, (ctx.database.user_id, "my-trend", 1)
        )
        assert stored.description == "Hold what is trending."


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"id": "buy_and_hold"}, "belongs to a built-in strategy"),
        ({"id": "rules"}, "belongs to a built-in strategy"),
        ({"id": "no spaces"}, "Name must be"),
        ({"description": "   "}, "Description must be 1 to 2000"),
        ({"description": "x" * 2001}, "Description must be 1 to 2000"),
        ({"rules": rules(universe=["NOPE"])}, "Not in the universe: NOPE"),
    ],
)
def test_a_bad_save_is_refused_and_stores_nothing(tmp_path, change, message):
    ctx, client = build(tmp_path, owner_token="owner-test-token")
    response = save(client, **change)
    assert response.status_code == 422
    assert message in response.json()["detail"]
    with ctx.database.sessions() as session:
        assert session.query(StrategyRevisionRecord).count() == 0


def test_review_reads_rules_back_without_saving(tmp_path):
    ctx, client = build(tmp_path, owner_token="owner-test-token")
    reviewed = client.post(
        "/api/strategy-rules/review", json={"rules": rules()}, headers=OWNER
    ).json()
    assert reviewed["rules"] == rules()
    assert reviewed["rules_text"][0] == "Universe: SPY, TLT."
    refused = client.post(
        "/api/strategy-rules/review",
        json={"rules": rules(rebalance="hourly")},
        headers=OWNER,
    )
    assert refused.status_code == 422
    with ctx.database.sessions() as session:
        assert session.query(StrategyRevisionRecord).count() == 0


def test_an_authored_revision_backtests_through_the_same_path(tmp_path):
    ctx, client = build(tmp_path, owner_token="owner-test-token")
    load_fixture(ctx, "SPY", "TLT")
    save(client)
    slower = copy.deepcopy(rules())
    slower["entry"][0]["right"]["days"] = 50
    save(client, rules=slower)

    latest = backtest(client).json()["run"]
    assert (latest["strategy_id"], latest["strategy_revision"]) == ("my-trend", 2)
    assert (latest["strategy"], latest["trial_number"]) == ("rules", 1)
    assert json.loads(latest["params"]["rules"]) == slower
    assert latest["trade_count"] > 0
    shipped = client.post(
        "/api/backtest-runs",
        json={
            "strategy": "moving_average_trend",
            "params": {"symbols_csv": "SPY,TLT", "lookback_days": "50"},
            "start_date": "2023-01-01",
            "end_date": "2024-12-31",
            "initial_cash": "100000",
            "fee_bps": "1",
            "slippage_bps": "5",
        },
        headers=OWNER,
    ).json()["run"]
    assert latest["metrics"] == shipped["metrics"]

    older = backtest(client, revision=1).json()["run"]
    assert (older["strategy_revision"], older["trial_number"]) == (1, 2)
    assert json.loads(older["params"]["rules"]) == rules()

    for change, message in [
        ({"revision": 9}, "That saved revision does not exist"),
        ({"params": {"rules": "{}"}}, "runs its saved rules only"),
        ({"end_date": "2025-01-02"}, "held out"),
        ({"strategy": "rules", "params": {"rules": json.dumps(rules())}}, "Unknown"),
        (
            {
                "strategy": "moving_average_trend",
                "revision": 1,
                "params": {"symbols_csv": "SPY", "lookback_days": "50"},
            },
            "does not exist",
        ),
    ]:
        refused = backtest(client, **change)
        assert refused.status_code == 422, change
        assert message in refused.json()["detail"]
    assert len(list_backtest_runs(ctx.database, "my-trend")) == 2


def test_a_schedule_runs_saved_rules_through_the_rules_engine(tmp_path):
    ctx, client = build(tmp_path, owner_token="owner-test-token")
    save(client)
    canonical = RulesStrategy(json.dumps(rules())).params["rules"]
    response = client.put(
        "/api/strategy-schedules/my-trend",
        json={
            "strategy": "rules",
            "params": {"rules": canonical},
            "run_at": "09:45",
            "active": False,
        },
        headers=OWNER,
    )
    assert response.status_code == 200, response.text
    schedule = DeskJobStore(ctx.database, {"rules": RulesStrategy}).schedules()[0]
    built = DeskJobStore(ctx.database, {"rules": RulesStrategy}).build(schedule)
    assert built.symbols == ("SPY", "TLT")
    # The schedule points at the saved revision instead of minting another.
    assert schedule.revision == 1


def test_a_schedule_cannot_hide_or_mint_authored_revisions(tmp_path):
    ctx, client = build(tmp_path, owner_token="owner-test-token")
    save(client)
    unsaved = RulesStrategy(json.dumps(rules(rebalance="daily"))).params["rules"]
    for body in (
        {"strategy": "buy_and_hold", "params": {"symbol": "SPY"}},
        {"strategy": "rules", "params": {"rules": unsaved}},
    ):
        response = client.put(
            "/api/strategy-schedules/my-trend",
            json={**body, "run_at": "09:45", "active": False},
            headers=OWNER,
        )
        assert response.status_code == 422, response.text
    listed = client.get("/api/strategies", headers=OWNER).json()["strategies"]
    mine = next(item for item in listed if item["id"] == "my-trend")
    assert [saved["revision"] for saved in mine["revisions"]] == [1]


def test_a_schedule_keeps_its_revision_until_its_rules_change(tmp_path):
    ctx, client = build(tmp_path, owner_token="owner-test-token")
    store = DeskJobStore(ctx.database, {"rules": RulesStrategy})

    def schedule(run_at, saved_rules):
        canonical = RulesStrategy(json.dumps(saved_rules)).params["rules"]
        response = client.put(
            "/api/strategy-schedules/my-trend",
            json={
                "strategy": "rules",
                "params": {"rules": canonical},
                "run_at": run_at,
                "active": False,
            },
            headers=OWNER,
        )
        assert response.status_code == 200, response.text
        return store.schedules()[0].revision

    save(client)
    assert schedule("09:45", rules()) == 1
    assert save(client, description="Reworded.").json()["revision"] == 2
    # Only the time changed: the mandate's approved revision still runs.
    assert schedule("10:15", rules()) == 1
    # Nor does the same rules text written another way.
    spaced = json.dumps(rules(), indent=2)
    response = client.put(
        "/api/strategy-schedules/my-trend",
        json={
            "strategy": "rules",
            "params": {"rules": spaced},
            "run_at": "10:30",
            "active": False,
        },
        headers=OWNER,
    )
    assert response.status_code == 200, response.text
    assert store.schedules()[0].revision == 1
    daily = rules(rebalance="daily")
    assert save(client, rules=daily).json()["revision"] == 3
    assert schedule("10:15", daily) == 3
    # Restoring earlier rules is a new revision, and scheduling them pins it.
    assert save(client).json()["revision"] == 4
    assert schedule("10:15", rules()) == 4
    with ctx.database.sessions() as session:
        assert latest_revision(session, "my-trend") == 4


def test_a_new_strategy_cannot_append_to_an_existing_name(tmp_path):
    _, client = build(tmp_path, owner_token="owner-test-token")
    assert save(client, revision=1).status_code == 200
    again = save(client, revision=1, rules=rules(rebalance="daily"))
    assert again.status_code == 422
    assert "already a saved strategy" in again.json()["detail"]
    stale = save(client, revision=3, rules=rules(rebalance="daily"))
    assert stale.status_code == 422
    assert save(client, revision=2, rules=rules(rebalance="daily")).status_code == 200


def test_equal_shares_never_add_up_to_more_than_everything():
    from portfolio_mcp.backtest.rules import _equal_share

    for parts in range(1, 21):
        assert _equal_share(parts) * parts <= 1
    assert _equal_share(2) == Decimal("0.5")


def test_histories_over_different_sessions_are_refused():
    bars = fixture_bars("SPY", "TLT")
    count = len(bars["SPY"])
    shifted = {"SPY": bars["SPY"][1:], "TLT": bars["TLT"][: count - 1]}
    with pytest.raises(BacktestError, match="different sessions"):
        decide(strategy(), shifted, count - 1)


def test_bot_tokens_cannot_review_save_or_backtest_rules(tmp_path):
    ctx, client = build(tmp_path, owner_token="owner-test-token")
    calls = [
        ("/api/strategy-rules/review", {"rules": rules()}),
        ("/api/strategies", {"id": "bot-made", "description": "x", "rules": rules()}),
    ]
    for role in bot_tokens.ROLE_SCOPES:
        token = client.post(
            "/api/bot-tokens", json={"name": f"{role}-bot", "role": role}, headers=OWNER
        ).json()["token"]
        for path, body in calls:
            response = client.post(
                path, json=body, headers={"Authorization": f"Bearer {token}"}
            )
            assert response.status_code == 403, f"{role} {path}"
    for path, body in calls:
        assert client.post(path, json=body).status_code == 401
    with ctx.database.sessions() as session:
        assert session.query(StrategyRevisionRecord).count() == 0
