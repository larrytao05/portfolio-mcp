import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from portfolio_mcp import bot_tokens
from portfolio_mcp.bot_tokens import ROLES, BotTokenError, BotTokenStore
from portfolio_mcp.database import Database
from portfolio_mcp.fixtures import FixturePortfolioProvider
from portfolio_mcp.schema import BotTokenCallRecord, BotTokenRecord
from tests.signed_in import OWNER, owner_google
from tests.tenant_support import create_app, owner_database
from tests.test_memos import VALID_MEMOS

FORBIDDEN = {"code": "bot_token_forbidden"}

ALL_ROLES = set(ROLES)
HOLDINGS_ROLES = {"research", "post_trade_review"}
ORDER_ROLES = {"post_trade_review"}

# Written out independently of the policy table: every other endpoint must be
# rejected for every role.
EXPECTED_ALLOWED: dict[tuple[str, str], set[str]] = {
    ("GET", "/api/health"): ALL_ROLES,
    ("GET", "/api/instruments/search"): ALL_ROLES,
    ("GET", "/api/instruments/{instrument_id}/quote"): ALL_ROLES,
    ("GET", "/api/instruments/{instrument_id}/intraday"): ALL_ROLES,
    ("GET", "/api/overview"): ALL_ROLES,
    ("GET", "/api/overview/history"): ALL_ROLES,
    ("GET", "/api/refreshes/latest"): ALL_ROLES,
    ("GET", "/api/trading/status"): HOLDINGS_ROLES,
    ("GET", "/api/accounts"): HOLDINGS_ROLES,
    ("GET", "/api/accounts/{account_id}"): HOLDINGS_ROLES,
    ("GET", "/api/accounts/{account_id}/positions"): HOLDINGS_ROLES,
    ("GET", "/api/accounts/{account_id}/daily-values"): HOLDINGS_ROLES,
    ("GET", "/api/activity"): HOLDINGS_ROLES,
    ("GET", "/api/orders"): ORDER_ROLES,
    ("GET", "/api/orders/{order_id}"): ORDER_ROLES,
    ("GET", "/api/order-audit"): ORDER_ROLES,
}
SENSITIVE_WORDS = (
    "order-draft",
    "cancel",
    "confirm",
    "authorization",
    "mandate",
    "risk",
    "connection",
    "schwab",
    "settings",
    "broker-orders",
    "bot-token",
    "refresh",
    "reconcile",
    "jobs",
    "strategy-schedules",
)


def build(tmp_path, signed_in=False):
    url = f"sqlite:///{tmp_path / 'portfolio.db'}"
    app = create_app(
        FixturePortfolioProvider(),
        database_url=url,
        google=owner_google(url) if signed_in else None,
        **({"fixture_identity": False} if signed_in else {}),
    )

    return app, TestClient(app)


def issue(client, name, role, headers=None):
    response = client.post(
        "/api/bot-tokens", json={"name": name, "role": role}, headers=headers
    )
    assert response.status_code == 201
    return response.json()["bot_token"]["id"], response.json()["token"]


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def endpoints(app):
    return sorted(
        (method, route.path)
        for route in app.routes
        if isinstance(route, APIRoute)
        for method in route.methods or ()
    )


def concrete(path):
    for name in (
        "account_id",
        "instrument_id",
        "order_id",
        "draft_id",
        "request_id",
        "broker_order_id",
        "connection_id",
        "provider_route",
        "token_id",
        "mandate_id",
        "memo_id",
        "strategy_id",
        "run_id",
    ):
        path = path.replace(f"{{{name}}}", "example")
    assert "{" not in path, path
    return path


def call_count(app_db_path):
    database = Database(f"sqlite:///{app_db_path}")
    with database.unscoped_sessions() as session:
        return session.scalar(select(func.count()).select_from(BotTokenCallRecord))


def test_every_endpoint_against_every_token_role(tmp_path) -> None:
    app, client = build(tmp_path)
    tokens = {role: issue(client, f"{role}-bot", role)[1] for role in ROLES}
    revoked_id, revoked = issue(client, "retired-bot", "post_trade_review")
    assert client.post(f"/api/bot-tokens/{revoked_id}/revoke").status_code == 200
    matrix = [pair for pair in endpoints(app) if pair[1] != "/api/memos/{memo_role}"]
    assert set(EXPECTED_ALLOWED) <= set(matrix)
    calls = 0

    for method, route in matrix:
        path = concrete(route)
        for role in ROLES:
            response = client.request(method, path, headers=bearer(tokens[role]))
            calls += 1
            where = f"{role} {method} {route}"
            if role in EXPECTED_ALLOWED.get((method, route), set()):
                assert response.status_code not in (401, 403), where
            else:
                assert response.status_code == 403, where
                assert response.json()["error"]["code"] == "bot_token_forbidden"
        for dead in (revoked, "pmcp_not-a-real-token"):
            response = client.request(method, path, headers=bearer(dead))
            calls += 1
            assert response.status_code == 401, f"{method} {route}"

    assert call_count(tmp_path / "portfolio.db") == calls
    audit = client.get("/api/bot-token-calls?limit=500").json()["calls"]
    # Calls with an unknown token have no owner, so no tenant sees them.
    assert {call["outcome"] for call in audit} == {
        "allowed",
        "denied",
        "revoked_token",
    }
    assert all("pmcp_" not in str(call) for call in audit)


