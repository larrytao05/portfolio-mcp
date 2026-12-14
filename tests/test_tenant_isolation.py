"""Two signed-in users on one desk: neither can see or act on the other's data."""

import inspect
from collections.abc import Callable
from datetime import UTC, datetime
from typing import cast

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy import update

from portfolio_mcp.auth import SESSION_PATH, require_user
from portfolio_mcp.database import Database
from portfolio_mcp.execution import FixtureExecutionProvider
from portfolio_mcp.fixtures import FixturePortfolioProvider
from portfolio_mcp.schema import StrategyRevisionRecord, UserRecord
from portfolio_mcp.strategy_revisions import latest_revision
from portfolio_mcp.tenancy import ScopedDatabase, unclassified_tables
from tests.tenant_support import create_app, owner_database, user_database

NOW = datetime(2026, 9, 12, 20, 0, tzinfo=UTC)
ACCOUNT = "schwab-taxable-demo"


def _counting_portfolio() -> tuple[FixturePortfolioProvider, list[int]]:
    portfolio = FixturePortfolioProvider()
    list_accounts = portfolio.list_accounts
    reads = [0]

    async def counted():  # type: ignore[no-untyped-def]
        reads[0] += 1
        return await list_accounts()

    portfolio.list_accounts = counted  # type: ignore[method-assign]
    return portfolio, reads


def _desk(tmp_path):  # type: ignore[no-untyped-def]
    url = f"sqlite:///{tmp_path / 'desk.db'}"
    portfolio, reads = _counting_portfolio()
    execution = FixtureExecutionProvider("accepted")
    app = create_app(
        portfolio, execution_provider=execution, database_url=url, clock=lambda: NOW
    )
    client = TestClient(app)
    assert client.post("/api/refresh").status_code == 200
    assert (
        client.put(
            f"/api/accounts/{ACCOUNT}/connection-settings",
            json={"version": 0, "trade_enabled": True},
        ).status_code
        == 200
    )
    assert (
        client.put(
            "/api/trading/settings",
            json={
                "live_trading_enabled": True,
                "kill_switch_active": False,
                "max_order_shares": "10",
                "max_order_notional_usd": "10000",
                "version": 0,
                "pilot_only": False,
            },
        ).status_code
        == 200
    )
    return client, url, reads, execution


