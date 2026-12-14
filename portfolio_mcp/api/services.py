from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass

from fastapi import HTTPException, Request

from portfolio_mcp.auth import require_user
from portfolio_mcp.bot_tokens import BotTokenStore
from portfolio_mcp.cancellation_service import CancellationService
from portfolio_mcp.connection_store import ConnectionStore
from portfolio_mcp.desk_alerts import DeskAlerts
from portfolio_mcp.desk_jobs import DeskJobStore, DeskScheduler
from portfolio_mcp.direct_schwab_orders import DirectSchwabOrders
from portfolio_mcp.mandate_runs import MandateRunner
from portfolio_mcp.mandates import MandateService
from portfolio_mcp.mcp_authorization import McpAuthorizationService
from portfolio_mcp.memos import MemoStore
from portfolio_mcp.order_reconciliation import OrderReconciliationService
from portfolio_mcp.overview import OverviewService
from portfolio_mcp.pilot_schedules import PilotScheduleStore
from portfolio_mcp.provider import PortfolioProvider
from portfolio_mcp.provider_registry import ProviderRegistry
from portfolio_mcp.refresh import PortfolioRefreshService
from portfolio_mcp.schwab_readiness import SchwabReadinessService
from portfolio_mcp.tenancy import ScopedDatabase, TenantScopeError
from portfolio_mcp.trading_safety import TradingSettingsService
from portfolio_mcp.trading_service import (
    OrderCancellationRequestService,
    OrderCancellationService,
    OrderDraftService,
    OrderSubmissionService,
)


@dataclass(frozen=True)
class UserServices:
    """Everything one request or job may touch, bound to one user's data."""

    db: ScopedDatabase
    sources: dict[str, PortfolioProvider]
    provider: PortfolioProvider
    connections: ConnectionStore
    registry: ProviderRegistry | None
    refresh: PortfolioRefreshService
    overview: OverviewService
    readiness: SchwabReadinessService
    direct_schwab: DirectSchwabOrders | None
    settings: TradingSettingsService
    drafts: OrderDraftService
    submission: OrderSubmissionService
    cancellation: OrderCancellationService
    cancellation_requests: OrderCancellationRequestService
    imported_cancellations: CancellationService
    mcp_auth: McpAuthorizationService
    reconciliation: OrderReconciliationService | None
    recover_orders: Callable[[], None]
    mandates: MandateService
    runner: MandateRunner
    pilots: PilotScheduleStore
    desk_jobs: DeskJobStore
    alerts: DeskAlerts
    scheduler: DeskScheduler
    bots: BotTokenStore
    memos: MemoStore

    @property
    def user_id(self) -> str:
        return self.db.user_id


ServicesFor = Callable[[str], UserServices]
_request: ContextVar[Request | None] = ContextVar("portfolio_request", default=None)


async def bind_request(request: Request) -> None:
    _request.set(request)


def services_for_request(request: Request) -> UserServices:
    cached = getattr(request.state, "user_services", None)
    if isinstance(cached, UserServices):
        return cached
    override = request.app.dependency_overrides.get(require_user)
    user_id = override() if override is not None else require_user(request)
    factory: ServicesFor = request.app.state.services_for
    try:
        services = factory(user_id)
    except TenantScopeError:
        raise HTTPException(status_code=403, detail="Account is not enabled") from None
    request.state.user_services = services
    return services


def user_services(request: Request) -> UserServices:
    """FastAPI dependency: the signed-in user's services, never another user's."""
    return services_for_request(request)


def current_services() -> UserServices:
    request = _request.get()
    if request is None:
        raise TenantScopeError("No request is bound")
    return services_for_request(request)
