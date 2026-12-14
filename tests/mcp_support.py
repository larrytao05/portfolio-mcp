from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import NamedTuple

from portfolio_mcp.connection_store import ConnectionStore
from portfolio_mcp.execution import FixtureExecutionProvider
from portfolio_mcp.fixtures import FixtureMarketDataProvider, FixturePortfolioProvider
from portfolio_mcp.mcp_authorization import McpAuthorizationService
from portfolio_mcp.refresh import PortfolioRefreshService
from portfolio_mcp.tenancy import ScopedDatabase
from portfolio_mcp.trading_safety import TradingGuard, TradingSettingsService
from portfolio_mcp.trading_service import (
    OrderDraftService,
    OrderSubmissionService,
    fixture_submission_validator,
)
from portfolio_mcp.trading_settings_store import replace_trading_settings
from tests.tenant_support import owner_database


class McpTradingContext(NamedTuple):
    database: ScopedDatabase
    provider: FixturePortfolioProvider
    market_data: FixtureMarketDataProvider
    drafts: OrderDraftService
    authorization: McpAuthorizationService
    execution: FixtureExecutionProvider
    submission: OrderSubmissionService
    database_url: str


async def setup_mcp_services(tmp_path: Path, now: datetime) -> McpTradingContext:
    db_url = f"sqlite:///{tmp_path / 'test.db'}"
    repo = owner_database(db_url, clock=lambda: now)
    provider = FixturePortfolioProvider()
    await PortfolioRefreshService(provider, repo, clock=lambda: now).refresh()
    routes = ConnectionStore(repo)
    routes.save_connection("fixture", "fixture", "fixture", "fixture", True)
    for account in await provider.list_accounts():
        routes.save_account_route(account.id, "fixture", account.id, trade_enabled=True)

    replace_trading_settings(
        repo,
        live_trading_enabled=True,
        kill_switch_active=False,
        max_order_shares=Decimal("100"),
        max_order_notional_usd=Decimal("50000"),
        updated_at=now,
        expected_version=0,
    )

    market_data = FixtureMarketDataProvider()
    settings_service = TradingSettingsService(repo, lambda: now)
    guard = TradingGuard(repo, settings_service)
    draft_service = OrderDraftService(repo, market_data, lambda: now, guard)
    mcp_auth_service = McpAuthorizationService(repo, clock=lambda: now, scrypt_n=1024)
    execution_provider = FixtureExecutionProvider(clock=lambda: now)
    validator = fixture_submission_validator(provider)
    submission_service = OrderSubmissionService(
        database=repo,
        execution_provider=execution_provider,
        clock=lambda: now,
        validator=validator,
        trading_guard=guard,
        mcp_auth_service=mcp_auth_service,
    )

    return McpTradingContext(
        repo,
        provider,
        market_data,
        draft_service,
        mcp_auth_service,
        execution_provider,
        submission_service,
        db_url,
    )
