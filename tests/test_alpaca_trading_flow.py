from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from portfolio_mcp.alpaca_execution import AlpacaExecutionProvider
from portfolio_mcp.alpaca_market_data import AlpacaMarketDataProvider
from portfolio_mcp.alpaca_paper_link import validate_paper_credentials
from portfolio_mcp.alpaca_portfolio import AlpacaPortfolioProvider
from portfolio_mcp.auth import require_user
from portfolio_mcp.config import AlpacaMarketDataSettings
from portfolio_mcp.credential_crypto import PaperCredentials
from portfolio_mcp.database import Database
from portfolio_mcp.fixtures import FixturePortfolioProvider
from portfolio_mcp.users import UserStore
from tests.tenant_support import create_app
from tests.test_alpaca_paper_connections import (
    A_KEY,
    A_SECRET,
    B_KEY,
    B_SECRET,
    _cipher,
)

NOW = datetime(2026, 11, 10, 16, tzinfo=UTC)


class FakeHttp:
    def __init__(self):
        self.writes = []
        self.order_response: tuple[int, object] | None = None

    def request(self, url, headers):
        if url.endswith("/v2/account"):
            return 200, {
                "id": "upstream",
                "currency": "USD",
                "cash": "1000",
                "buying_power": "1000",
                "status": "ACTIVE",
                "trading_blocked": False,
                "account_blocked": False,
            }
        if "/v2/orders/" in url or "/v2/orders:by_client_order_id?" in url:
            return (
                self.order_response if self.order_response is not None else (404, None)
            )
        if url.endswith("/v2/positions"):
            return 200, []
        if "/v2/assets?" in url:
            return 200, [{"symbol": "VTI", "name": "Vanguard", "exchange": "ARCA"}]
        if url.endswith("/v2/assets/VTI"):
            return 200, {
                "symbol": "VTI",
                "status": "active",
                "class": "us_equity",
                "tradable": True,
            }
        if "/quotes/latest?feed=iex" in url:
            return 200, {
                "symbol": "VTI",
                "quote": {"t": NOW.isoformat(), "bp": "99", "ap": "100"},
            }
        if "/snapshot?feed=delayed_sip" in url:
            return 200, {
                "symbol": "VTI",
                "latestQuote": {"t": "2026-11-10T15:45:00Z", "bp": "99", "ap": "100"},
            }
        return 404, None


class FakeWrite:
    def __init__(self):
        self.requests = []

    def request(self, method, path, body=None):
        self.requests.append((method, path, body))
        if path == "/v2/account":
            return 200, {
                "id": "upstream",
                "status": "ACTIVE",
                "trading_blocked": False,
                "account_blocked": False,
            }
        if method == "POST":
            assert body is not None
            return 200, {
                "id": "broker-id",
                "client_order_id": body["client_order_id"],
                "symbol": "VTI",
                "status": "pending_new",
                "filled_qty": "0",
                "filled_avg_price": None,
            }
        if method == "GET":
            return 200, {"id": "broker-id", "status": "new"}
        if method == "DELETE":
            return 204, None
        return 404, None


class UpstreamWrite(FakeWrite):
    def __init__(self, upstream: str) -> None:
        super().__init__()
        self.upstream = upstream

    def request(self, method, path, body=None):
        status, result = super().request(method, path, body)
        if path == "/v2/account" and isinstance(result, dict):
            return status, {**result, "id": self.upstream}
        return status, result


class KeyedHttp(FakeHttp):
    """Answers each paper account read for the account its API key belongs to."""

    def __init__(self, upstreams: dict[str, str]) -> None:
        super().__init__()
        self.upstreams = upstreams

    def request(self, url, headers):
        status, body = super().request(url, headers)
        if not url.endswith("/v2/account") or not isinstance(body, dict):
            return status, body
        upstream = self.upstreams.get(headers.get("APCA-API-KEY-ID", ""))
        if upstream is None:
            return 401, {}
        return status, {**body, "id": upstream}


def paper_app(url, http, writes, clock=lambda: NOW, **options):
    """The app with each user's paper keys routed to fake brokers only."""

    async def validate(credentials: PaperCredentials):
        return await validate_paper_credentials(credentials, http)

    def factory(credentials: PaperCredentials) -> AlpacaPortfolioProvider:
        write = writes[credentials.api_key] if isinstance(writes, dict) else writes

        class FakeAlpaca(AlpacaPortfolioProvider):
            def execution_provider(self, account_id, upstream_account_id, **kwargs):
                return AlpacaExecutionProvider(
                    account_id, upstream_account_id, write, **kwargs
                )

        return FakeAlpaca(
            AlpacaMarketDataSettings(credentials.api_key, credentials.secret_key),
            http_client=http,
            clock=clock,
        )

    return create_app(
        FixturePortfolioProvider(),
        market_data_provider=AlpacaMarketDataProvider(
            AlpacaMarketDataSettings("synthetic", "synthetic"),
            http_client=http,
            clock=clock,
        ),
        database_url=url,
        clock=clock,
        credential_cipher=_cipher(1),
        paper_validator=validate,
        paper_provider_factory=factory,
        **options,
    )


