import threading
from datetime import UTC, datetime
from typing import Any

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text, update

from alembic import command
from portfolio_mcp.api import create_app
from portfolio_mcp.auth import require_user
from portfolio_mcp.config import (
    AlpacaMarketDataSettings,
    ExecutionSettings,
    ProviderConfigurationError,
)
from portfolio_mcp.database import Database
from portfolio_mcp.execution import FixtureExecutionProvider
from portfolio_mcp.fixtures import FixturePortfolioProvider
from portfolio_mcp.risk_state import RiskLimitsError, replace_risk_limits
from portfolio_mcp.schema import UserRecord
from portfolio_mcp.trading_safety import emergency_stop_active
from portfolio_mcp.trading_settings_store import replace_trading_settings
from portfolio_mcp.users import UserStore

ENABLED = {
    "live_trading_enabled": True,
    "kill_switch_active": False,
    "max_order_shares": "5",
    "max_order_notional_usd": "500",
}


def two_users(tmp_path, **options) -> tuple[TestClient, str, str]:
    url = f"sqlite:///{tmp_path / 'portfolio.db'}"
    app = create_app(
        FixturePortfolioProvider(), database_url=url, fixture_identity=True, **options
    )
    users = UserStore(Database(url))
    owner = users.provision_fixture_user()
    other = users.provision_fixture_user(subject="user-b", legacy_owner=False)
    return TestClient(app), owner, other


def as_user(client: TestClient, user_id: str) -> TestClient:
    client.app.dependency_overrides[require_user] = lambda: user_id  # type: ignore[attr-defined]
    return client


def test_each_user_saves_their_own_controls_with_separate_versions(tmp_path) -> None:
    client, owner, other = two_users(tmp_path)

    saved = as_user(client, owner).put(
        "/api/trading/settings", json={**ENABLED, "version": 0, "pilot_only": False}
    )
    assert saved.status_code == 200
    assert saved.json()["settings"]["version"] == 1

    fresh = as_user(client, other).get("/api/trading/settings").json()["settings"]
    assert fresh["version"] == 0
    assert fresh["live_trading_enabled"] is False
    assert fresh["kill_switch_active"] is True
    assert fresh["pilot_only"] is True
    assert fresh["max_order_shares"] is None
    assert fresh["orders_environment"] == "paper"
    assert (
        as_user(client, other).get("/api/risk/limits").json()["limits"]["version"] == 0
    )

    other_saved = client.put(
        "/api/trading/settings",
        json={**ENABLED, "max_order_shares": "1", "version": 0},
    )
    assert other_saved.status_code == 200
    assert other_saved.json()["settings"]["pilot_only"] is True
    risk = client.put(
        "/api/risk/limits",
        json={
            "max_position_weight": "0.25",
            "max_daily_loss_pct": None,
            "max_drawdown_pct": None,
            "version": 0,
        },
    )
    assert risk.status_code == 200

    mine = as_user(client, owner).get("/api/trading/settings").json()["settings"]
    assert mine["max_order_shares"] == "5"
    assert mine["pilot_only"] is False
    assert mine["version"] == 1
    assert client.get("/api/risk/limits").json()["limits"]["version"] == 0


def test_settings_writes_conflict_per_user_and_keep_pilot_only(tmp_path) -> None:
    client, owner, _ = two_users(tmp_path)
    as_user(client, owner)

    first = client.put("/api/trading/settings", json={**ENABLED, "version": 0})
    stale = client.put("/api/trading/settings", json={**ENABLED, "version": 0})
    assert first.status_code == 200
    assert stale.status_code == 409

    lifted = client.put(
        "/api/trading/settings", json={**ENABLED, "version": 1, "pilot_only": False}
    )
    kept = client.put(
        "/api/trading/settings",
        json={**ENABLED, "kill_switch_active": True, "version": 2},
    )
    assert lifted.json()["settings"]["pilot_only"] is False
    assert kept.json()["settings"]["pilot_only"] is False

    capless = client.put(
        "/api/trading/settings",
        json={**ENABLED, "max_order_notional_usd": None, "version": 3},
    )
    assert capless.status_code == 422


def test_emergency_stop_shows_as_a_separate_block_reason(tmp_path) -> None:
    client, owner, _ = two_users(tmp_path, emergency_stop=lambda: True)
    as_user(client, owner)

    saved = client.put(
        "/api/trading/settings", json={**ENABLED, "version": 0, "pilot_only": False}
    ).json()["settings"]

    assert saved["live_trading_enabled"] is True
    assert saved["emergency_stop_active"] is True
    assert saved["effective_state"] == "Emergency stop active"
    assert [reason["code"] for reason in saved["block_reasons"]] == [
        "emergency_stop_active"
    ]


