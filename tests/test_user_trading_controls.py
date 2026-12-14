from datetime import UTC, datetime

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from alembic import command
from portfolio_mcp.api import create_app
from portfolio_mcp.auth import require_user
from portfolio_mcp.config import AlpacaMarketDataSettings, ProviderConfigurationError
from portfolio_mcp.database import Database
from portfolio_mcp.execution import FixtureExecutionProvider
from portfolio_mcp.fixtures import FixturePortfolioProvider
from portfolio_mcp.trading_safety import emergency_stop_active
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


def test_emergency_stop_blocks_an_approved_draft_at_dispatch(tmp_path) -> None:
    now = datetime(2026, 9, 12, 20, 0, tzinfo=UTC)
    stop = {"active": False}
    execution = FixtureExecutionProvider(clock=lambda: now)
    client, owner, _ = two_users(
        tmp_path,
        emergency_stop=lambda: stop["active"],
        execution_provider=execution,
        clock=lambda: now,
    )
    as_user(client, owner)
    assert client.post("/api/connections/fixture").status_code == 200
    assert client.post("/api/refresh").status_code == 200
    assert (
        client.put(
            "/api/accounts/schwab-taxable-demo/connection-settings",
            json={"trade_enabled": True, "version": 0},
        ).status_code
        == 200
    )
    assert (
        client.put(
            "/api/trading/settings",
            json={**ENABLED, "version": 0, "pilot_only": False},
        ).status_code
        == 200
    )
    draft = client.post(
        "/api/order-drafts",
        json={
            "account_id": "schwab-taxable-demo",
            "instrument_id": "us-etf:VTI",
            "side": "buy",
            "order_type": "limit",
            "quantity": "1",
            "limit_price": "300.25",
        },
    ).json()["draft"]

    stop["active"] = True
    response = client.post(
        f"/api/order-drafts/{draft['id']}/confirm",
        json={"expected_fingerprint": draft["fingerprint"], "confirmed": True},
    )

    assert response.status_code == 200
    order = response.json()["order"]
    assert order["state"] == "REJECTED"
    assert order["result"]["code"] == "emergency_stop_active"
    assert "submit" not in [name for name, _ in execution.invocations]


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
                "ALPACA_API_KEY_ID": "id",
                "ALPACA_API_SECRET_KEY": "secret",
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


def _seed_singletons(url: str, *, owner: bool = True, extra: bool = False) -> None:
    with create_engine(url).begin() as connection:
        if owner:
            connection.execute(
                text(
                    "INSERT INTO users (id, issuer, subject, enabled, "
                    "is_legacy_owner, created_at, verified_at) VALUES ('larry', "
                    "'https://clerk.example', 'user_1', 1, 1, "
                    "'2026-12-14T00:00:00+00:00', '2026-12-14T00:00:00+00:00')"
                )
            )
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