def test_no_write_or_sensitive_endpoint_is_open_to_bots(tmp_path) -> None:
    app, _ = build(tmp_path)
    for method, route in endpoints(app):
        allowed = bot_tokens.ROUTE_SCOPES.get((method, route), "absent") != "absent"
        if route == "/api/memos/{memo_role}":
            continue
        if method != "GET" or any(word in route for word in SENSITIVE_WORDS):
            if (method, route) != ("GET", "/api/refreshes/latest"):
                assert not allowed, f"{method} {route}"
    assert set(bot_tokens.ROUTE_SCOPES) - {("POST", "/api/memos/{memo_role}")} == set(
        EXPECTED_ALLOWED
    )


def test_new_routes_are_denied_until_listed(tmp_path) -> None:
    _, client = build(tmp_path)
    for role in ROLES:
        token = issue(client, f"{role}-bot", role)[1]
        for path in ("/api/mandates", "/api/does-not-exist", "/docs"):
            response = client.request(
                "POST" if path == "/api/mandates" else "GET",
                path,
                headers=bearer(token),
            )
            assert response.status_code == 403, f"{role} {path}"
    assert client.post("/api/mandates").status_code == 422


def test_memo_write_is_limited_to_the_tokens_own_role(tmp_path) -> None:
    _, client = build(tmp_path)
    for role in ROLES:
        token = issue(client, f"{role}-bot", role)[1]
        for memo_role in ROLES:
            response = client.post(
                f"/api/memos/{memo_role}",
                json=VALID_MEMOS[memo_role],
                headers=bearer(token),
            )
            assert response.status_code == (201 if memo_role == role else 403)
    stored = client.get("/api/memos").json()["memos"]
    assert {memo["memo_role"] for memo in stored} == set(ROLES)
    assert all(memo["token_name"] == f"{memo['memo_role']}-bot" for memo in stored)


def test_allowed_reads_return_the_same_data_as_the_owner(tmp_path) -> None:
    _, client = build(tmp_path)
    assert client.post("/api/refresh").status_code == 200
    token = issue(client, "research-bot", "research")[1]

    accounts = client.get("/api/accounts", headers=bearer(token))

    assert accounts.status_code == 200
    assert accounts.json() == client.get("/api/accounts").json()
    assert len(accounts.json()["accounts"]) == 2


def test_revocation_takes_effect_immediately_and_is_per_bot(tmp_path) -> None:
    _, client = build(tmp_path)
    macro_id, macro = issue(client, "macro-bot", "macro")
    _, research = issue(client, "research-bot", "research")
    assert client.get("/api/overview", headers=bearer(macro)).status_code == 200

    revoked = client.post(f"/api/bot-tokens/{macro_id}/revoke").json()["bot_token"]

    assert revoked["revoked_at"] is not None
    response = client.get("/api/overview", headers=bearer(macro))
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_token"
    assert client.get("/api/overview", headers=bearer(research)).status_code == 200
    assert client.post("/api/bot-tokens/missing/revoke").status_code == 404


def test_one_active_token_per_bot_and_rotation(tmp_path) -> None:
    _, client = build(tmp_path)
    first_id, first = issue(client, "macro-bot", "macro")

    duplicate = client.post(
        "/api/bot-tokens", json={"name": "macro-bot", "role": "macro"}
    )
    assert duplicate.status_code == 409
    client.post(f"/api/bot-tokens/{first_id}/revoke")
    _, second = issue(client, "macro-bot", "macro")

    assert second != first
    assert client.get("/api/health", headers=bearer(first)).status_code == 401
    assert client.get("/api/health", headers=bearer(second)).status_code == 200
    assert (
        client.post(
            "/api/bot-tokens", json={"name": "owner", "role": "owner"}
        ).status_code
        == 422
    )


def test_token_secret_is_returned_once_and_stored_only_as_a_hash(tmp_path) -> None:
    _, client = build(tmp_path)
    _, token = issue(client, "macro-bot", "macro")

    listed = client.get("/api/bot-tokens").json()["bot_tokens"]
    database = owner_database(f"sqlite:///{tmp_path / 'portfolio.db'}")
    with database.sessions() as session:
        record = session.scalars(select(BotTokenRecord)).one()

    assert token.startswith("pmcp_")
    assert token not in str(listed)
    assert listed[0]["scopes"] == ["market:read", "memo:write", "portfolio:read"]
    assert record.token_hash != token and len(record.token_hash) == 64


