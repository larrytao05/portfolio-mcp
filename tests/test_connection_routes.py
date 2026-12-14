from datetime import UTC, date, datetime

import pytest

from portfolio_mcp import bootstrap
from portfolio_mcp.alpaca_portfolio import AlpacaPortfolioProvider
from portfolio_mcp.connection_store import ConnectionStore
from portfolio_mcp.fixtures import FixturePortfolioProvider
from portfolio_mcp.portfolio_store import daily_values, list_positions, save_refresh
from portfolio_mcp.provider import ProviderUnavailableError
from portfolio_mcp.provider_registry import ProviderRegistry
from portfolio_mcp.refresh import PortfolioRefreshService
from portfolio_mcp.snaptrade import SnapTradeProvider
from tests.tenant_support import owner_database


def test_routes_persist_and_disconnect_without_deleting_history(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'portfolio.sqlite'}"
    repository = ConnectionStore(owner_database(database_url))
    repository.save_connection(
        "fixture-connection", "fixture", "fixture", "fixture", True
    )
    repository.save_account_route("account-1", "fixture-connection", "upstream-1")
    route = ConnectionStore(owner_database(database_url)).account_route("account-1")
    assert route is not None
    assert route.active and route.included and not route.trade_enabled
    repository.save_connection(
        "fixture-connection", "fixture", "fixture", "fixture", False
    )
    route = repository.account_route("account-1")
    assert route is not None and not route.active
    assert repository.account_route("missing") is None
    with pytest.raises(ValueError):
        repository.save_account_route("account-1", "fixture-connection", "other")


@pytest.mark.asyncio
async def test_registry_rejects_unknown_hidden_and_disconnected_accounts(tmp_path):
    from portfolio_mcp.fixtures import FixturePortfolioProvider
    from portfolio_mcp.provider import AccountNotFoundError
    from portfolio_mcp.provider_registry import ProviderRegistry

    database = owner_database(f"sqlite:///{tmp_path / 'portfolio.sqlite'}")
    repository = ConnectionStore(database)
    provider = FixturePortfolioProvider()
    registry = ProviderRegistry(repository, {"fixture": provider})
    repository.save_connection("fixture", "fixture", "fixture", "fixture", True)
    repository.save_account_route("canonical", "fixture", "schwab-taxable-demo")
    assert (await registry.list_accounts())[0].id == "canonical"
    snapshot = await registry.get_holdings("canonical")
    assert snapshot.positions[0].account_id == "canonical"
    now = datetime.now(UTC)
    save_refresh(database, [snapshot], now, now, now.date())
    with pytest.raises(AccountNotFoundError):
        registry.get_portfolio_provider("unknown")
    repository.save_account_route(
        "canonical", "fixture", "schwab-taxable-demo", included=False
    )
    from portfolio_mcp.provider import ProviderUnavailableError

    with pytest.raises(ProviderUnavailableError):
        await registry.list_accounts()
    with pytest.raises(AccountNotFoundError):
        await registry.get_holdings("canonical")
    repository.save_account_route("canonical", "fixture", "schwab-taxable-demo")
    repository.save_connection("fixture", "fixture", "fixture", "fixture", False)
    with pytest.raises(AccountNotFoundError):
        await registry.get_holdings("canonical")
    assert list_positions(database, "canonical") is not None
    assert daily_values(database, "canonical")


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["holdings", "transactions", "orders"])
@pytest.mark.parametrize("part", ["parent", "child"])
async def test_registry_rejects_mismatched_provider_ownership(tmp_path, method, part):
    from dataclasses import replace
    from datetime import date

    from portfolio_mcp.fixtures import FixturePortfolioProvider
    from portfolio_mcp.provider import ProviderUnavailableError
    from portfolio_mcp.provider_registry import ProviderRegistry

    class WrongAccount(FixturePortfolioProvider):
        async def get_holdings(self, account_id):
            result = await super().get_holdings(account_id)
            if method != "holdings":
                return result
            return (
                replace(result, account=replace(result.account, id="wrong"))
                if part == "parent"
                else replace(
                    result,
                    positions=(replace(result.positions[0], account_id="wrong"),),
                )
            )

        async def get_transactions(self, account_id, start_date, end_date):
            result = await super().get_transactions(account_id, start_date, end_date)
            if method != "transactions":
                return result
            return (
                replace(result, account=replace(result.account, id="wrong"))
                if part == "parent"
                else replace(
                    result,
                    transactions=(replace(result.transactions[0], account_id="wrong"),),
                )
            )

        async def get_broker_orders(self, account_id, symbol, status="all"):
            result = await super().get_broker_orders(account_id, symbol, status)
            if method != "orders":
                return result
            return (
                replace(result, account=replace(result.account, id="wrong"))
                if part == "parent"
                else replace(
                    result, orders=(replace(result.orders[0], account_id="wrong"),)
                )
            )

    repository = ConnectionStore(
        owner_database(f"sqlite:///{tmp_path / 'portfolio.sqlite'}")
    )
    repository.save_connection("fixture", "fixture", "fixture", "fixture", True)
    repository.save_account_route("canonical", "fixture", "schwab-taxable-demo")
    registry = ProviderRegistry(repository, {"fixture": WrongAccount()})
    with pytest.raises(ProviderUnavailableError):
        if method == "holdings":
            await registry.get_holdings("canonical")
        elif method == "transactions":
            await registry.get_transactions(
                "canonical", date(1970, 1, 1), date(2030, 1, 1)
            )
        else:
            await registry.get_broker_orders("canonical", "VTI")