def link(client, key=A_KEY, secret=A_SECRET) -> dict:
    response = client.post(
        "/api/connections/alpaca/paper", json={"api_key": key, "secret_key": secret}
    )
    assert response.status_code == 201, response.text
    return response.json()["connection"]


def test_alpaca_order_and_cancel_use_shared_guards(tmp_path):
    http = FakeHttp()
    write = FakeWrite()

    app = paper_app(f"sqlite:///{tmp_path / 'portfolio.sqlite'}", http, write)
    with TestClient(app) as client:
        account = link(client)["account_id"]
        assert client.post("/api/refresh").status_code == 200
        assert (
            client.put(
                f"/api/accounts/{account}/connection-settings",
                json={"trade_enabled": True, "version": 0},
            ).status_code
            == 200
        )
        assert (
            client.put(
                "/api/trading/settings",
                json={
                    "live_trading_enabled": True,
                    "kill_switch_active": False,
                    "max_order_shares": "5",
                    "max_order_notional_usd": "1000",
                    "version": 0,
                    "pilot_only": False,
                },
            ).status_code
            == 200
        )
        response = client.post(
            "/api/order-drafts",
            json={
                "account_id": account,
                "instrument_id": "us-equity:VTI",
                "side": "buy",
                "order_type": "market",
                "quantity": "1",
                "limit_price": None,
            },
        )
        assert response.status_code == 200, response.text
        draft = response.json()["draft"]
        assert draft["execution_environment"] == "paper"
        assert draft["quote"]["source"] == "alpaca_iex_single_exchange"
        payload = {"expected_fingerprint": draft["fingerprint"], "confirmed": True}
        first = client.post(f"/api/order-drafts/{draft['id']}/confirm", json=payload)
        assert first.status_code == 200, first.text
        assert first.json()["order"]["state"] == "ACCEPTED"
        assert first.json()["order"]["fill"] is None
        assert (
            client.post(
                f"/api/order-drafts/{draft['id']}/confirm", json=payload
            ).status_code
            == 200
        )
        assert len([x for x in write.requests if x[0] == "POST"]) == 1
        command = next(x[2] for x in write.requests if x[0] == "POST")
        http.order_response = (
            200,
            {
                "id": "broker-id",
                "client_order_id": command["client_order_id"],
                "symbol": "VTI",
                "side": "buy",
                "type": "market",
                "qty": "1",
                "filled_qty": "1",
                "filled_avg_price": "100",
                "limit_price": None,
                "time_in_force": "day",
                "status": "filled",
                "submitted_at": NOW.isoformat(),
                "updated_at": NOW.isoformat(),
            },
        )
        order_id = first.json()["order"]["id"]
        refreshed = client.post(f"/api/orders/{order_id}/refresh")
        assert refreshed.status_code == 200, refreshed.text
        assert refreshed.json()["order"]["state"] == "FILLED"
        assert (
            client.post(f"/api/orders/{order_id}/reconcile").json()["order"]["state"]
            == "FILLED"
        )
        http.order_response = None
        cancel = client.post(
            f"/api/accounts/{account}/broker-orders/broker-id/cancel",
            json={"confirmed": True},
        )
        assert cancel.status_code == 200, cancel.text
        assert cancel.json()["state"] == "CANCEL_PENDING"
        assert (
            client.post(
                f"/api/accounts/{account}/broker-orders/broker-id/cancel",
                json={"confirmed": True},
            ).json()["state"]
            == "CANCEL_PENDING"
        )
        assert len([x for x in write.requests if x[0] == "DELETE"]) == 1