NOW = datetime(2026, 9, 12, 20, 0, tzinfo=UTC)


def trading_users(tmp_path, stop: dict[str, bool]):
    execution = FixtureExecutionProvider(clock=lambda: NOW)
    client, owner, other = two_users(
        tmp_path,
        emergency_stop=lambda: stop["active"],
        execution_provider=execution,
        clock=lambda: NOW,
    )
    return client, owner, other, execution


def ready_to_trade(client: TestClient, user_id: str, **settings: object) -> None:
    as_user(client, user_id)
    assert client.post("/api/connections/fixture").status_code == 200
    assert client.post("/api/refresh").status_code == 200
    enabled = client.put(
        "/api/accounts/schwab-taxable-demo/connection-settings",
        json={"trade_enabled": True, "version": 0},
    )
    assert enabled.status_code == 200, enabled.text
    saved = client.put(
        "/api/trading/settings",
        json={**ENABLED, "version": 0, "pilot_only": False, **settings},
    )
    assert saved.status_code == 200, saved.text


def draft_order(client: TestClient, quantity: str = "1") -> dict[str, Any]:
    response = client.post(
        "/api/order-drafts",
        json={
            "account_id": "schwab-taxable-demo",
            "instrument_id": "us-etf:VTI",
            "side": "buy",
            "order_type": "limit",
            "quantity": quantity,
            "limit_price": "300.25",
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["draft"]


def confirm(client: TestClient, draft: dict[str, Any]) -> dict[str, Any]:
    response = client.post(
        f"/api/order-drafts/{draft['id']}/confirm",
        json={"expected_fingerprint": draft["fingerprint"], "confirmed": True},
    )
    assert response.status_code == 200, response.text
    return response.json()["order"]


def submissions(execution: FixtureExecutionProvider) -> int:
    return [name for name, _ in execution.invocations].count("submit")


def test_emergency_stop_blocks_an_approved_draft_at_dispatch(tmp_path) -> None:
    stop = {"active": False}
    client, owner, _, execution = trading_users(tmp_path, stop)
    ready_to_trade(client, owner)
    draft = draft_order(client)

    stop["active"] = True
    order = confirm(client, draft)

    assert order["state"] == "REJECTED"
    assert order["result"]["code"] == "emergency_stop_active"
    assert submissions(execution) == 0


def save_restrictive_controls(client: TestClient, user_id: str) -> None:
    as_user(client, user_id)
    saved = client.put(
        "/api/trading/settings",
        json={**ENABLED, "max_order_shares": "1", "version": 0, "pilot_only": True},
    )
    assert saved.status_code == 200, saved.text
    limits = client.put(
        "/api/risk/limits",
        json={
            "max_position_weight": "0.0001",
            "max_daily_loss_pct": "0.01",
            "max_drawdown_pct": "0.01",
            "version": 0,
        },
    )
    assert limits.status_code == 200, limits.text
    killed = client.put(
        "/api/trading/settings",
        json={
            **ENABLED,
            "max_order_shares": "1",
            "kill_switch_active": True,
            "version": 1,
        },
    )
    assert killed.status_code == 200, killed.text


def test_emergency_stop_stops_every_user_but_keeps_reads_and_cancels(
    tmp_path,
) -> None:
    stop = {"active": False}
    client, owner, other, execution = trading_users(tmp_path, stop)
    ready_to_trade(client, owner)
    open_order = confirm(client, draft_order(client))
    owner_draft = draft_order(client)
    assert open_order["state"] == "ACCEPTED"

    stop["active"] = True

    for user_id in (owner, other):
        as_user(client, user_id)
        reasons = client.get("/api/trading/settings").json()["settings"]
        assert "emergency_stop_active" in [r["code"] for r in reasons["block_reasons"]]
        assert client.get("/api/orders").status_code == 200
        assert client.get("/api/overview").status_code == 200
    as_user(client, owner)
    assert confirm(client, owner_draft)["result"]["code"] == "emergency_stop_active"
    assert submissions(execution) == 1

    assert client.post(f"/api/orders/{open_order['id']}/refresh").status_code == 200
    refreshed = client.get(f"/api/orders/{open_order['id']}").json()["order"]
    cancelled = client.post(
        f"/api/orders/{open_order['id']}/cancel/confirm",
        json={
            "expected_version": refreshed["version"],
            "expected_state": refreshed["state"],
            "confirmed": True,
        },
    )
    assert cancelled.status_code == 200, cancelled.text
    assert "cancel" in [name for name, _ in execution.invocations]


def test_one_users_safeguards_never_decide_another_users_orders(tmp_path) -> None:
    stop = {"active": False}
    client, owner, other, execution = trading_users(tmp_path, stop)
    ready_to_trade(client, owner)
    owner_draft = draft_order(client)
    save_restrictive_controls(client, other)

    as_user(client, owner)
    accepted = confirm(client, owner_draft)

    assert accepted["state"] == "ACCEPTED", accepted
    assert submissions(execution) == 1
    assert client.get("/api/risk/limits").json()["limits"]["version"] == 0
    as_user(client, other)
    assert client.get("/api/orders").json()["orders"] == []
    assert client.get(f"/api/orders/{accepted['id']}").status_code == 404


def test_disabled_user_is_stopped_at_dispatch(tmp_path) -> None:
    url = f"sqlite:///{tmp_path / 'portfolio.db'}"
    disable = {"armed": False}

    def stop_check() -> bool:
        if disable["armed"]:
            with Database(url).sessions.begin() as session:
                session.execute(update(UserRecord).values(enabled=False))
        return False

    execution = FixtureExecutionProvider(clock=lambda: NOW)
    client, owner, _ = two_users(
        tmp_path,
        emergency_stop=stop_check,
        execution_provider=execution,
        clock=lambda: NOW,
    )
    ready_to_trade(client, owner)
    draft = draft_order(client)

    disable["armed"] = True
    order = confirm(client, draft)

    assert order["state"] == "REJECTED"
    assert order["result"]["code"] == "user_disabled"
    assert submissions(execution) == 0


def test_first_writes_race_to_a_single_version(tmp_path) -> None:
    _, owner, _ = two_users(tmp_path)
    db = Database(f"sqlite:///{tmp_path / 'portfolio.db'}").for_user(owner)
    barrier = threading.Barrier(2)
    saved: list[bool] = []

    def write() -> None:
        barrier.wait()
        saved.append(
            replace_trading_settings(
                db,
                live_trading_enabled=False,
                kill_switch_active=True,
                max_order_shares=None,
                max_order_notional_usd=None,
                expected_version=0,
                updated_at=NOW,
            )
            is not None
        )

    threads = [threading.Thread(target=write) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(saved) == [False, True]


def test_risk_limits_conflict_per_user(tmp_path) -> None:
    client, owner, other = two_users(tmp_path)
    database = Database(f"sqlite:///{tmp_path / 'portfolio.db'}")
    limits = {
        "max_position_weight": "0.3",
        "max_daily_loss_pct": "2",
        "max_drawdown_pct": None,
    }
    replace_risk_limits(database.for_user(owner), **limits, version=0)

    with pytest.raises(RiskLimitsError):
        replace_risk_limits(database.for_user(owner), **limits, version=0)
    stale = as_user(client, owner).put(
        "/api/risk/limits", json={**limits, "version": 0}
    )
    assert stale.status_code == 409
    replace_risk_limits(database.for_user(other), **limits, version=0)
    assert client.get("/api/risk/limits").json()["limits"]["version"] == 1


def test_hosted_deployments_ignore_live_schwab_execution() -> None:
    for provider in ("schwab", "fixture"):
        hosted = ExecutionSettings.from_environment(
            {
                "VERCEL": "1",
                "EXECUTION_PROVIDER": provider,
                "SCHWAB_EXECUTION_ENABLED": "true",
            }
        )
        assert not hosted.schwab_execution_enabled
        assert not hosted.permits_schwab_execution


@pytest.mark.parametrize(
    ("environment", "stopped"),
    [
        ({}, False),
        ({"PORTFOLIO_EMERGENCY_STOP": "off"}, False),
        ({"PORTFOLIO_EMERGENCY_STOP": "on"}, True),
        ({"PORTFOLIO_EMERGENCY_STOP": "maybe"}, True),
        ({"VERCEL": "1"}, True),
        ({"VERCEL": "1", "PORTFOLIO_EMERGENCY_STOP": " "}, True),
        ({"VERCEL": "1", "PORTFOLIO_EMERGENCY_STOP": "garbage"}, True),
        ({"VERCEL": "1", "PORTFOLIO_EMERGENCY_STOP": "OFF"}, False),
    ],
)
def test_emergency_stop_fails_closed_when_hosted(environment, stopped) -> None:
    assert emergency_stop_active(environment) is stopped


def test_hosted_deployments_refuse_live_alpaca() -> None:
    with pytest.raises(ProviderConfigurationError):
        AlpacaMarketDataSettings.from_environment(
            {
                "VERCEL": "1",
                "ALPACA_API_KEY": "id",
                "ALPACA_SECRET_KEY": "secret",
                "ALPACA_TRADING_BASE_URL": "https://api.alpaca.markets",
                "ALPACA_ALLOW_LIVE": "true",
            }
        )


def _migrate(tmp_path, revision: str) -> tuple[Config, str]:
    url = f"sqlite:///{tmp_path / 'migrate.sqlite'}"
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", url)
    command.upgrade(config, revision)
    return config, url


def _add_user(
    url: str,
    user_id: str,
    *,
    legacy_owner: bool = True,
    enabled: bool = True,
    verified: bool = True,
) -> None:
    with create_engine(url).begin() as connection:
        connection.execute(
            text(
                "INSERT INTO users (id, issuer, subject, enabled, is_legacy_owner, "
                "created_at, verified_at) VALUES (:id, 'https://clerk.example', "
                ":id, :enabled, :owner, '2026-12-14T00:00:00+00:00', :verified)"
            ),
            {
                "id": user_id,
                "enabled": enabled,
                "owner": legacy_owner,
                "verified": "2026-12-14T00:00:00+00:00" if verified else None,
            },
        )


def _seed_singletons(
    url: str, *, owner: bool = True, extra: bool = False, **owner_state: bool
) -> None:
    if owner:
        _add_user(url, "larry", **owner_state)
    with create_engine(url).begin() as connection:
        connection.execute(
            text(
                "INSERT INTO trading_settings VALUES (1, 1, 0, '2', '200.50', "
                "'2026-12-10T15:00:00+00:00', 7, 1)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO risk_limits VALUES (1, '0.2', '3', NULL, "
                "'2026-12-11T15:00:00+00:00', 4)"
            )
        )
        if extra:
            connection.execute(
                text(
                    "INSERT INTO risk_limits VALUES (2, NULL, NULL, NULL, "
                    "'2026-12-11T15:00:00+00:00', 1)"
                )
            )


@pytest.mark.sqlite_only
def test_migration_moves_saved_controls_to_the_desk_owner(tmp_path) -> None:
    config, url = _migrate(tmp_path, "20261214_0030")
    _seed_singletons(url)

    command.upgrade(config, "20261214_0031")

    with create_engine(url).connect() as connection:
        assert connection.execute(text("SELECT * FROM trading_settings")).all() == [
            ("larry", 1, 0, "2", "200.50", "2026-12-10T15:00:00+00:00", 7, 1)
        ]
        assert connection.execute(text("SELECT * FROM risk_limits")).all() == [
            ("larry", "0.2", "3", None, "2026-12-11T15:00:00+00:00", 4)
        ]

    command.downgrade(config, "20261214_0030")

    with create_engine(url).connect() as connection:
        assert connection.execute(text("SELECT * FROM trading_settings")).all() == [
            (1, 1, 0, "2", "200.50", "2026-12-10T15:00:00+00:00", 7, 1)
        ]


@pytest.mark.sqlite_only
@pytest.mark.parametrize(("owner", "extra"), [(True, True), (False, False)])
def test_migration_refuses_unexplained_controls(tmp_path, owner, extra) -> None:
    config, url = _migrate(tmp_path, "20261214_0030")
    _seed_singletons(url, owner=owner, extra=extra)

    with pytest.raises(RuntimeError):
        command.upgrade(config, "20261214_0031")


@pytest.mark.sqlite_only
@pytest.mark.parametrize("owner_state", [{"enabled": False}, {"verified": False}])
def test_migration_needs_an_enabled_signed_in_owner(tmp_path, owner_state) -> None:
    config, url = _migrate(tmp_path, "20261214_0030")
    _seed_singletons(url, **owner_state)

    with pytest.raises(RuntimeError):
        command.upgrade(config, "20261214_0031")


@pytest.mark.sqlite_only
def test_downgrade_refuses_to_drop_other_users_controls(tmp_path) -> None:
    config, url = _migrate(tmp_path, "20261214_0030")
    _seed_singletons(url)
    command.upgrade(config, "20261214_0031")
    _add_user(url, "user-b", legacy_owner=False)
    with create_engine(url).begin() as connection:
        connection.execute(
            text(
                "INSERT INTO risk_limits VALUES ('user-b', NULL, NULL, NULL, "
                "'2026-12-12T15:00:00+00:00', 1)"
            )
        )

    with pytest.raises(RuntimeError):
        command.downgrade(config, "20261214_0030")