@pytest.mark.asyncio
@pytest.mark.parametrize("has_paper_keys", [True, False])
async def test_snaptrade_refresh_skips_unavailable_saved_alpaca_route(
    tmp_path, monkeypatch, has_paper_keys
):
    async def unexpected_alpaca_read(self):
        pytest.fail("A saved live route must not use the paper adapter")

    class HealthySnapTrade(SnapTradeProvider):
        def __init__(self, settings):
            self._fixture = FixturePortfolioProvider()

        async def connection_accounts(self):
            return [("healthy", True, ["schwab-taxable-demo"])]

        async def list_accounts(self):
            return await self._fixture.list_accounts()

        async def get_holdings(self, account_id: str):
            return await self._fixture.get_holdings(account_id)

        async def get_transactions(
            self, account_id: str, start_date: date, end_date: date
        ):
            return await self._fixture.get_transactions(
                account_id, start_date, end_date
            )

    database = owner_database(f"sqlite:///{tmp_path / 'portfolio.sqlite'}")
    repository = ConnectionStore(database)
    repository.save_connection("alpaca", "alpaca", "live", "server_env:alpaca", True)
    repository.save_account_route("alpaca:live", "alpaca", "live")
    repository.save_connection(
        "snaptrade:healthy", "snaptrade", "live", "server_env:snaptrade", True
    )
    repository.save_account_route(
        "snaptrade:account", "snaptrade:healthy", "schwab-taxable-demo"
    )
    monkeypatch.setattr(
        AlpacaPortfolioProvider, "list_accounts", unexpected_alpaca_read
    )
    monkeypatch.setattr(bootstrap, "SnapTradeProvider", HealthySnapTrade)
    environment = {
        "ALPACA_API_KEY": "synthetic-live-key",
        "ALPACA_SECRET_KEY": "synthetic-live-secret",
        "SNAPTRADE_CLIENT_ID": "synthetic-client-id",
        "SNAPTRADE_CONSUMER_KEY": "synthetic-consumer-key",
    }
    if has_paper_keys:
        environment.update(
            ALPACA_PAPER_API_KEY="synthetic-paper-key",
            ALPACA_PAPER_SECRET_KEY="synthetic-paper-secret",
        )
    providers = bootstrap.create_dashboard_providers(environment)
    assert ("alpaca" in providers) == has_paper_keys
    registry = ProviderRegistry(repository, providers)

    error = (
        "Alpaca connection environment"
        if has_paper_keys
        else "provider is not configured"
    )
    with pytest.raises(ProviderUnavailableError, match=error):
        await registry.get_holdings("alpaca:live")
    result = await PortfolioRefreshService(registry, database).refresh()
    assert result.status == "success"
    assert result.account_count == 1
    assert list_positions(database, "snaptrade:account")


def test_hiding_and_disconnecting_clear_trade_permission(tmp_path):
    repository = ConnectionStore(
        owner_database(f"sqlite:///{tmp_path / 'portfolio.sqlite'}")
    )
    repository.save_connection("fixture", "fixture", "fixture", "fixture", True)
    repository.save_account_route("account", "fixture", "upstream", trade_enabled=True)
    repository.save_account_route(
        "account", "fixture", "upstream", included=False, trade_enabled=True
    )
    repository.save_account_route("account", "fixture", "upstream", included=True)
    route = repository.account_route("account")
    assert route is not None and not route.trade_enabled
    repository.save_account_route("account", "fixture", "upstream", trade_enabled=True)
    assert repository.disconnect_connection("fixture")
    repository.save_connection("fixture", "fixture", "fixture", "fixture", True)
    route = repository.account_route("account")
    assert route is not None and not route.trade_enabled


def test_stale_enable_after_hide_is_rejected(tmp_path):
    repository = ConnectionStore(
        owner_database(f"sqlite:///{tmp_path / 'portfolio.sqlite'}")
    )
    repository.save_connection("fixture", "fixture", "fixture", "fixture", True)
    repository.save_account_route("account", "fixture", "upstream", trade_enabled=True)
    assert repository.change_account_settings("account", 0, included=False)
    assert not repository.change_account_settings("account", 0, trade_enabled=True)
    assert repository.change_account_settings("account", 1, included=True)
    assert not repository.change_account_settings("account", 0, trade_enabled=True)
    route = repository.account_route("account")
    assert route is not None and not route.trade_enabled
