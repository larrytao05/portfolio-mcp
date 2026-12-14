from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import update

from portfolio_mcp.account_order_reader import AccountOrderReader
from portfolio_mcp.alpaca_portfolio import AlpacaPortfolioProvider
from portfolio_mcp.config import AlpacaMarketDataSettings
from portfolio_mcp.connection_store import ConnectionStore
from portfolio_mcp.execution import ExecutionError, OrderState
from portfolio_mcp.order_reconciliation import OrderReconciliationService
from portfolio_mcp.provider import ProviderAuthorizationError
from portfolio_mcp.schema import AccountRouteRecord, OrderRecord
from tests.tenant_support import owner_database
from tests.test_order_reconciliation import create_unknown_order


class OneSource:
    def __init__(self, source: AlpacaPortfolioProvider) -> None:
        self.source = source

    def provider(self, route) -> AlpacaPortfolioProvider:
        return self.source


class FakeAlpacaHttp:
    def __init__(self, response):
        self.response = response
        self.calls = []
        self.account = "upstream"

    def request(self, url, headers):
        self.calls.append(url)
        if url.endswith("/v2/account"):
            return 200, {"id": self.account}
        return self.response


@pytest.mark.asyncio
async def test_unknown_alpaca_order_reconciles_by_exact_client_id_and_is_throttled(
    tmp_path,
):
    now = datetime(2026, 9, 12, 20, 0, tzinfo=UTC)
    database = owner_database(f"sqlite:///{tmp_path / 'orders.sqlite'}")
    order = await create_unknown_order(database, now)
    routes = ConnectionStore(database)
    routes.save_connection("live", "alpaca", "paper", "server_env:alpaca", True)
    with database.sessions.begin() as session:
        session.execute(
            update(AccountRouteRecord)
            .where(AccountRouteRecord.account_id == order.account_id)
            .values(connection_id="live", upstream_account_id="upstream")
        )
        session.execute(
            update(OrderRecord)
            .where(OrderRecord.id == order.id)
            .values(provider="Alpaca")
        )
    body = {
        "id": "broker-1",
        "client_order_id": order.client_order_id,
        "symbol": order.symbol,
        "side": order.side,
        "type": order.order_type,
        "qty": str(order.quantity),
        "filled_qty": "0",
        "limit_price": str(order.limit_price),
        "status": "new",
        "time_in_force": "day",
        "submitted_at": now.isoformat(),
        "updated_at": now.isoformat(),
    }
    http = FakeAlpacaHttp((200, body))
    source = AlpacaPortfolioProvider(
        AlpacaMarketDataSettings("synthetic", "synthetic"), http_client=http
    )
    reader = AccountOrderReader(database, OneSource(source), None)
    service = OrderReconciliationService(database, reader, lambda: now)
    refreshed = await service.refresh(order.id)
    assert refreshed.order.state == OrderState.ACCEPTED
    assert refreshed.order.broker_order_id == "broker-1"
    assert "/orders:by_client_order_id?" in http.calls[-1]
    calls = len(http.calls)
    assert (await service.refresh(order.id)).status == "throttled"
    assert len(http.calls) == calls
    with pytest.raises(ExecutionError):
        await reader.find_by_client_order_id("different-account", order.client_order_id)
    assert len(http.calls) == calls


@pytest.mark.asyncio
async def test_alpaca_reader_rejects_wrong_upstream_or_client_identity(tmp_path):
    now = datetime(2026, 9, 12, 20, 0, tzinfo=UTC)
    database = owner_database(f"sqlite:///{tmp_path / 'orders.sqlite'}")
    order = await create_unknown_order(database, now)
    routes = ConnectionStore(database)
    routes.save_connection("live", "alpaca", "paper", "server_env:alpaca", True)
    with database.sessions.begin() as session:
        session.execute(
            update(AccountRouteRecord)
            .where(AccountRouteRecord.account_id == order.account_id)
            .values(connection_id="live", upstream_account_id="upstream")
        )
        session.execute(
            update(OrderRecord)
            .where(OrderRecord.id == order.id)
            .values(provider="Alpaca")
        )
    http = FakeAlpacaHttp(
        (200, {"id": "broker", "client_order_id": "wrong", "status": "new"})
    )
    source = AlpacaPortfolioProvider(
        AlpacaMarketDataSettings("synthetic", "synthetic"), http_client=http
    )
    service = OrderReconciliationService(
        database, AccountOrderReader(database, OneSource(source), None), lambda: now
    )
    result = await service.reconcile_unknown(order.id)
    assert result.state == OrderState.UNKNOWN
    assert result.result_code == "provider_error"
    assert len(http.calls) == 2
    http.account = "wrong-upstream"
    with pytest.raises(ProviderAuthorizationError):
        await AccountOrderReader(
            database, OneSource(source), None
        ).find_by_client_order_id(order.account_id, order.client_order_id)
    assert len(http.calls) == 3


@pytest.mark.asyncio
async def test_alpaca_reader_lists_open_orders_for_the_symbol(tmp_path):
    now = datetime(2026, 9, 12, 20, 0, tzinfo=UTC)
    database = owner_database(f"sqlite:///{tmp_path / 'orders.sqlite'}")
    order = await create_unknown_order(database, now)
    routes = ConnectionStore(database)
    routes.save_connection("live", "alpaca", "paper", "server_env:alpaca", True)
    with database.sessions.begin() as session:
        session.execute(
            update(AccountRouteRecord)
            .where(AccountRouteRecord.account_id == order.account_id)
            .values(connection_id="live", upstream_account_id="upstream")
        )
    outside = {
        "id": "outside",
        "client_order_id": "placed-elsewhere",
        "symbol": order.symbol,
        "side": "buy",
        "type": "market",
        "qty": "3",
        "status": "new",
    }
    http = FakeAlpacaHttp((200, [outside]))
    source = AlpacaPortfolioProvider(
        AlpacaMarketDataSettings("synthetic", "synthetic"), http_client=http
    )
    reader = AccountOrderReader(database, OneSource(source), None)
    (found,) = await reader.open_orders(order.account_id, order.symbol)
    assert (found.broker_order_id, found.side) == ("outside", "buy")
    assert (found.quantity, found.limit_price) == (Decimal("3"), None)
    assert "status=open" in http.calls[-1]
    http.account = "wrong-upstream"
    with pytest.raises(ProviderAuthorizationError):
        await reader.open_orders(order.account_id, order.symbol)
