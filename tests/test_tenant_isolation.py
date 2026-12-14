"""Two signed-in users on one desk: neither can see or act on the other's data."""

import inspect
import os
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import cast

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from portfolio_mcp.auth import SESSION_PATH, require_user
from portfolio_mcp.database import Database
from portfolio_mcp.execution import FixtureExecutionProvider
from portfolio_mcp.fixtures import FixturePortfolioProvider
from portfolio_mcp.mcp_authorization import (
    McpAuthorizationError,
    McpAuthorizationService,
)
from portfolio_mcp.portfolio_store import save_failed_refresh
from portfolio_mcp.schema import (
    AccountRecord,
    DeskJobRunRecord,
    PilotScheduleRecord,
    RefreshRunRecord,
    StrategyMandateRecord,
    StrategyRevisionRecord,
    UserRecord,
)
from portfolio_mcp.schwab_mapping_store import (
    AccountNotFoundError,
    get_schwab_account_mapping_by_hash,
    save_schwab_account_mapping,
)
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


def _seed_desk(user: ScopedDatabase, account_id: str) -> str:
    mandate_id = str(uuid.uuid4())
    with user.sessions.begin() as session:
        session.add(
            AccountRecord(
                id=account_id,
                provider="schwab",
                label=f"Desk {account_id}",
                account_type="Brokerage",
                currency="USD",
                refreshed_at=NOW,
                is_stale=False,
            )
        )
        session.add(
            StrategyRevisionRecord(
                strategy_id="momentum",
                revision=1,
                strategy="trend",
                params_json="{}",
                created_at=NOW,
            )
        )
        session.add(
            StrategyMandateRecord(
                id=mandate_id,
                strategy_id="momentum",
                strategy_revision=1,
                account_id=account_id,
                environment="paper",
                allowed_symbols_json='["VTI"]',
                max_position_weight=Decimal("0.5"),
                max_daily_notional_usd=Decimal("1000"),
                max_daily_orders=1,
                max_daily_loss_pct=Decimal("2"),
                max_drawdown_pct=Decimal("10"),
                market_hours_only=True,
                enabled=True,
                created_at=NOW,
                updated_at=NOW,
                version=1,
            )
        )
        session.add(
            PilotScheduleRecord(
                strategy_id="momentum",
                strategy_revision=1,
                mandate_id=mandate_id,
                trading_date=NOW.date(),
                approved_at=NOW,
            )
        )
        session.add(
            DeskJobRunRecord(
                trading_date=NOW.date(),
                job="close",
                key="momentum",
                scheduled_for=NOW,
                started_at=NOW,
                status="running",
                detail_json="{}",
            )
        )
    return mandate_id


def _matrix(tmp_path):  # type: ignore[no-untyped-def]
    client, url, _, _ = _desk(tmp_path)
    owner, other = owner_database(url), user_database(url, "user-b")
    empty = user_database(url, "user-c")
    mandates = {
        "a": _seed_desk(owner, "a-schwab"),
        "b": _seed_desk(other, "b-schwab"),
    }
    return client, url, (owner, other, empty), mandates


def _ids(client: TestClient, path: str, key: str) -> list[object]:
    response = client.get(path, params={"trading_date": NOW.date().isoformat()})
    assert response.status_code == 200, path
    return [item.get("id", item.get("strategy_id")) for item in response.json()[key]]


def test_the_database_under_test_is_the_one_ci_asked_for(tmp_path) -> None:
    expected = (
        "postgresql" if os.environ.get("PORTFOLIO_TEST_POSTGRES_URL") else "sqlite"
    )
    db = owner_database(f"sqlite:///{tmp_path / 'desk.db'}")
    assert db.engine.dialect.name == expected


def test_desk_resources_belong_to_each_user_and_an_empty_user_sees_none(
    tmp_path,
) -> None:
    client, _, (owner, other, empty), mandates = _matrix(tmp_path)
    resources = (
        ("/api/mandates", "mandates"),
        ("/api/pilot-schedules", "pilot_schedules"),
        ("/api/jobs/runs", "runs"),
        ("/api/jobs/alerts", "alerts"),
        ("/api/backtest-runs", "runs"),
        ("/api/memos", "memos"),
        ("/api/bot-tokens", "bot_tokens"),
        ("/api/bot-token-calls", "calls"),
        ("/api/schwab/mapping", "mappings"),
        ("/api/accounts", "accounts"),
    )
    _act_as(client, empty)
    for path, key in resources:
        assert _ids(client, path, key) == [], path

    _act_as(client, other)
    assert _ids(client, "/api/mandates", "mandates") == [mandates["b"]]
    assert _ids(client, "/api/pilot-schedules", "pilot_schedules") == ["momentum"]
    assert len(_ids(client, "/api/jobs/runs", "runs")) == 1
    assert client.get(f"/api/mandates/{mandates['a']}").status_code == 404
    assert client.get(f"/api/mandates/{mandates['b']}").status_code == 200

    _act_as(client, owner)
    assert mandates["a"] in _ids(client, "/api/mandates", "mandates")
    assert mandates["b"] not in _ids(client, "/api/mandates", "mandates")


