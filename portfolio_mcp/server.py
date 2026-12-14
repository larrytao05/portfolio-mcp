from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from portfolio_mcp.authorization_records import McpAuthorizationError
from portfolio_mcp.bootstrap import resolve_submission_validator
from portfolio_mcp.connection_store import ConnectionStore
from portfolio_mcp.database import Database
from portfolio_mcp.execution import (
    ExecutionProvider,
    FixtureExecutionProvider,
    OrderReadProvider,
    OrderState,
)
from portfolio_mcp.fixtures import FixtureMarketDataProvider
from portfolio_mcp.mcp_authorization import McpAuthorizationService
from portfolio_mcp.order_history import (
    OrderListFilters,
    decode_order_cursor,
)
from portfolio_mcp.order_query_store import list_orders as query_orders
from portfolio_mcp.order_query_store import order as load_order
from portfolio_mcp.order_query_store import order_draft
from portfolio_mcp.order_reconciliation import (
    OrderReconciliationService,
    format_order_page_response,
)
from portfolio_mcp.order_submission_store import recover_stranded_submissions
from portfolio_mcp.portfolio_store import (
    account_exists,
    current_capabilities,
    provider_health,
)
from portfolio_mcp.provider import (
    AccountNotFoundError,
    InstrumentNotFoundError,
    MarketDataProvider,
    PortfolioProvider,
    ProviderError,
)
from portfolio_mcp.submission_locks import SubmissionLockError
from portfolio_mcp.tenancy import ScopedDatabase, local_owner
from portfolio_mcp.trading_safety import (
    TradingGuard,
    TradingSettingsService,
)
from portfolio_mcp.trading_service import (
    OrderCancellationRequestService,
    OrderCancellationService,
    OrderDraftService,
    OrderSubmissionService,
    SubmissionValidator,
    TradingValidationError,
)