def test_unknown_submission_survives_restart_without_retry(tmp_path):
    http = FakeHttp()

    class TimeoutWrite(FakeWrite):
        def request(self, method, path, body=None):
            if method == "POST":
                self.requests.append((method, path, body))
                raise TimeoutError()
            return super().request(method, path, body)

    write = TimeoutWrite()

    url = f"sqlite:///{tmp_path / 'portfolio.sqlite'}"

    def app():
        return paper_app(url, http, write)

    with TestClient(app()) as client:
        account = link(client)["account_id"]
        assert client.post("/api/refresh").status_code == 200
        assert (
            client.put(
                f"/api/accounts/{account}/connection-settings",
                json={"trade_enabled": True, "version": 0},
            ).status_code
            == 200
        )
        assert (
            client.put(
                "/api/trading/settings",
                json={
                    "live_trading_enabled": True,
                    "kill_switch_active": False,
                    "max_order_shares": "5",
                    "max_order_notional_usd": "1000",
                    "version": 0,
                    "pilot_only": False,
                },
            ).status_code
            == 200
        )
        response = client.post(
            "/api/order-drafts",
            json={
                "account_id": account,
                "instrument_id": "us-equity:VTI",
                "side": "buy",
                "order_type": "market",
                "quantity": "1",
                "limit_price": None,
            },
        )
        draft = response.json()["draft"]
        payload = {"expected_fingerprint": draft["fingerprint"], "confirmed": True}
        result = client.post(
            f"/api/order-drafts/{draft['id']}/confirm", json=payload
        ).json()["order"]
        assert result["state"] == "UNKNOWN"
        assert (
            client.get(f"/api/accounts/{account}/unresolved-orders").json()["orders"][
                0
            ]["id"]
            == result["id"]
        )
        assert client.get("/api/accounts/other/unresolved-orders").status_code == 404
    with TestClient(app()) as client:
        assert (
            client.get(f"/api/accounts/{account}/unresolved-orders").json()["orders"][
                0
            ]["id"]
            == result["id"]
        )
        replay = client.post(f"/api/order-drafts/{draft['id']}/confirm", json=payload)
        assert replay.json()["order"]["state"] == "UNKNOWN"
        assert (
            client.post(f"/api/orders/{result['id']}/reconcile").json()["order"][
                "state"
            ]
            == "UNKNOWN"
        )
        assert len([x for x in write.requests if x[0] == "POST"]) == 1


def test_dispatch_expiry_is_rejected_without_account_lockout(tmp_path):
    from datetime import timedelta

    http = FakeHttp()
    clock = [NOW]

    class SlowAccountWrite(FakeWrite):
        def __init__(self):
            super().__init__()
            self.account_reads = 0

        def request(self, method, path, body=None):
            if path == "/v2/account":
                self.account_reads += 1
                if self.account_reads == 2:
                    clock[0] += timedelta(seconds=61)
            return super().request(method, path, body)

    write = SlowAccountWrite()

    app = paper_app(
        f"sqlite:///{tmp_path / 'portfolio.sqlite'}",
        http,
        write,
        clock=lambda: clock[0],
    )
    with TestClient(app) as client:
        account = link(client)["account_id"]
        assert client.post("/api/refresh").status_code == 200
        assert (
            client.put(
                f"/api/accounts/{account}/connection-settings",
                json={"trade_enabled": True, "version": 0},
            ).status_code
            == 200
        )
        assert (
            client.put(
                "/api/trading/settings",
                json={
                    "live_trading_enabled": True,
                    "kill_switch_active": False,
                    "max_order_shares": "5",
                    "max_order_notional_usd": "1000",
                    "version": 0,
                    "pilot_only": False,
                },
            ).status_code
            == 200
        )
        body = {
            "account_id": account,
            "instrument_id": "us-equity:VTI",
            "side": "buy",
            "order_type": "market",
            "quantity": "1",
            "limit_price": None,
        }
        draft = client.post("/api/order-drafts", json=body).json()["draft"]
        result = client.post(
            f"/api/order-drafts/{draft['id']}/confirm",
            json={"expected_fingerprint": draft["fingerprint"], "confirmed": True},
        )
        assert result.json()["order"]["state"] == "REJECTED"
        assert result.json()["order"]["result"]["code"] == "dispatch_refused"
        assert not [entry for entry in write.requests if entry[0] == "POST"]
        clock[0] = NOW
        assert client.post("/api/order-drafts", json=body).status_code == 200