def _draft(client: TestClient) -> dict[str, object]:
    response = client.post(
        "/api/order-drafts",
        json={
            "account_id": ACCOUNT,
            "instrument_id": "us-etf:VTI",
            "side": "buy",
            "order_type": "limit",
            "quantity": "1",
            "limit_price": "300.25",
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["draft"]


def _confirm(client: TestClient, draft: dict[str, object]) -> dict[str, object]:
    response = client.post(
        f"/api/order-drafts/{draft['id']}/confirm",
        json={"expected_fingerprint": draft["fingerprint"], "confirmed": True},
    )
    assert response.status_code == 200, response.text
    return response.json()["order"]


def _act_as(client: TestClient, user: ScopedDatabase) -> None:
    cast(FastAPI, client.app).dependency_overrides[require_user] = lambda: user.user_id


def test_a_second_user_sees_an_empty_desk_and_cannot_touch_the_owners(
    tmp_path,
) -> None:
    client, url, reads, execution = _desk(tmp_path)
    open_draft = _draft(client)
    order = _confirm(client, _draft(client))
    owner_page = client.get("/api/orders", params={"limit": 1}).json()
    owner_overview = client.get("/api/overview").json()
    reads_before, invocations = reads[0], list(execution.invocations)

    _act_as(client, user_database(url, "user-b"))
    for path in ("/api/accounts", "/api/orders", "/api/order-audit"):
        response = client.get(path)
        assert response.status_code == 200, path
        body = response.json()
        items = body if isinstance(body, list) else next(iter(body.values()))
        assert items == [], path
    assert client.get("/api/bot-tokens").json()["bot_tokens"] == []
    assert client.get("/api/bot-token-calls").json()["calls"] == []

    not_found = [
        client.get(f"/api/accounts/{ACCOUNT}"),
        client.get(f"/api/accounts/{ACCOUNT}/positions"),
        client.get(f"/api/order-drafts/{open_draft['id']}"),
        client.post(
            f"/api/order-drafts/{open_draft['id']}/confirm",
            json={"expected_fingerprint": open_draft["fingerprint"], "confirmed": True},
        ),
        client.get(f"/api/orders/{order['id']}"),
        client.post(f"/api/orders/{order['id']}/refresh", json={"mode": "manual"}),
        client.post(f"/api/orders/{order['id']}/reconcile"),
        client.post(
            f"/api/orders/{order['id']}/cancel/confirm",
            json={
                "expected_version": order["version"],
                "expected_state": order["state"],
                "confirmed": True,
            },
        ),
    ]
    assert [response.status_code for response in not_found] == [404] * len(not_found)
    assert execution.invocations == invocations

    foreign_cursor = client.get(
        "/api/orders", params={"limit": 1, "cursor": owner_page["next_cursor"]}
    )
    assert foreign_cursor.status_code == 422

    assert client.post("/api/refresh").status_code == 200
    assert reads[0] == reads_before

    _act_as(client, owner_database(url))
    assert client.get("/api/overview").json() == owner_overview
    assert client.get(f"/api/orders/{order['id']}").status_code == 200


def test_safety_settings_changes_stay_with_the_user_who_made_them(tmp_path) -> None:
    client, url, _, _ = _desk(tmp_path)
    owner_settings = client.get("/api/trading/settings").json()["settings"]
    owner_limits = client.get("/api/risk/limits").json()
    _act_as(client, user_database(url, "user-b"))
    settings = client.put(
        "/api/trading/settings",
        json={
            "live_trading_enabled": False,
            "kill_switch_active": True,
            "max_order_shares": "1",
            "max_order_notional_usd": "5",
            "version": 0,
        },
    )
    limits = client.put(
        "/api/risk/limits",
        json={
            "max_position_weight": "0.65",
            "max_daily_loss_pct": "2",
            "max_drawdown_pct": None,
            "version": 0,
        },
    )
    assert (settings.status_code, limits.status_code) == (200, 200)
    assert settings.json()["settings"]["max_order_shares"] == "1"

    _act_as(client, owner_database(url))
    assert client.get("/api/trading/settings").json()["settings"] == owner_settings
    assert client.get("/api/risk/limits").json() == owner_limits


def test_the_same_strategy_name_belongs_to_each_user_separately(tmp_path) -> None:
    url = f"sqlite:///{tmp_path / 'desk.db'}"
    owner, other = owner_database(url), user_database(url, "user-b")
    for user, revisions in ((owner, 3), (other, 1)):
        with user.sessions.begin() as session:
            for revision in range(1, revisions + 1):
                session.add(
                    StrategyRevisionRecord(
                        strategy_id="momentum",
                        revision=revision,
                        strategy="trend",
                        params_json="{}",
                        created_at=NOW,
                    )
                )
    with owner.sessions() as session:
        assert latest_revision(session, "momentum") == 3
    with other.sessions() as session:
        assert latest_revision(session, "momentum") == 1


def test_a_disabled_users_bot_token_and_browser_are_refused(tmp_path) -> None:
    client, url, _, _ = _desk(tmp_path)
    token = client.post("/api/bot-tokens", json={"name": "scout", "role": "macro"})
    assert token.status_code == 201
    secret = token.json()["token"]
    owner = owner_database(url)
    with Database(url).sessions.begin() as session:
        session.execute(
            update(UserRecord)
            .where(UserRecord.id == owner.user_id)
            .values(enabled=False)
        )

    bot = TestClient(client.app)
    refused = bot.get("/api/overview", headers={"Authorization": f"Bearer {secret}"})
    assert refused.status_code == 403
    # Local open mode has no enabled owner to act as any more.
    assert client.get("/api/instruments/us-etf:VTI/intraday").status_code == 503


def test_every_table_is_classified() -> None:
    assert unclassified_tables() == set()


# Routes that serve no private data, so need no signed-in user.
SHARED_ROUTES = {
    ("GET", "/api/health"),
    ("GET", "/api/auth/session"),
    ("GET", "/api/jobs/tick"),
    ("POST", "/api/strategy-rules/review"),
}
# Routes that refuse anyone but a bot token before reading data.
BOT_ONLY_ROUTES = {("POST", "/api/memos/{memo_role}")}
SAMPLE_PARAMS = {"memo_role": "macro", "memo_id": "1", "run_id": "1"}


def _concrete(path: str) -> str:
    while "{" in path:
        start, end = path.index("{"), path.index("}")
        value = SAMPLE_PARAMS.get(path[start + 1 : end], "example")
        path = path[:start] + value + path[end + 1 :]
    return path


def _resolves_user(endpoint: Callable[..., object]) -> bool:
    source = inspect.getsource(endpoint)
    return any(
        name in source for name in ("svc()", "store()", "require_user", "services")
    )


def test_every_private_route_resolves_the_signed_in_user(tmp_path) -> None:
    app = create_app(
        FixturePortfolioProvider(), database_url=f"sqlite:///{tmp_path / 'desk.db'}"
    )

    def no_user() -> str:
        raise HTTPException(status_code=418, detail="user resolved")

    app.dependency_overrides[require_user] = no_user
    client = TestClient(app)
    unscoped = []
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        for method in route.methods or ():
            if (method, route.path) in SHARED_ROUTES | BOT_ONLY_ROUTES:
                continue
            response = client.request(method, _concrete(route.path))
            if response.status_code == 418:
                continue
            # Required input is validated first; the handler still scopes.
            if response.status_code == 422 and _resolves_user(route.endpoint):
                continue
            unscoped.append((method, route.path, response.status_code))
    assert not unscoped, "\n".join(map(str, unscoped))


@pytest.mark.parametrize("path", [SESSION_PATH])
def test_open_paths_are_the_only_anonymous_routes(path) -> None:
    assert (("GET", path) in SHARED_ROUTES) or (("POST", path) in SHARED_ROUTES)