def create_server(
    provider: PortfolioProvider,
    *,
    market_data_provider: MarketDataProvider | None = None,
    execution_provider: ExecutionProvider | None = None,
    order_read_provider: OrderReadProvider | None = None,
    submission_validator: SubmissionValidator | None = None,
    database_url: str = "sqlite:///portfolio.db",
    clock: Callable[[], datetime] | None = None,
    database: ScopedDatabase | None = None,
    draft_service: OrderDraftService | None = None,
    reconciliation_service: OrderReconciliationService | None = None,
    submission_service: OrderSubmissionService | None = None,
    cancellation_service: OrderCancellationService | None = None,
    cancellation_request_service: OrderCancellationRequestService | None = None,
    mcp_auth_service: McpAuthorizationService | None = None,
) -> MCPServer:
    mcp = MCPServer("portfolio-mcp")

    service_clock = clock or (lambda: datetime.now(UTC))
    repo = database or local_owner(Database(database_url, service_clock))
    market_data = market_data_provider or FixtureMarketDataProvider()
    settings_service = TradingSettingsService(repo, service_clock)
    trading_guard = TradingGuard(repo, settings_service)

    active_draft_service = draft_service
    if active_draft_service is None:
        active_draft_service = OrderDraftService(
            repo, market_data, service_clock, trading_guard
        )

    execution = (
        execution_provider
        if execution_provider is not None
        else FixtureExecutionProvider(clock=service_clock)
    )
    validator = resolve_submission_validator(provider, execution, submission_validator)

    def execution_for_account(account_id: str) -> ExecutionProvider:
        route = ConnectionStore(repo).account_route(account_id)
        if (
            route is None
            or not route.active
            or not route.included
            or not route.trade_enabled
        ):
            raise TradingValidationError(
                "account_route_unavailable", "The account is not enabled for trading"
            )
        if route.provider_route != "fixture":
            raise TradingValidationError(
                "execution_unavailable",
                "An account-specific execution service is required",
            )
        return execution

    order_reader = order_read_provider
    if order_reader is None and isinstance(execution, FixtureExecutionProvider):
        order_reader = execution

    reconciliation = reconciliation_service
    if reconciliation is None and order_reader is not None:
        reconciliation = OrderReconciliationService(repo, order_reader, service_clock)

    active_mcp_auth = (
        mcp_auth_service
        if mcp_auth_service is not None
        else McpAuthorizationService(repo, clock=service_clock)
    )

    active_submission_service = submission_service
    recover_on_reads = active_submission_service is None
    if active_submission_service is None:
        active_submission_service = OrderSubmissionService(
            database=repo,
            execution_provider=execution,
            clock=service_clock,
            validator=validator,
            trading_guard=trading_guard,
            mcp_auth_service=active_mcp_auth,
            provider_for_account=execution_for_account,
        )

    if recover_on_reads:
        recover_stranded_submissions(repo, service_clock())

    def recover_before_order_read() -> None:
        if not recover_on_reads:
            return
        try:
            recover_stranded_submissions(repo, service_clock())
        except SubmissionLockError as error:
            raise ToolError("submission_recovery_unavailable") from error

    active_cancellation_service = (
        cancellation_service
        or cancellation_request_service
        or OrderCancellationService(
            repo,
            execution,
            service_clock,
            mcp_auth_service=active_mcp_auth,
            provider_for_account=execution_for_account,
        )
    )

    @mcp.tool()
    async def list_accounts() -> dict[str, object]:
        """List connected taxable brokerage and Roth IRA accounts. Read-only."""
        accounts = await provider.list_accounts()
        return {"accounts": [account.to_dict() for account in accounts]}

    @mcp.tool()
    async def get_holdings(account_id: str) -> dict[str, object]:
        """Get holdings and reported valuations for a portfolio account. Read-only."""
        try:
            snapshot = await provider.get_holdings(account_id)
            return snapshot.to_dict()
        except AccountNotFoundError as error:
            raise ToolError(f"account_not_found: {error}") from error

    @mcp.tool()
    async def get_transactions(
        account_id: str, start_date: str, end_date: str
    ) -> dict[str, object]:
        """Get account transactions in an inclusive ISO-8601 date range. Read-only."""
        start = _parse_date(start_date, "start_date")
        end = _parse_date(end_date, "end_date")
        if start > end:
            raise ToolError(
                "invalid_date_range: start_date must be on or before end_date"
            )
        try:
            history = await provider.get_transactions(account_id, start, end)
            return history.to_dict()
        except AccountNotFoundError as error:
            raise ToolError(f"account_not_found: {error}") from error

    @mcp.tool()
    async def get_trading_status() -> dict[str, object]:
        """Inspect current execution status and capabilities across providers.

        Read-only. Does not place orders, enable trading, or expose owner
        limits, settings, or authorization codes.
        """
        return {
            "providers": [health.to_dict() for health in provider_health(repo)],
            "accounts": [
                capability.to_dict() for capability in current_capabilities(repo)
            ],
        }

    @mcp.tool()
    async def search_instruments(query: str = "") -> dict[str, object]:
        """Search tradable market instruments by symbol or name. Read-only."""
        try:
            instruments = await market_data.search_instruments(query)
        except ProviderError as error:
            raise ToolError(f"{error.code}: {error}") from error
        return {"instruments": [instrument.to_dict() for instrument in instruments]}

    @mcp.tool()
    async def create_order_draft(
        account_id: str,
        instrument_id: str,
        side: str,
        order_type: str,
        quantity: str,
        limit_price: str | None = None,
    ) -> dict[str, object]:
        """Create an order draft validated against market data and trading guard rules.

        Drafts are not orders and do not execute or place trades.
        Submission requires independent dashboard review and confirmation with
        a one-time authorization code.
        """
        try:
            draft = await active_draft_service.create(
                account_id=account_id,
                instrument_id=instrument_id,
                side=side,
                order_type=order_type,
                quantity=quantity,
                limit_price=limit_price,
            )
            return {"draft": draft.to_dict()}
        except TradingValidationError as error:
            raise ToolError(f"{error.code}: {error}") from error
        except InstrumentNotFoundError as error:
            raise ToolError(f"instrument_not_found: {error}") from error
        except ProviderError as error:
            raise ToolError(f"{error.code}: {error}") from error

    @mcp.tool()
    async def get_order_draft(draft_id: str) -> dict[str, object]:
        """Inspect an existing order draft by ID.

        Read-only. Drafts are not orders and do not execute or place trades
        until independently reviewed and confirmed on the dashboard.
        """
        draft = order_draft(repo, draft_id)
        if draft is None:
            raise ToolError(f"draft_not_found: Order draft '{draft_id}' not found")
        return {"draft": draft.to_dict()}

    @mcp.tool()
    async def list_orders(
        account_id: str | None = None,
        provider: str | None = None,
        symbol: str | None = None,
        state: list[str] | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> dict[str, object]:
        """List orders matching optional filters with forward-only pagination.

        Does not place broker orders or expose raw provider responses or broker
        account hashes. It may mark an interrupted submission UNKNOWN after checking
        that its owner has exited.
        """
        start = _parse_date(start_date, "start_date") if start_date else None
        end = _parse_date(end_date, "end_date") if end_date else None
        if start is not None and end is not None and start > end:
            raise ToolError(
                "invalid_date_range: start_date must be on or before end_date"
            )
        if account_id is not None and not account_exists(repo, account_id):
            raise ToolError(f"account_not_found: Account '{account_id}' not found")
        if limit < 1 or limit > 100:
            raise ToolError("invalid_limit: limit must be between 1 and 100")

        normalized_provider = provider.strip() if provider is not None else None
        normalized_symbol = symbol.strip().upper() if symbol is not None else None
        parsed_states: tuple[OrderState, ...] = ()
        if state:
            try:
                parsed_states = tuple(OrderState(s) for s in state)
            except ValueError as error:
                raise ToolError(f"invalid_order_state: {error}") from error

        filters = OrderListFilters(
            account_id=account_id,
            provider=normalized_provider,
            symbol=normalized_symbol,
            states=tuple(s.value for s in parsed_states),
            start_date=start,
            end_date=end,
        )
        try:
            after = (
                decode_order_cursor(cursor, filters, limit, repo.user_id)
                if cursor
                else None
            )
        except ValueError as error:
            raise ToolError("invalid_cursor: Invalid order cursor") from error

        recover_before_order_read()
        page = query_orders(
            repo,
            limit=limit,
            after=after,
            account_id=account_id,
            states=parsed_states,
            provider=normalized_provider,
            symbol=normalized_symbol,
            start_date=start,
            end_date=end,
        )

        return format_order_page_response(page, reconciliation, service_clock())

    @mcp.tool()
    async def get_order(order_id: str) -> dict[str, object]:
        """Get details of an existing order by ID.

        Does not place broker orders or expose raw provider responses or broker
        account hashes. It may mark an interrupted submission UNKNOWN after checking
        that its owner has exited.
        """
        recover_before_order_read()
        order = load_order(repo, order_id)
        if order is None:
            raise ToolError(f"order_not_found: Order '{order_id}' not found")
        return {"order": order.to_dict()}

    @mcp.tool()
    async def submit_authorized_order(draft_id: str, code: str) -> dict[str, object]:
        """Submit an order draft using a one-time authorization code.

        Consumes the one-time code and submits the exact reviewed draft to the broker
        if all safety and risk checks pass. Re-evaluates capabilities, quotes, and
        trading safeguards immediately before execution.
        """
        if not draft_id or not draft_id.strip():
            raise ToolError("invalid_draft_id: Draft ID is required")
        if not code or not code.strip():
            raise ToolError("invalid_code: Authorization code is required")
        try:
            order = await active_submission_service.submit_authorized(
                draft_id.strip(), code.strip()
            )
            return {"order": order.to_dict()}
        except TradingValidationError as error:
            raise ToolError(f"{error.code}: {error}") from error
        except McpAuthorizationError as error:
            raise ToolError(f"{error.code}: {error}") from error

    @mcp.tool()
    async def request_order_cancellation(order_id: str) -> dict[str, object]:
        """Request cancellation of an active order.

        Creates a pending cancellation request that must be independently confirmed
        and authorized on the dashboard with a one-time code. Does NOT cancel
        the order or call broker execution providers directly.
        """
        if not order_id or not order_id.strip():
            raise ToolError("invalid_order_id: Order ID is required")
        try:
            req = active_cancellation_service.create_request(order_id.strip())
            return {
                "cancellation_request": req.to_dict(),
                "disclaimer": (
                    "Cancellation request created. No broker cancellation has "
                    "been performed. You must confirm this request on the "
                    "dashboard and obtain a one-time authorization code to "
                    "execute cancellation."
                ),
            }
        except TradingValidationError as error:
            raise ToolError(f"{error.code}: {error}") from error

    @mcp.tool()
    async def create_order_cancellation(order_id: str) -> dict[str, object]:
        """Create a pending cancellation request for an active order.

        Alias for request_order_cancellation. Creates a pending cancellation request
        that must be independently reviewed and authorized on the dashboard with a
        one-time code before cancellation can be executed.
        """
        return await request_order_cancellation(order_id)

    @mcp.tool()
    async def cancel_authorized_order(
        cancellation_request_id: str, code: str
    ) -> dict[str, object]:
        """Cancel an active order using a dashboard-authorized one-time code.

        Verifies and consumes the one-time authorization code generated from the
        dashboard for the specified cancellation request, then executes order
        cancellation through the guarded execution provider.
        """
        if not cancellation_request_id or not cancellation_request_id.strip():
            raise ToolError(
                "invalid_cancellation_request_id: Cancellation request ID is required"
            )
        if not code or not code.strip():
            raise ToolError("invalid_code: Authorization code is required")
        try:
            order = await active_cancellation_service.cancel_authorized(
                cancellation_request_id=cancellation_request_id.strip(),
                code=code.strip(),
            )
            return {"order": order.to_dict()}
        except TradingValidationError as error:
            raise ToolError(f"{error.code}: {error}") from error
        except McpAuthorizationError as error:
            raise ToolError(f"{error.code}: {error}") from error

    return mcp


def _parse_date(value: str, field_name: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as error:
        raise ToolError(
            f"invalid_date: {field_name} must be an ISO-8601 date (YYYY-MM-DD)"
        ) from error