def test_a_non_owner_manual_tick_runs_nothing(tmp_path) -> None:
    client, url, (_, other, _), _ = _matrix(tmp_path)
    runs = Database(url).unscoped_sessions

    def count() -> int:
        with runs() as session:
            return len(session.scalars(select(DeskJobRunRecord)).all())

    before = count()
    _act_as(client, other)
    # Their own desk is paused until they turn on Desk automation.
    assert client.post("/api/jobs/tick").status_code == 409
    assert count() == before


def test_bot_tokens_are_managed_per_user(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("PORTFOLIO_ADMISSION_MODE", "invited")
    client, url, (owner, other, _), _ = _matrix(tmp_path)
    with Database(url).unscoped_sessions.begin() as session:
        session.execute(
            update(UserRecord)
            .where(UserRecord.id == other.user_id)
            .values(admitted_via="invited")
        )
    _act_as(client, owner)
    mine = client.post("/api/bot-tokens", json={"name": "scout", "role": "macro"})
    _act_as(client, other)
    theirs = client.post("/api/bot-tokens", json={"name": "scout", "role": "macro"})
    assert (mine.status_code, theirs.status_code) == (201, 201)
    mine_id = mine.json()["bot_token"]["id"]
    theirs_id = theirs.json()["bot_token"]["id"]

    assert _ids(client, "/api/bot-tokens", "bot_tokens") == [theirs_id]
    assert client.post(f"/api/bot-tokens/{mine_id}/revoke").status_code == 404

    bot = TestClient(client.app)
    bearer = {"Authorization": f"Bearer {theirs.json()['token']}"}
    assert bot.get("/api/overview", headers=bearer).status_code == 200
    assert len(_ids(client, "/api/bot-token-calls", "calls")) == 1

    _act_as(client, owner)
    assert _ids(client, "/api/bot-tokens", "bot_tokens") == [mine_id]
    assert _ids(client, "/api/bot-token-calls", "calls") == []


def test_a_failed_refresh_marks_only_its_own_users_accounts_stale(tmp_path) -> None:
    _, _, (owner, other, _), _ = _matrix(tmp_path)

    def stale(user: ScopedDatabase) -> list[bool]:
        with user.sessions() as session:
            return [a.is_stale for a in session.scalars(select(AccountRecord))]

    save_failed_refresh(other, NOW, NOW, "provider_failed", "synthetic")
    assert stale(other) == [True]
    assert not any(stale(owner))
    save_failed_refresh(owner, NOW, NOW, "provider_failed", "synthetic")
    assert all(stale(owner))
    with other.sessions() as session:
        assert len(session.scalars(select(RefreshRunRecord)).all()) == 1


def test_users_may_map_the_same_schwab_hash_to_their_own_accounts(tmp_path) -> None:
    _, _, (owner, other, empty), _ = _matrix(tmp_path)
    save_schwab_account_mapping(owner, "a-schwab", "same-hash", "*1234")
    save_schwab_account_mapping(other, "b-schwab", "same-hash", "*1234")
    mapped = [
        get_schwab_account_mapping_by_hash(user, "same-hash")
        for user in (owner, other, empty)
    ]
    assert [m.account_id if m else None for m in mapped] == [
        "a-schwab",
        "b-schwab",
        None,
    ]
    with pytest.raises(AccountNotFoundError):
        save_schwab_account_mapping(other, "a-schwab", "other-hash", "*9999")


def test_audit_cursors_are_bound_to_their_user(tmp_path) -> None:
    client, _, (owner, other, _), _ = _matrix(tmp_path)
    _draft(client)
    _draft(client)
    page = client.get("/api/order-audit", params={"limit": 1}).json()
    assert page["next_cursor"]
    _act_as(client, other)
    foreign = client.get(
        "/api/order-audit", params={"limit": 1, "cursor": page["next_cursor"]}
    )
    assert foreign.status_code == 422
    _act_as(client, owner)
    own = client.get(
        "/api/order-audit", params={"limit": 1, "cursor": page["next_cursor"]}
    )
    assert own.status_code == 200


def test_authorization_codes_belong_to_the_user_who_minted_them(tmp_path) -> None:
    client, _, (owner, other, _), _ = _matrix(tmp_path)
    draft = _draft(client)
    body = {"expected_fingerprint": draft["fingerprint"], "confirmed": True}
    minted = client.post(
        f"/api/order-drafts/{draft['id']}/mcp-authorization", json=body
    )
    assert minted.status_code == 200
    code = minted.json()["code"]
    consume = {
        "action": "submit",
        "target_draft_id": str(draft["id"]),
        "expected_fingerprint": str(draft["fingerprint"]),
        "account_id": ACCOUNT,
        "candidate_code": code,
    }

    _act_as(client, other)
    stolen = client.post(
        f"/api/order-drafts/{draft['id']}/mcp-authorization", json=body
    )
    assert stolen.status_code == 404
    with pytest.raises(McpAuthorizationError):
        McpAuthorizationService(other, clock=lambda: NOW).consume_authorization(
            **consume
        )
    consumed = McpAuthorizationService(owner, clock=lambda: NOW).consume_authorization(
        **consume
    )
    assert consumed.target_draft_id == draft["id"]