def test_audit_records_the_token_route_and_status(tmp_path) -> None:
    _, client = build(tmp_path)
    token_id, token = issue(client, "macro-bot", "macro")
    client.get("/api/instruments/missing/quote", headers=bearer(token))
    client.put("/api/trading/settings", json={}, headers=bearer(token))

    denied, allowed = client.get("/api/bot-token-calls").json()["calls"]

    assert allowed["token_id"] == denied["token_id"] == token_id
    assert allowed["token_name"] == "macro-bot" and allowed["role"] == "macro"
    assert allowed["route"] == "/api/instruments/{instrument_id}/quote"
    assert allowed["path"] == "/api/instruments/missing/quote"
    assert (allowed["outcome"], allowed["status_code"]) == ("allowed", 404)
    assert (denied["method"], denied["route"]) == ("PUT", "/api/trading/settings")
    assert (denied["outcome"], denied["status_code"]) == ("denied", 403)


def test_sign_in_closes_unauthenticated_access(tmp_path) -> None:
    _, client = build(tmp_path, signed_in=True)
    owner = OWNER

    for method, path in (
        ("GET", "/api/accounts"),
        ("POST", "/api/refresh"),
        ("POST", "/api/bot-tokens"),
        ("GET", "/api/bot-token-calls"),
    ):
        assert client.request(method, path).status_code == 401
        basic = client.request(method, path, headers={"Authorization": "Basic eA=="})
        assert basic.status_code == 401
    assert client.get("/api/accounts", headers=bearer("wrong")).status_code == 401
    assert client.post("/api/refresh", headers=owner).status_code == 200
    _, token = issue(client, "macro-bot", "macro", headers=owner)
    assert client.get("/api/overview", headers=bearer(token)).status_code == 200
    assert client.post("/api/refresh", headers=bearer(token)).status_code == 403
    assert client.get("/api/bot-token-calls", headers=bearer(token)).status_code == 403


def test_store_rejects_unknown_roles_and_bad_names(tmp_path) -> None:
    store = BotTokenStore(owner_database(f"sqlite:///{tmp_path / 'portfolio.db'}"))
    with pytest.raises(BotTokenError):
        store.create("macro-bot", "owner")
    with pytest.raises(BotTokenError):
        store.create("bad name", "macro")


def test_cli_creates_lists_and_revokes(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("PORTFOLIO_FIXTURE_IDENTITY", "1")
    monkeypatch.setenv(
        "PORTFOLIO_DATABASE_URL", f"sqlite:///{tmp_path / 'portfolio.db'}"
    )
    assert bot_tokens.main(["create", "--name", "macro-bot", "--role", "macro"]) == 0
    created = capsys.readouterr().out
    token_id = created.split("id: ")[1].split("\n")[0]
    token = created.strip().rsplit(" ", 1)[1]
    _, client = build(tmp_path)
    assert client.get("/api/overview", headers=bearer(token)).status_code == 200

    assert bot_tokens.main(["list"]) == 0
    assert f"{token_id}\tmacro-bot\tmacro\tactive" in capsys.readouterr().out
    assert bot_tokens.main(["revoke", token_id]) == 0
    assert client.get("/api/overview", headers=bearer(token)).status_code == 401


def test_database_refuses_a_second_active_token_for_one_bot(tmp_path) -> None:
    database = owner_database(f"sqlite:///{tmp_path / 'portfolio.db'}")
    BotTokenStore(database).create("macro-bot", "macro")
    with pytest.raises(IntegrityError), database.sessions.begin() as session:
        session.add(
            BotTokenRecord(
                id="racing",
                name="macro-bot",
                role="macro",
                token_hash="0" * 64,
                created_at=database.now(),
            )
        )


def test_audit_pages_back_to_the_oldest_call(tmp_path) -> None:
    _, client = build(tmp_path)
    _, token = issue(client, "macro-bot", "macro")
    for _ in range(5):
        client.get("/api/health", headers=bearer(token))

    first = client.get("/api/bot-token-calls?limit=2").json()
    second = client.get(
        f"/api/bot-token-calls?limit=2&before_id={first['next_before_id']}"
    ).json()
    last = client.get(
        f"/api/bot-token-calls?limit=2&before_id={second['next_before_id']}"
    ).json()

    assert [call["id"] for call in first["calls"]] == [5, 4]
    assert [call["id"] for call in second["calls"]] == [3, 2]
    assert [call["id"] for call in last["calls"]] == [1]
    assert last["next_before_id"] is None