@pytest.mark.asyncio
async def test_cancel_dispatch_and_disconnect_complete_with_concurrent_api_calls(
    tmp_path,
):
    import asyncio
    import threading
    import time

    from httpx import ASGITransport, AsyncClient

    entered = threading.Event()
    release = threading.Event()

    class BlockingWrite(FakeWrite):
        def request(self, method, path, body=None):
            if method == "DELETE":
                self.requests.append((method, path, body))
                entered.set()
                if not release.wait(8):
                    raise TimeoutError("synthetic dispatch timed out")
                return 204, None
            return super().request(method, path, body)

    write = BlockingWrite()

    app = paper_app(f"sqlite:///{tmp_path / 'api.sqlite'}", FakeHttp(), write)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://fixture"
    ) as client:
        linked = await client.post(
            "/api/connections/alpaca/paper",
            json={"api_key": A_KEY, "secret_key": A_SECRET},
        )
        assert linked.status_code == 201, linked.text
        account = linked.json()["connection"]["account_id"]
        disconnect_path = (
            f"/api/connections/{linked.json()['connection']['connection_id']}"
            "/disconnect"
        )
        assert (await client.post("/api/refresh")).status_code == 200
        assert (
            await client.put(
                f"/api/accounts/{account}/connection-settings",
                json={"trade_enabled": True, "version": 0},
            )
        ).status_code == 200
        assert (await client.get("/api/trading/settings")).json()["settings"][
            "kill_switch_active"
        ] is True
        cancel = asyncio.create_task(
            client.post(
                f"/api/accounts/{account}/broker-orders/broker-id/cancel",
                json={"confirmed": True},
            )
        )
        assert await asyncio.to_thread(entered.wait, 5)
        timer = threading.Timer(3, release.set)
        timer.start()
        try:
            started = time.monotonic()
            disconnect = await client.post(disconnect_path)
            assert time.monotonic() - started < 1
            assert disconnect.status_code == 409
            settings_response = await asyncio.wait_for(
                client.put(
                    "/api/trading/settings",
                    json={
                        "live_trading_enabled": False,
                        "kill_switch_active": True,
                        "max_order_shares": "1",
                        "max_order_notional_usd": "100",
                        "version": 0,
                    },
                ),
                timeout=1,
            )
            assert settings_response.status_code == 200
            release.set()
            response = await asyncio.wait_for(cancel, timeout=5)
            assert (await client.post(disconnect_path)).status_code == 200
        finally:
            release.set()
            timer.cancel()
        assert response.status_code == 200
        assert response.json()["state"] == "CANCEL_PENDING"
        assert [method for method, _, _ in write.requests].count("DELETE") == 1


def test_each_user_trades_their_own_paper_account_until_emergency_stop(tmp_path):
    stop = {"active": False}
    http = KeyedHttp({A_KEY: "upstream", B_KEY: "upstream-b"})
    writes = {A_KEY: UpstreamWrite("upstream"), B_KEY: UpstreamWrite("upstream-b")}
    url = f"sqlite:///{tmp_path / 'portfolio.sqlite'}"
    app = paper_app(
        url,
        http,
        writes,
        fixture_identity=True,
        emergency_stop=lambda: stop["active"],
    )
    users = UserStore(Database(url))
    a = users.provision_fixture_user()
    b = users.provision_fixture_user("user-b", legacy_owner=False)
    client = TestClient(app)

    def posts(key: str) -> int:
        return [method for method, _, _ in writes[key].requests].count("POST")

    def confirm(draft: dict) -> dict:
        response = client.post(
            f"/api/order-drafts/{draft['id']}/confirm",
            json={"expected_fingerprint": draft["fingerprint"], "confirmed": True},
        )
        assert response.status_code == 200, response.text
        return response.json()["order"]

    pending = {}
    for user, key, secret in ((a, A_KEY, A_SECRET), (b, B_KEY, B_SECRET)):
        app.dependency_overrides[require_user] = lambda user=user: user
        account = link(client, key, secret)["account_id"]
        assert client.post("/api/refresh").status_code == 200
        enabled = client.put(
            f"/api/accounts/{account}/connection-settings",
            json={"trade_enabled": True, "version": 0},
        )
        assert enabled.status_code == 200, enabled.text
        saved = client.put(
            "/api/trading/settings",
            json={
                "live_trading_enabled": True,
                "kill_switch_active": False,
                "max_order_shares": "5",
                "max_order_notional_usd": "1000",
                "version": 0,
                "pilot_only": False,
            },
        )
        assert saved.status_code == 200, saved.text
        body = {
            "account_id": account,
            "instrument_id": "us-equity:VTI",
            "side": "buy",
            "order_type": "market",
            "quantity": "1",
            "limit_price": None,
        }
        draft = client.post("/api/order-drafts", json=body).json()["draft"]
        order = confirm(draft)
        assert order["state"] == "ACCEPTED", order
        assert [o["id"] for o in client.get("/api/orders").json()["orders"]] == [
            order["id"]
        ]
        assert posts(key) == 1
        pending[user] = client.post("/api/order-drafts", json=body).json()["draft"]
    assert posts(A_KEY) == posts(B_KEY) == 1

    stop["active"] = True
    for user in (a, b):
        app.dependency_overrides[require_user] = lambda user=user: user
        draft = pending[user]
        stopped = client.post(
            f"/api/order-drafts/{draft['id']}/confirm",
            json={"expected_fingerprint": draft["fingerprint"], "confirmed": True},
        )
        assert stopped.status_code == 422
        assert stopped.json()["error"]["code"] == "emergency_stop_active"
    assert posts(A_KEY) == posts(B_KEY) == 1
