import asyncio
import os
import re
import threading
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Literal

from fastapi import Body, Depends, FastAPI, HTTPException, Query, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr

from portfolio_mcp.account_order_reader import AccountOrderReader
from portfolio_mcp.admission import AdmissionPolicy
from portfolio_mcp.alert_recipients import (
    ContactDirectory,
    MailTransport,
    VerifiedEmailSender,
)
from portfolio_mcp.alpaca_connections import (
    PaperConnectionResolver,
    PaperProviderFactory,
    credential_binding,
    paper_provider,
)
from portfolio_mcp.alpaca_market_data import AlpacaMarketDataProvider
from portfolio_mcp.alpaca_paper_link import (
    PaperAccountIdentity,
    PaperCredentialRejectedError,
    PaperLinkRateLimitedError,
    PaperLinkUnavailableError,
    parse_paper_credentials,
    validate_paper_credentials,
)
from portfolio_mcp.alpaca_trading_policy import AlpacaTradingPolicy
from portfolio_mcp.api.services import UserServices, bind_request, current_services
from portfolio_mcp.auth import (
    AuthConfigurationError,
    install_auth,
    require_browser,
)
from portfolio_mcp.authorization_records import McpAuthorizationError
from portfolio_mcp.backtest.engine import Strategy
from portfolio_mcp.backtest.rules import RULES_STRATEGY, RulesStrategy
from portfolio_mcp.backtest.strategies import STRATEGIES
from portfolio_mcp.bootstrap import (
    create_execution_settings,
    create_schwab_settings,
    resolve_submission_validator,
)
from portfolio_mcp.bot_tokens import (
    BotTokenAuthenticator,
    BotTokenStore,
    register_bot_token_routes,
)
from portfolio_mcp.browser_sessions import BrowserSessionStore
from portfolio_mcp.cancellation_service import CancellationService
from portfolio_mcp.config import (
    ExecutionSettings,
    SchwabSettings,
    SnapTradeSettings,
    snaptrade_api_stub,
)
from portfolio_mcp.connection_options import connection_options, connection_summary
from portfolio_mcp.connection_store import (
    AccountRoute,
    ConnectionBusyError,
    ConnectionStore,
    CredentialConflictError,
    ReadOnlyAccountError,
    is_read_only,
)
from portfolio_mcp.credential_crypto import (
    CredentialCipher,
    CredentialUnavailableError,
    PaperCredentials,
)
from portfolio_mcp.database import Database
from portfolio_mcp.desk_alerts import CALENDAR_UNAVAILABLE, AlertSender, DeskAlerts
from portfolio_mcp.desk_dispatch import DeskDispatcher, MarketDay, MayStart
from portfolio_mcp.desk_jobs import (
    BAR_LOOKBACK,
    PREMARKET,
    DeskJobStore,
    DeskScheduler,
    register_desk_job_routes,
)
from portfolio_mcp.desk_preferences import (
    DispatchCursorStore,
    EligibleDeskUsers,
    preferences_for,
    register_desk_preference_routes,
)
from portfolio_mcp.desk_views import register_desk_view_routes
from portfolio_mcp.direct_schwab_orders import DirectSchwabOrders
from portfolio_mcp.execution import (
    ExecutionProvider,
    FixtureExecutionProvider,
    OpenOrderReader,
    OrderReadProvider,
    OrderState,
)
from portfolio_mcp.fixtures import FixtureMarketDataProvider, FixturePortfolioProvider
from portfolio_mcp.google_sign_in import GoogleSignIn
from portfolio_mcp.mandate_api import register_mandate_routes
from portfolio_mcp.mandate_runs import MandateRunner
from portfolio_mcp.mandates import MandateService
from portfolio_mcp.market_calendar import (
    MARKET_TIME_ZONE,
    AlpacaMarketCalendar,
    MarketCalendar,
    UnavailableMarketCalendar,
    WeekdayMarketCalendar,
)
from portfolio_mcp.mcp_authorization import McpAuthorizationService
from portfolio_mcp.memos import MemoStore, register_memo_routes
from portfolio_mcp.order_history import (
    OrderAuditFilters,
    OrderListFilters,
    decode_order_cursor,
    decode_order_event_cursor,
    encode_order_event_cursor,
)
from portfolio_mcp.order_query_store import (
    CorruptedAuditRecordError,
    list_order_events,
    order_draft,
    order_draft_exists,
    order_exists,
    order_for_draft,
)
from portfolio_mcp.order_query_store import list_orders as query_orders
from portfolio_mcp.order_query_store import order as load_order
from portfolio_mcp.order_reconciliation import (
    OrderReconciliationService,
    format_order_page_response,
)
from portfolio_mcp.order_submission_store import recover_stranded_submissions
from portfolio_mcp.overview import OverviewService
from portfolio_mcp.pilot_schedules import PilotScheduleStore
from portfolio_mcp.portfolio_store import (
    ALL_SCOPES,
    account_capability,
    account_detail,
    account_exists,
    current_capabilities,
    daily_values,
    list_activities,
    portfolio_scope,
    provider_health,
    read_portfolio_view,
)
from portfolio_mcp.portfolio_store import latest_refresh as load_latest_refresh
from portfolio_mcp.portfolio_store import list_positions as load_positions
from portfolio_mcp.portfolio_store import stored_account as load_stored_account
from portfolio_mcp.price_store import DailyBarProvider, backfill_daily_bars
from portfolio_mcp.provider import (
    BrokerOrderProvider,
    InstrumentNotFoundError,
    IntradayMarketDataProvider,
    MarketDataProvider,
    PortfolioProvider,
    ProviderAuthenticationError,
    ProviderAuthorizationError,
    ProviderConfigurationError,
    ProviderError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTLSConfigurationError,
    ProviderTLSVerificationError,
    ProviderUnavailableError,
    SchwabAuthorizationCodeRejectedError,
    SchwabClientAuthenticationError,
    SchwabReauthorizationRequiredError,
)
from portfolio_mcp.provider_registry import ProviderRegistry
from portfolio_mcp.refresh import PortfolioRefreshService
from portfolio_mcp.schwab_mapping_store import (
    AccountNotFoundError,
    SchwabAccountMappingConflictError,
    delete_schwab_account_mapping,
    get_schwab_account_mapping,
    list_schwab_account_mappings,
)
from portfolio_mcp.schwab_readiness import SchwabReadinessService
from portfolio_mcp.schwab_transport import SchwabOAuthTransport
from portfolio_mcp.snaptrade import SnapTradeProvider
from portfolio_mcp.snaptrade_setup import (
    SnapTradeFactory,
    StoredSnapTrade,
    save_settings,
    stored_revision,
)
from portfolio_mcp.stored_orders import OrderDraft
from portfolio_mcp.submission_locks import SubmissionLockError
from portfolio_mcp.tenancy import ScopedDatabase, TenantScopeError
from portfolio_mcp.trading_safety import (
    TradeIntent,
    TradingGuard,
    TradingSettingsError,
    TradingSettingsService,
    emergency_stop_active,
    settings_dict,
)
from portfolio_mcp.trading_service import (
    OrderCancellationRequestService,
    OrderCancellationService,
    OrderDraftService,
    OrderSubmissionService,
    SubmissionValidator,
    TradingValidationError,
)
from portfolio_mcp.users import UserStore


class UpdateAccountConnectionRequest(BaseModel):
    version: int = Field(ge=0)
    included: StrictBool | None = None
    trade_enabled: StrictBool | None = None
    nickname: StrictStr | None = Field(default=None, max_length=60)


class SaveSchwabMappingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_id: str = Field(min_length=1, max_length=128)
    confirmed: StrictBool


class _SchwabProviderHTTPException(HTTPException):
    def __init__(self, status_code: int, error: ProviderError, message: str) -> None:
        self.provider_code = error.code
        super().__init__(status_code=status_code, detail=message)


def _provider_status_code(error: ProviderError) -> int:
    if isinstance(error, (ProviderAuthenticationError, ProviderAuthorizationError)):
        return 403
    if isinstance(error, ProviderRateLimitError):
        return 429
    if isinstance(error, ProviderUnavailableError):
        return 503
    if isinstance(error, ProviderConfigurationError):
        return 400
    return 502


def _schwab_provider_message(error: ProviderError) -> str:
    if isinstance(
        error,
        (
            ProviderTLSVerificationError,
            ProviderTLSConfigurationError,
            SchwabAuthorizationCodeRejectedError,
            SchwabClientAuthenticationError,
            SchwabReauthorizationRequiredError,
        ),
    ):
        return str(error)
    if isinstance(error, ProviderAuthenticationError):
        return "Unable to authenticate with Schwab"
    if isinstance(error, ProviderAuthorizationError):
        return "Schwab access is not authorized"
    if isinstance(error, ProviderRateLimitError):
        return "Schwab rate limit reached"
    if isinstance(error, ProviderUnavailableError):
        return "Schwab is temporarily unavailable"
    if isinstance(error, ProviderConfigurationError):
        return "Schwab configuration is invalid"
    if isinstance(error, ProviderResponseError):
        return "Schwab returned an invalid response"
    return "Unable to process Schwab mapping"


def _schwab_mapping_error(exc: Exception) -> HTTPException:
    if isinstance(exc, AccountNotFoundError):
        return HTTPException(status_code=404, detail="Portfolio account was not found")
    if isinstance(exc, SchwabAccountMappingConflictError):
        return HTTPException(status_code=409, detail="Schwab account is already mapped")
    if isinstance(exc, ProviderError):
        return _SchwabProviderHTTPException(
            status_code=_provider_status_code(exc),
            error=exc,
            message=_schwab_provider_message(exc),
        )
    if isinstance(exc, ValueError):
        return HTTPException(status_code=400, detail="Invalid Schwab mapping request")
    return HTTPException(status_code=500, detail="Unable to process Schwab mapping")


class CreateCancellationMcpAuthorizationRequest(BaseModel):
    expected_fingerprint: str
    confirmed: StrictBool


class CreateOrderDraftRequest(BaseModel):
    account_id: str
    instrument_id: str
    side: str
    order_type: str
    quantity: str
    limit_price: str | None = None


class ConfirmOrderDraftRequest(BaseModel):
    expected_fingerprint: str
    confirmed: bool


class ConfirmCancellationRequest(BaseModel):
    confirmed: StrictBool


class CreateMcpAuthorizationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_fingerprint: str = Field(min_length=1, max_length=128)
    confirmed: StrictBool


class ConfirmOrderCancellationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    expected_state: OrderState
    confirmed: bool


class PaperKeysRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    api_key: StrictStr = Field(min_length=1, max_length=256)
    secret_key: StrictStr = Field(min_length=1, max_length=256)


class ReplacePaperKeysRequest(PaperKeysRequest):
    version: int = Field(ge=0)


class SnapTradeKeysRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_id: StrictStr = Field(min_length=1, max_length=256)
    consumer_key: StrictStr = Field(min_length=1, max_length=256)


CREDENTIAL_PATHS = re.compile(
    r"/api/connections/(alpaca/paper|snaptrade/setup|[^/]+/credentials)"
)


class RefreshOrderRequest(BaseModel):
    mode: Literal["manual", "scheduled"] = "manual"


class UpdateTradingSettingsRequest(BaseModel):
    live_trading_enabled: StrictBool
    kill_switch_active: StrictBool
    max_order_shares: str | None
    max_order_notional_usd: str | None
    version: int = Field(ge=0)
    pilot_only: StrictBool | None = None


def default_market_calendar(market_data: MarketDataProvider) -> MarketCalendar:
    if isinstance(market_data, AlpacaMarketDataProvider):
        return AlpacaMarketCalendar(market_data)
    if isinstance(market_data, FixtureMarketDataProvider):
        return WeekdayMarketCalendar()
    return UnavailableMarketCalendar()


def create_app(
    provider: PortfolioProvider,
    *,
    market_data_provider: MarketDataProvider | None = None,
    configured_providers: dict[str, PortfolioProvider] | None = None,
    direct_schwab_orders: DirectSchwabOrders | None = None,
    execution_provider: ExecutionProvider | None = None,
    order_read_provider: OrderReadProvider | None = None,
    submission_validator: SubmissionValidator | None = None,
    database_url: str = "sqlite:///portfolio.db",
    clock: Callable[[], datetime] | None = None,
    draft_service: OrderDraftService | None = None,
    submission_service: OrderSubmissionService | None = None,
    cancellation_service: OrderCancellationService | None = None,
    cancellation_request_service: OrderCancellationRequestService | None = None,
    mcp_auth_service: McpAuthorizationService | None = None,
    schwab_readiness_service: SchwabReadinessService | None = None,
    execution_settings: ExecutionSettings | None = None,
    schwab_settings: SchwabSettings | None = None,
    market_calendar: MarketCalendar | None = None,
    daily_bar_provider: DailyBarProvider | None = None,
    cron_secret: str | None = None,
    strategies: Mapping[str, Callable[..., Strategy]] = STRATEGIES,
    alert_sender: AlertSender | None = None,
    google: GoogleSignIn | None = None,
    fixture_identity: bool = False,
    emergency_stop: Callable[[], bool] = emergency_stop_active,
    credential_cipher: CredentialCipher | None = None,
    paper_validator: Callable[[PaperCredentials], Awaitable[PaperAccountIdentity]]
    | None = None,
    paper_provider_factory: PaperProviderFactory = paper_provider,
    contact_directory: ContactDirectory | None = None,
    mail_transport: MailTransport | None = None,
    admission: AdmissionPolicy | None = None,
    snaptrade_factory: SnapTradeFactory | None = None,
) -> FastAPI:
    if fixture_identity and os.environ.get("VERCEL"):
        raise AuthConfigurationError("Fixture identity is refused when hosted")

    service_clock = clock or (lambda: datetime.now(UTC))
    cipher = credential_cipher
    if cipher is None:
        try:
            cipher = CredentialCipher.from_environment()
        except CredentialUnavailableError:
            cipher = None
    validate_paper = paper_validator or validate_paper_credentials
    policy = admission or AdmissionPolicy.from_environment()
    database = Database(database_url, service_clock)
    users = UserStore(database)
    if fixture_identity:
        users.provision_fixture_user()
    sources = dict(configured_providers or {})
    if type(provider) is FixturePortfolioProvider:
        sources.setdefault("fixture", provider)
    exec_settings = (
        execution_settings
        if execution_settings is not None
        else create_execution_settings()
    )
    schwab_conf = (
        schwab_settings if schwab_settings is not None else create_schwab_settings()
    )

    schwab_transport = (
        SchwabOAuthTransport(schwab_conf, context="Schwab Trader API")
        if schwab_conf is not None
        else None
    )
    market_data = market_data_provider or FixtureMarketDataProvider()
    execution = (
        execution_provider
        if execution_provider is not None
        else FixtureExecutionProvider(clock=service_clock)
    )
    resolve_submission_validator(provider, execution, submission_validator)
    calendar = market_calendar or default_market_calendar(market_data)
    # Schedules may also run a saved rule set through the one rules engine.
    job_strategies = {**strategies, RULES_STRATEGY: RulesStrategy}
    recover_on_reads = submission_service is None

    def alert_sender_for(db: ScopedDatabase) -> AlertSender | None:
        # The deployment's own channel stays the owner's; everyone else gets
        # only their verified sign-in address, and only after opting in.
        if db.is_legacy_owner and alert_sender is not None:
            return alert_sender
        if mail_transport is None or contact_directory is None:
            return None
        preferences = preferences_for(database, db.user_id)
        reference = preferences.verified_destination_ref
        user = users.get(db.user_id)
        if not preferences.email_alerts_enabled or reference is None or user is None:
            return None
        return VerifiedEmailSender(
            mail_transport,
            contact_directory,
            user.subject,
            reference,
            preferences.destination_since,
        )

    def build_services(db: ScopedDatabase) -> UserServices:
        # Server-configured providers and the Schwab link belong to the desk
        # owner until each user links their own accounts.
        owner = db.is_legacy_owner
        user_sources = (
            {k: v for k, v in sources.items() if k != "alpaca"} if owner else {}
        )
        connections = ConnectionStore(db)
        paper = PaperConnectionResolver(
            connections, db.user_id, cipher, paper_provider_factory
        )
        registry = (
            ProviderRegistry(connections, user_sources, paper)
            if user_sources or not owner or cipher is not None
            else None
        )
        effective_provider = registry or provider
        readiness = (
            schwab_readiness_service
            if schwab_readiness_service is not None and owner
            else SchwabReadinessService(
                db,
                schwab_transport if owner else None,
                exec_settings,
                schwab_conf if owner else None,
            )
        )
        refresh = PortfolioRefreshService(effective_provider, db, service_clock)
        validator = resolve_submission_validator(
            effective_provider, execution, submission_validator
        )
        settings = TradingSettingsService(db, service_clock)
        trading_guard = TradingGuard(db, settings, emergency_stop)
        mcp_auth = (
            mcp_auth_service
            if mcp_auth_service is not None
            else McpAuthorizationService(db, clock=service_clock)
        )
        drafts = (
            draft_service
            if draft_service is not None
            else OrderDraftService(db, market_data, service_clock, trading_guard)
        )

        def execution_for_account(account_id: str) -> ExecutionProvider:
            route = connections.account_route(account_id)
            if (
                route is None
                or not route.active
                or not route.included
                or not route.trade_enabled
                or is_read_only(route.environment)
            ):
                raise TradingValidationError(
                    "account_route_unavailable",
                    "The account is not enabled for trading",
                )
            if route.provider_route == "fixture":
                return execution
            if route.provider_route == "alpaca":
                try:
                    alpaca = paper.provider(route)
                except ProviderError:
                    raise TradingValidationError(
                        "account_route_unavailable",
                        "The account connection requires relinking",
                    ) from None

                def dispatch_guard(command):
                    if connections.account_route(account_id) != route:
                        raise TradingValidationError(
                            "account_route_unavailable",
                            "The account connection changed",
                        )
                    decision = trading_guard.evaluate(
                        TradeIntent(
                            command.account_id,
                            command.symbol,
                            command.asset_class,
                            command.side,
                            command.order_type,
                            command.quantity,
                            command.limit_price,
                            command.guard_bid_price,
                            command.guard_ask_price,
                            command.guard_last_price,
                        )
                    )
                    if not decision.allowed:
                        raise TradingValidationError(
                            decision.violations[0].code,
                            decision.violations[0].message,
                        )

                return alpaca.execution_provider(
                    account_id,
                    route.upstream_account_id,
                    dispatch_guard=dispatch_guard,
                    clock=service_clock,
                    cancel_dispatch=lambda dispatch: connections.dispatch_cancellation(
                        route, dispatch
                    ),
                    submit_dispatch=lambda dispatch: connections.dispatch_submission(
                        route, dispatch
                    ),
                )
            raise TradingValidationError(
                "execution_unsupported", "This account cannot submit orders"
            )

        async def validate_submission(draft, now):
            route = connections.account_route(draft.account_id)
            if route is not None and route.provider_route == "alpaca":
                try:
                    alpaca = paper.provider(route)
                except ProviderError:
                    alpaca = None
                if alpaca is None or not isinstance(
                    market_data, AlpacaMarketDataProvider
                ):
                    raise TradingValidationError(
                        "trading_state_unavailable",
                        "Current trading state is unavailable",
                    )
                return await AlpacaTradingPolicy(
                    connections, alpaca, market_data, trading_guard, service_clock
                )(draft, now)
            return await validator(draft, now)

        direct_schwab = None
        if owner:
            direct_schwab = direct_schwab_orders
            if direct_schwab is None and schwab_transport is not None:
                direct_schwab = DirectSchwabOrders(db, schwab_transport)
        order_reader = order_read_provider
        if order_reader is None and type(execution) is FixtureExecutionProvider:
            order_reader = execution
        if order_read_provider is None and cipher is not None:
            order_reader = AccountOrderReader(db, paper, order_reader)
        submission = (
            submission_service
            if submission_service is not None
            else OrderSubmissionService(
                db,
                execution,
                service_clock,
                validate_submission,
                trading_guard,
                mcp_auth_service=mcp_auth,
                provider_for_account=execution_for_account,
                open_order_reader=(
                    order_reader if isinstance(order_reader, OpenOrderReader) else None
                ),
            )
        )
        cancellation = (
            cancellation_service
            if cancellation_service is not None
            else OrderCancellationService(
                db,
                execution,
                service_clock,
                provider_for_account=execution_for_account,
            )
        )
        cancellation_requests = (
            cancellation_request_service
            if cancellation_request_service is not None
            else OrderCancellationRequestService(
                db,
                execution,
                service_clock,
                provider_for_account=execution_for_account,
            )
        )
        reconciliation = (
            OrderReconciliationService(db, order_reader, service_clock)
            if order_reader is not None
            else None
        )

        def recover_orders() -> None:
            if not recover_on_reads:
                return
            try:
                recover_stranded_submissions(db, service_clock())
            except SubmissionLockError as error:
                raise HTTPException(
                    status_code=503, detail="Order recovery is unavailable"
                ) from error

        mandates = MandateService(db)
        runner = MandateRunner(
            db, mandates, market_data, drafts, submission, service_clock
        )
        desk_jobs = DeskJobStore(db, job_strategies)
        alerts = DeskAlerts(db, resolve_sender=lambda: alert_sender_for(db))
        scheduler = DeskScheduler(
            db,
            desk_jobs,
            calendar,
            service_clock,
            refresh=refresh,
            mandates=mandates,
            runner=runner,
            reconciliation=reconciliation,
            bar_provider=daily_bar_provider if owner else None,
            alerts=alerts,
        )
        return UserServices(
            db=db,
            sources=user_sources,
            provider=effective_provider,
            connections=connections,
            registry=registry,
            refresh=refresh,
            overview=OverviewService(db),
            readiness=readiness,
            direct_schwab=direct_schwab,
            settings=settings,
            drafts=drafts,
            submission=submission,
            cancellation=cancellation,
            cancellation_requests=cancellation_requests,
            imported_cancellations=CancellationService(
                connections, execution_for_account, service_clock
            ),
            mcp_auth=mcp_auth,
            reconciliation=reconciliation,
            recover_orders=recover_orders,
            mandates=mandates,
            runner=runner,
            pilots=PilotScheduleStore(db),
            desk_jobs=desk_jobs,
            alerts=alerts,
            scheduler=scheduler,
            bots=BotTokenStore(db),
            memos=MemoStore(db),
        )

    built: dict[tuple[str, bool], UserServices] = {}
    # Fixture mode stays offline: saved keys load only for a local stand-in.
    offline = (
        "fixture" in sources
        and snaptrade_factory is None
        and snaptrade_api_stub() is None
    )
    snaptrade_cipher = None if offline else cipher
    stored_snaptrade = StoredSnapTrade(
        snaptrade_cipher,
        snaptrade_factory or SnapTradeProvider,
        sources.get("snaptrade"),
    )
    building = threading.Lock()

    def services_for(user_id: str) -> UserServices:
        # One bundle per user, so in-process order locks are shared by requests.
        db = database.for_user(user_id)
        with building:
            key = (db.user_id, db.is_legacy_owner)
            if key not in built:
                built[key] = build_services(db)
            bundle = built[key]
        stored_snaptrade.sync(db, bundle.sources, bundle.registry)
        return bundle

    async def run_user(
        user_id: str, day: MarketDay, now: datetime, may_start: MayStart, trading: bool
    ) -> dict[str, object]:
        return await services_for(user_id).scheduler.tick(
            may_start=may_start, sync_bars=False, trading=trading
        )

    cursor = DispatchCursorStore(database)
    # Longer than the hosted 60 second cutoff, so a killed sync is retried.
    BAR_SYNC_LEASE = timedelta(seconds=90)

    async def sync_market_data(
        day: MarketDay, now: datetime, may_start: MayStart
    ) -> str | None:
        premarket = datetime.combine(day.today, PREMARKET, MARKET_TIME_ZONE)
        if daily_bar_provider is None or now < premarket:
            return None
        claim = cursor.claim_bar_sync(day.today, BAR_SYNC_LEASE)
        if claim == "done":
            return None
        if claim == "busy":
            return "busy"
        try:
            result = await asyncio.to_thread(
                backfill_daily_bars,
                database,
                daily_bar_provider,
                day.previous - BAR_LOOKBACK,
                day.previous,
                keep_going=may_start,
            )
        except Exception as error:
            cursor.release_bar_sync()
            # Recorded only: the owner's own run delivers it within its budget.
            alert_owner(day.today, "sync_bars", type(error).__name__)
            raise
        if not result.complete:
            cursor.release_bar_sync()
            return "deferred"
        if result.missing_symbols:
            cursor.release_bar_sync()
            alert_owner(day.today, "sync_bars", "missing_bars")
            return "incomplete"
        cursor.finish_bar_sync(day.today)
        return "ok"

    def alert_owner(today: date, job: str, code: str) -> DeskAlerts | None:
        # Deployment-wide failures go to the owner, if their desk would have run.
        owner = users.legacy_owner()
        eligible = EligibleDeskUsers(database, policy)
        if owner is None or not eligible.still_eligible(owner.id):
            return None
        alerts = services_for(owner.id).alerts
        alerts.raise_alert(today, job, "", "failed", code)
        return alerts

    async def calendar_outage(today: date) -> None:
        # No desk runs on this tick, so deliver now.
        alerts = alert_owner(today, "tick", CALENDAR_UNAVAILABLE)
        if alerts is not None:
            await alerts.deliver(today)

    dispatcher = DeskDispatcher(
        calendar=calendar,
        clock=service_clock,
        users=EligibleDeskUsers(database, policy),
        cursor=cursor,
        run_user=run_user,
        sync_market_data=sync_market_data,
        calendar_unavailable=calendar_outage,
    )

    # Other users recover their own submissions on their first order read.
    startup_owner = users.legacy_owner()
    if recover_on_reads and startup_owner is not None and startup_owner.enabled:
        recover_stranded_submissions(
            database.for_user(startup_owner.id), service_clock()
        )

    svc = current_services
    owner_orders_environment = (
        "live"
        if any(
            getattr(source, "trading_environment", None) == "live"
            for source in sources.values()
        )
        else "paper"
    )

    def trading_settings_view(services: UserServices) -> dict[str, object]:
        return {
            **settings_dict(services.settings.get(), emergency_stop=emergency_stop()),
            "orders_environment": (
                owner_orders_environment if services.db.is_legacy_owner else "paper"
            ),
        }

    def draft_response(draft: OrderDraft) -> dict[str, object]:
        result = draft.to_dict()
        route = svc().connections.account_route(draft.account_id)
        if route is not None and route.provider_route == "alpaca":
            result["execution_environment"] = route.environment
        return result

    app = FastAPI(title="Portfolio Dashboard API", dependencies=[Depends(bind_request)])
    app.state.services_for = services_for
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173"],
        allow_methods=["GET", "POST"],
        allow_headers=["Authorization", "Content-Type"],
    )
    install_auth(
        app,
        users=users,
        bot_tokens=BotTokenAuthenticator(database),
        cron_secret=cron_secret,
        google=google,
        sessions=BrowserSessionStore(database),
        admission=policy,
    )
    register_bot_token_routes(app, lambda: svc().bots)
    register_desk_preference_routes(
        app,
        lambda: svc().db,
        users,
        contact_directory,
    )
    register_memo_routes(app, lambda: svc().memos)
    register_mandate_routes(app, svc)
    register_desk_job_routes(app, svc, dispatcher.tick, dispatcher.tick_user)
    register_desk_view_routes(app, svc, strategies)

    @app.post("/api/connections/snaptrade/portal")
    async def snaptrade_portal(
        broker: str | None = None, reconnect: str | None = None
    ) -> dict[str, str]:
        source = svc().sources.get("snaptrade")
        if not isinstance(source, SnapTradeProvider):
            raise HTTPException(status_code=503, detail="SnapTrade is not configured")
        if broker not in (None, "SCHWAB", "FIDELITY"):
            raise HTTPException(status_code=422, detail="Unsupported brokerage")
        try:
            return {
                "url": await source.connection_portal_url(
                    broker=broker, reconnect=reconnect
                )
            }
        except ProviderError as error:
            raise HTTPException(status_code=503, detail=str(error)) from None

    @app.put(
        "/api/connections/snaptrade/setup",
        dependencies=[Depends(require_browser)],
    )
    async def save_snaptrade_setup(request: SnapTradeKeysRequest) -> dict[str, object]:
        user = svc()
        if not user.db.is_legacy_owner:
            raise HTTPException(403, "Only the desk owner can set up SnapTrade")
        if snaptrade_cipher is None or user.registry is None:
            raise HTTPException(503, "Saving keys is not available on this server")
        settings = SnapTradeSettings(
            client_id=request.client_id.strip(),
            consumer_key=request.consumer_key.strip(),
        )
        if not settings.client_id or not settings.consumer_key:
            raise HTTPException(422, "Enter a valid key ID and secret")
        try:
            candidate = (snaptrade_factory or SnapTradeProvider)(settings)
            await candidate.connection_accounts()
        except (ProviderAuthenticationError, ProviderAuthorizationError):
            raise HTTPException(422, "SnapTrade did not accept these keys") from None
        except ProviderError:
            raise HTTPException(
                503, "SnapTrade could not be reached; nothing was saved"
            ) from None
        await asyncio.to_thread(save_settings, user.db, snaptrade_cipher, settings)
        stored_snaptrade.sync(user.db, user.sources, user.registry)
        return {"configured": "snaptrade" in user.sources, "saved": True}

    @app.post("/api/connections/{provider_route}")
    async def connect_provider(provider_route: str) -> dict[str, object]:
        source = svc().sources.get(provider_route)
        if source is None:
            raise HTTPException(status_code=503, detail="Provider is not configured")
        try:
            accounts = await source.list_accounts()
        except ProviderError as error:
            raise HTTPException(status_code=503, detail=str(error)) from None
        if isinstance(source, SnapTradeProvider):
            try:
                discovered = await source.connection_accounts()
            except ProviderError as error:
                raise HTTPException(status_code=503, detail=str(error)) from None
            known_status = {
                f"snaptrade:{external_id}": active
                for external_id, active, _ in discovered
            }
            for route in svc().connections.account_routes():
                if (
                    route.provider_route == "snaptrade"
                    and route.active
                    and not known_status.get(route.connection_id, False)
                ):
                    await asyncio.to_thread(
                        svc().connections.disconnect_connection, route.connection_id
                    )
            account_ids = {account.id for account in accounts}
            seen: set[str] = set()
            existing = {
                route.connection_id for route in svc().connections.account_routes()
            }
            for external_id, active, ids in discovered:
                connection_id = f"snaptrade:{external_id}"
                selected = account_ids.intersection(ids)
                if seen.intersection(selected):
                    raise HTTPException(
                        status_code=503, detail="Ambiguous account connection"
                    )
                seen.update(selected)
                if connection_id not in existing:
                    svc().connections.save_connection(
                        connection_id,
                        "snaptrade",
                        "live",
                        "server_env:snaptrade",
                        active,
                    )
                for account_id in selected:
                    if svc().connections.account_route(account_id) is None:
                        svc().connections.save_account_route(
                            account_id, connection_id, account_id
                        )
        else:
            environment = "fixture" if provider_route == "fixture" else "live"
            reference = (
                "fixture"
                if provider_route == "fixture"
                else f"server_env:{provider_route}"
            )
            try:
                svc().connections.save_connection(
                    provider_route, provider_route, environment, reference, True
                )
            except ConnectionBusyError:
                raise
            except ValueError:
                raise HTTPException(
                    status_code=409,
                    detail="Connection environment differs; use a separate database",
                ) from None
            for account in accounts:
                account_id = account.id
                if svc().connections.account_route(account_id) is None:
                    svc().connections.save_account_route(
                        account_id, provider_route, account.id
                    )
        return {"accounts": [account.to_dict() for account in accounts]}

    @app.post("/api/connections/{connection_id}/reactivate")
    async def reactivate_connection(connection_id: str) -> dict[str, object]:
        routes = [
            route
            for route in svc().connections.account_routes()
            if route.connection_id == connection_id
        ]
        if not routes or not connection_id.startswith("snaptrade:"):
            raise HTTPException(status_code=404, detail="Connection not found")
        source = svc().sources.get("snaptrade")
        if not isinstance(source, SnapTradeProvider):
            raise HTTPException(status_code=503, detail="SnapTrade is not configured")
        try:
            discovered = await source.connection_accounts()
        except ProviderError as error:
            raise HTTPException(status_code=503, detail=str(error)) from None
        matches = [
            (active, ids)
            for external_id, active, ids in discovered
            if f"snaptrade:{external_id}" == connection_id
        ]
        if (
            len(matches) != 1
            or not matches[0][0]
            or any(route.upstream_account_id not in matches[0][1] for route in routes)
        ):
            raise HTTPException(
                status_code=409,
                detail="Connection is not authorized or its accounts have changed",
            )
        svc().connections.save_connection(
            connection_id, "snaptrade", "live", "server_env:snaptrade", True
        )
        return {"status": "connected", "trade_permission": "disabled"}

    async def validated_paper_keys(
        request: PaperKeysRequest,
    ) -> tuple[CredentialCipher, PaperCredentials, PaperAccountIdentity]:
        if cipher is None:
            raise HTTPException(503, "Account linking is not configured")
        try:
            credentials = parse_paper_credentials(request.api_key, request.secret_key)
            identity = await validate_paper(credentials)
        except PaperCredentialRejectedError:
            raise HTTPException(
                422,
                "Alpaca rejected these keys. Use keys from a paper trading account.",
            ) from None
        except PaperLinkRateLimitedError:
            raise HTTPException(
                429, "Alpaca is limiting requests; try again shortly"
            ) from None
        except PaperLinkUnavailableError:
            raise HTTPException(
                503, "Alpaca paper trading is unavailable; try again later"
            ) from None
        return cipher, credentials, identity

    def linked_summary(route: AccountRoute | None) -> dict[str, object]:
        if route is None:
            raise HTTPException(404, "Connection not found")
        stored = load_stored_account(svc().db, route.account_id)
        return {"connection": connection_summary(route, stored, "Alpaca paper account")}

    @app.post(
        "/api/connections/alpaca/paper",
        status_code=201,
        dependencies=[Depends(require_browser)],
    )
    async def link_alpaca_paper(request: PaperKeysRequest) -> dict[str, object]:
        key, credentials, identity = await validated_paper_keys(request)
        user = svc()

        def encrypt(connection_id: str):
            binding = credential_binding(
                user.user_id, connection_id, identity.upstream_account_id
            )
            return key.encrypt(binding, credentials)

        try:
            route = await asyncio.to_thread(
                user.connections.link_paper_account,
                identity.upstream_account_id,
                encrypt,
            )
        except CredentialConflictError as error:
            raise HTTPException(409, str(error)) from None
        return linked_summary(route)

    @app.put(
        "/api/connections/{connection_id}/credentials",
        dependencies=[Depends(require_browser)],
    )
    async def replace_connection_credentials(
        connection_id: str, request: ReplacePaperKeysRequest
    ) -> dict[str, object]:
        user = svc()
        if not any(
            route.connection_id == connection_id and route.provider_route == "alpaca"
            for route in user.connections.account_routes()
        ):
            raise HTTPException(404, "Connection not found")
        key, credentials, identity = await validated_paper_keys(request)

        def encrypt(connection_id: str):
            binding = credential_binding(
                user.user_id, connection_id, identity.upstream_account_id
            )
            return key.encrypt(binding, credentials)

        try:
            route = await asyncio.to_thread(
                user.connections.store_credentials,
                connection_id,
                request.version,
                identity.upstream_account_id,
                encrypt,
            )
        except CredentialConflictError as error:
            raise HTTPException(409, str(error)) from None
        return linked_summary(route)

    @app.post("/api/connections/{connection_id}/disconnect")
    async def disconnect_connection(connection_id: str) -> dict[str, object]:
        if not await asyncio.to_thread(
            svc().connections.disconnect_connection, connection_id
        ):
            raise HTTPException(status_code=404, detail="Connection not found")
        return {"status": "disconnected", "remote_revoked": False}

    @app.get("/api/connections")
    async def list_connections() -> dict[str, object]:
        routes = svc().connections.account_routes()
        configured = {
            "alpaca_paper": cipher is not None,
            **{key: key in svc().sources for key in ("snaptrade", "fixture")},
        }
        owner = svc().db.is_legacy_owner
        snaptrade_setup = {
            "can_edit": owner
            and snaptrade_cipher is not None
            and svc().registry is not None,
            "saved": owner and stored_revision(svc().db) is not None,
        }
        return {
            "configured": configured,
            "snaptrade_setup": snaptrade_setup,
            "options": connection_options(
                paper_linking=configured["alpaca_paper"],
                snaptrade=configured["snaptrade"],
                snaptrade_can_edit=snaptrade_setup["can_edit"],
                owner=owner,
                fixture=configured["fixture"],
            ),
            "accounts": [
                connection_summary(
                    route, load_stored_account(svc().db, route.account_id)
                )
                for route in routes
            ],
        }

    @app.put("/api/accounts/{account_id}/connection-settings")
    async def update_account_connection(
        account_id: str, request: UpdateAccountConnectionRequest
    ) -> dict[str, object]:
        renaming = "nickname" in request.model_fields_set
        chosen = [request.included is not None, request.trade_enabled is not None]
        if sum(chosen) + renaming != 1:
            raise HTTPException(status_code=422, detail="Change exactly one setting")
        if renaming:
            # A nickname is only a display name; an empty one restores the broker's.
            nickname = " ".join((request.nickname or "").split()) or None
            changed = await asyncio.to_thread(
                svc().connections.rename_account,
                account_id,
                request.version,
                nickname,
            )
            if not changed:
                raise HTTPException(
                    status_code=409, detail="Connection changed; refresh and try again"
                )
            return {"account_id": account_id}
        try:
            changed = await asyncio.to_thread(
                svc().connections.change_account_settings,
                account_id,
                request.version,
                included=request.included,
                trade_enabled=request.trade_enabled,
            )
        except ReadOnlyAccountError as error:
            raise HTTPException(status_code=422, detail=str(error)) from None
        if not changed:
            raise HTTPException(
                status_code=409, detail="Connection changed; refresh and try again"
            )
        return {"account_id": account_id}

    @app.get("/api/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/overview")
    async def get_overview(
        scope: Literal["real", "paper", "sample"] | None = None,
    ) -> dict[str, object]:
        overview = svc().overview.get_overview(scope)
        return {"overview": overview.to_dict()}

    @app.get("/api/overview/history")
    async def get_overview_history(
        scope: Literal["real", "paper", "sample"] | None = None,
    ) -> dict[str, object]:
        history = svc().overview.get_history(scope)
        return {"history": [point.to_dict() for point in history.points]}

    @app.get("/api/accounts")
    async def list_accounts() -> dict[str, list[dict[str, str | bool]]]:
        view = read_portfolio_view(svc().db, included_only=True, scope=ALL_SCOPES)
        routes = {
            route.account_id: route for route in svc().connections.account_routes()
        }
        return {
            "accounts": [
                {
                    **account.to_dict(),
                    "scope": portfolio_scope(routes[account.account.id].environment),
                    "read_only": is_read_only(routes[account.account.id].environment),
                }
                for account in view.accounts
            ]
        }

    @app.get("/api/accounts/{account_id}/positions")
    async def list_positions(account_id: str) -> dict[str, object]:
        positions = load_positions(svc().db, account_id)
        if positions is None:
            raise HTTPException(status_code=404, detail="Account not found")
        return {"positions": [position.to_dict() for position in positions]}

    @app.get("/api/accounts/{account_id}")
    async def get_account(account_id: str) -> dict[str, object]:
        account = account_detail(svc().db, account_id)
        if account is None:
            raise HTTPException(status_code=404, detail="Account not found")
        return {"account": account.to_dict()}

    @app.get("/api/accounts/{account_id}/daily-values")
    async def list_daily_values(account_id: str) -> dict[str, object]:
        values = daily_values(svc().db, account_id)
        if values is None:
            raise HTTPException(status_code=404, detail="Account not found")
        return {"daily_values": [value.to_dict() for value in values]}

    @app.get("/api/trading/status")
    async def trading_status() -> dict[str, object]:
        return {
            "providers": [health.to_dict() for health in provider_health(svc().db)],
            "accounts": [
                capability.to_dict() for capability in current_capabilities(svc().db)
            ],
        }

    @app.get("/api/trading/settings")
    async def trading_settings() -> dict[str, object]:
        return {"settings": trading_settings_view(svc())}

    @app.put("/api/trading/settings")
    async def update_trading_settings(
        request: UpdateTradingSettingsRequest,
    ) -> dict[str, object]:
        svc().settings.replace(**request.model_dump())
        return {"settings": trading_settings_view(svc())}

    @app.get("/api/accounts/{account_id}/capabilities")
    async def account_capabilities(account_id: str) -> dict[str, object]:
        capability = account_capability(svc().db, account_id)
        if capability is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "account_not_found", "message": "Account not found"},
            )
        return {"capability": capability.to_dict()}

    @app.get("/api/schwab/mapping")
    async def list_schwab_mappings() -> dict[str, object]:
        return {
            "mappings": [
                mapping.to_dict() for mapping in list_schwab_account_mappings(svc().db)
            ]
        }

    @app.get("/api/schwab/mapping/candidates")
    async def list_schwab_candidates(
        account_id: Annotated[str, Query(min_length=1)],
    ) -> dict[str, object]:
        try:
            candidates = await svc().readiness.list_candidates_for_account(account_id)
            return {
                "account_id": account_id,
                "candidates": [candidate.to_dict() for candidate in candidates],
            }
        except Exception as exc:
            raise _schwab_mapping_error(exc) from exc

    @app.get("/api/schwab/mapping/{account_id}")
    async def get_schwab_mapping(account_id: str) -> dict[str, object]:
        mapping = get_schwab_account_mapping(svc().db, account_id)
        if mapping is None:
            raise HTTPException(
                status_code=404,
                detail="No Schwab mapping exists for this portfolio account",
            )
        return {"mapping": mapping.to_dict()}

    @app.post("/api/schwab/mapping/{account_id}")
    async def save_schwab_mapping(
        account_id: str, request: SaveSchwabMappingRequest
    ) -> dict[str, object]:
        try:
            mapping = await svc().readiness.save_verified_mapping(
                account_id=account_id,
                candidate_id=request.candidate_id,
                confirmed=request.confirmed,
            )
            return {"mapping": mapping.to_dict()}
        except Exception as exc:
            raise _schwab_mapping_error(exc) from exc

    @app.delete("/api/schwab/mapping/{account_id}")
    async def delete_schwab_mapping(account_id: str) -> dict[str, object]:
        deleted = delete_schwab_account_mapping(svc().db, account_id)
        if not deleted:
            raise HTTPException(
                status_code=404,
                detail="No Schwab mapping exists for this portfolio account",
            )
        return {"deleted": True, "account_id": account_id}

    @app.get("/api/schwab/readiness")
    async def all_schwab_readiness() -> dict[str, object]:
        readiness_list = await svc().readiness.check_all_readiness()
        return {"readiness": [r.to_dict() for r in readiness_list]}

    @app.get("/api/schwab/readiness/{account_id}")
    async def account_schwab_readiness(account_id: str) -> dict[str, object]:
        readiness = await svc().readiness.check_account_readiness(account_id)
        return {"readiness": readiness.to_dict()}

    @app.get("/api/refreshes/latest")
    async def latest_refresh() -> dict[str, object]:
        result = load_latest_refresh(svc().db)
        return {"refresh": result.to_dict() if result is not None else None}

    @app.get("/api/activity")
    async def list_activity(
        account_id: str | None = None,
        provider: str | None = None,
        transaction_type: Annotated[str | None, Query(alias="type")] = None,
        symbol: str | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> dict[str, object]:
        if start_date is not None and end_date is not None and start_date > end_date:
            raise HTTPException(
                status_code=422, detail="start_date must be on or before end_date"
            )
        activities, total = list_activities(
            svc().db,
            account_id=account_id,
            provider=provider,
            transaction_type=transaction_type,
            symbol=symbol,
            start_date=start_date,
            end_date=end_date,
            limit=limit,
            offset=offset,
        )
        return {
            "activities": [activity.to_dict() for activity in activities],
            "pagination": {"limit": limit, "offset": offset, "total": total},
        }

    @app.get("/api/instruments/search")
    async def search_instruments(query: str = "") -> dict[str, object]:
        svc()
        instruments = await market_data.search_instruments(query)
        return {"instruments": [instrument.to_dict() for instrument in instruments]}

    @app.get("/api/instruments/{instrument_id}/quote")
    async def get_quote(instrument_id: str) -> dict[str, object]:
        svc()
        quote = await market_data.get_quote(instrument_id)
        return {"quote": quote.to_dict()}

    @app.post("/api/order-drafts")
    async def create_order_draft(request: CreateOrderDraftRequest) -> dict[str, object]:
        draft = await svc().drafts.create(**request.model_dump())
        return {"draft": draft_response(draft)}

    @app.get("/api/instruments/{instrument_id}/intraday")
    async def get_intraday(
        instrument_id: str, extended_hours: bool = False
    ) -> dict[str, object]:
        svc()
        if not isinstance(market_data, IntradayMarketDataProvider):
            raise HTTPException(501, "Intraday data is not supported by this provider")
        return {
            "history": (
                await market_data.get_intraday(instrument_id, extended_hours)
            ).to_dict()
        }

    @app.get("/api/accounts/{account_id}/broker-orders")
    async def get_broker_orders(
        account_id: str,
        symbol: str = Query(min_length=1, max_length=32),
        status: Literal["open", "closed", "all"] = "all",
    ) -> dict[str, object]:
        user = svc()
        direct_schwab = user.direct_schwab
        if direct_schwab and direct_schwab.has_account(account_id):
            route = (
                await user.registry._verified_route(account_id)
                if user.registry
                else None
            )
            stored = load_stored_account(user.db, account_id)
            if (
                route is None
                or route.provider_route != "snaptrade"
                or not route.active
                or not route.included
                or stored is None
            ):
                raise HTTPException(404, "Account is unavailable")
            return {
                "history": (
                    await direct_schwab.get_orders(stored.account, symbol, status)
                ).to_dict()
            }
        broker_orders = user.provider
        if not isinstance(broker_orders, BrokerOrderProvider):
            raise HTTPException(
                501, "Broker order history is not supported by this provider"
            )
        history = (
            await broker_orders.get_broker_orders(account_id, symbol, status)
        ).to_dict()
        route = user.connections.account_route(account_id)
        if route is not None and route.provider_route == "alpaca":
            history["execution_environment"] = route.environment
        return {"history": history}

    @app.get("/api/accounts/{account_id}/unresolved-orders")
    async def unresolved_orders(account_id: str) -> dict[str, object]:
        route = svc().connections.account_route(account_id)
        if route is None or not route.active or not route.included:
            raise HTTPException(404, "Account is unavailable")
        return {
            "orders": [
                order.to_dict()
                for order in query_orders(
                    svc().db,
                    account_id=account_id,
                    states=(
                        OrderState.UNKNOWN,
                        OrderState.SUBMITTING,
                        OrderState.CANCEL_PENDING,
                    ),
                ).items
            ]
        }

    @app.get("/api/accounts/{account_id}/cancellations")
    async def unresolved_cancellations(account_id: str) -> dict[str, object]:
        route = svc().connections.account_route(account_id)
        if route is None or not route.active or not route.included:
            raise HTTPException(404, "Account is unavailable")
        return {"cancellations": svc().connections.unresolved_cancellations(account_id)}

    @app.get("/api/accounts/{account_id}/cancellation-attempts")
    async def cancellation_attempts(account_id: str) -> dict[str, object]:
        route = svc().connections.account_route(account_id)
        if route is None or not route.active or not route.included:
            raise HTTPException(404, "Account is unavailable")
        return {
            "attempts": svc().connections.cancellation_attempts(account_id),
            "events": svc().connections.cancellation_events(account_id),
        }

    @app.post("/api/accounts/{account_id}/broker-orders/{broker_order_id}/cancel")
    async def cancel_broker_order(
        account_id: str, broker_order_id: str, request: ConfirmCancellationRequest
    ) -> dict[str, str]:
        return {
            "state": await svc().imported_cancellations.cancel(
                account_id, broker_order_id, request.confirmed
            )
        }

    @app.post(
        "/api/accounts/{account_id}/broker-orders/{broker_order_id}/reconcile-cancellation"
    )
    async def reconcile_cancellation(
        account_id: str, broker_order_id: str
    ) -> dict[str, str]:
        return {
            "state": await svc().imported_cancellations.reconcile(
                account_id, broker_order_id
            )
        }

    @app.get("/api/order-drafts/{draft_id}")
    async def get_order_draft(draft_id: str) -> dict[str, object]:
        draft = order_draft(svc().db, draft_id)
        if draft is None:
            raise HTTPException(status_code=404, detail="Order draft not found")
        return {"draft": draft_response(draft)}

    @app.post("/api/order-drafts/{draft_id}/confirm")
    async def confirm_order_draft(
        draft_id: str, request: ConfirmOrderDraftRequest
    ) -> dict[str, object]:
        order = await svc().submission.confirm(
            draft_id, request.expected_fingerprint, request.confirmed
        )
        return {"order": order.to_dict()}

    @app.post("/api/order-drafts/{draft_id}/mcp-authorization")
    async def create_mcp_authorization(
        draft_id: str, request: CreateMcpAuthorizationRequest
    ) -> dict[str, object]:
        if not request.confirmed:
            raise HTTPException(
                status_code=422,
                detail="Explicit confirmation is required",
            )
        draft = order_draft(svc().db, draft_id)
        if draft is None:
            raise HTTPException(status_code=404, detail="Order draft not found")
        if draft.fingerprint != request.expected_fingerprint:
            raise HTTPException(
                status_code=409,
                detail="The reviewed draft no longer matches",
            )
        now = service_clock()
        if now > draft.expires_at:
            raise HTTPException(status_code=409, detail="Order draft has expired")
        existing = order_for_draft(svc().db, draft_id)
        if existing is not None:
            raise HTTPException(
                status_code=409,
                detail="An order has already been created for this draft",
            )
        try:
            created = svc().mcp_auth.create_authorization(
                action="submit", target_draft_id=draft_id
            )
        except McpAuthorizationError as error:
            raise HTTPException(status_code=409, detail=str(error))
        return {
            "authorization_id": created.id,
            "code": created.plaintext_code,
            "expires_at": created.expires_at.isoformat(),
            "draft": {
                "id": draft.id,
                "symbol": draft.symbol,
                "side": draft.side,
                "quantity": str(draft.quantity),
                "order_type": draft.order_type,
                "limit_price": (
                    str(draft.limit_price) if draft.limit_price is not None else None
                ),
                "fingerprint": draft.fingerprint,
            },
        }

    @app.get("/api/cancellation-requests/{request_id}")
    async def get_cancellation_request(request_id: str) -> dict[str, object]:
        req = svc().cancellation_requests.get_request(request_id)
        if req is None:
            raise HTTPException(
                status_code=404, detail="Cancellation request not found"
            )
        return {"cancellation_request": req.to_dict()}

    @app.post("/api/cancellation-requests/{request_id}/mcp-authorization")
    async def create_cancellation_mcp_authorization(
        request_id: str, request: CreateCancellationMcpAuthorizationRequest
    ) -> dict[str, object]:
        if not request.confirmed:
            raise HTTPException(
                status_code=422,
                detail="Explicit confirmation is required",
            )
        try:
            stored_req, created = svc().mcp_auth.authorize_cancellation_request(
                request_id=request_id,
                expected_fingerprint=request.expected_fingerprint,
                now=service_clock(),
            )
            return {
                "authorization_id": created.id,
                "code": created.plaintext_code,
                "expires_at": created.expires_at.isoformat(),
                "cancellation_request": stored_req.to_dict(),
            }
        except McpAuthorizationError as error:
            if error.code == "cancellation_request_not_found":
                raise HTTPException(
                    status_code=404, detail="Cancellation request not found"
                )
            raise HTTPException(status_code=409, detail=error.message)

    @app.get("/api/orders")
    async def list_orders(
        account_id: Annotated[str | None, Query(min_length=1, max_length=128)] = None,
        provider: Annotated[str | None, Query(min_length=1, max_length=64)] = None,
        symbol: Annotated[str | None, Query(min_length=1, max_length=32)] = None,
        state: Annotated[list[OrderState], Query()] = [],
        start_date: date | None = None,
        end_date: date | None = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: Annotated[str | None, Query(max_length=2048)] = None,
    ) -> dict[str, object]:
        svc().recover_orders()
        if start_date is not None and end_date is not None and start_date > end_date:
            raise HTTPException(
                status_code=422, detail="start_date must be on or before end_date"
            )
        if account_id is not None and not account_exists(svc().db, account_id):
            raise HTTPException(status_code=404, detail="Account not found")
        normalized_provider = provider.strip() if provider is not None else None
        normalized_symbol = symbol.strip().upper() if symbol is not None else None
        filters = OrderListFilters(
            account_id=account_id,
            provider=normalized_provider,
            symbol=normalized_symbol,
            states=tuple(sorted({value.value for value in state})),
            start_date=start_date,
            end_date=end_date,
        )
        try:
            after = decode_order_cursor(cursor, filters, limit, svc().db.user_id)
        except ValueError as error:
            raise HTTPException(
                status_code=422, detail="Invalid order cursor"
            ) from error
        page = query_orders(
            svc().db,
            limit=limit,
            after=after,
            account_id=account_id,
            states=tuple(OrderState(value) for value in filters.states),
            provider=normalized_provider,
            symbol=normalized_symbol,
            start_date=start_date,
            end_date=end_date,
        )
        return format_order_page_response(page, svc().reconciliation, service_clock())

    @app.get("/api/order-audit")
    async def list_order_audit(
        order_id: Annotated[str | None, Query(min_length=1, max_length=128)] = None,
        draft_id: Annotated[str | None, Query(min_length=1, max_length=128)] = None,
        account_id: Annotated[str | None, Query(min_length=1, max_length=128)] = None,
        provider: Annotated[str | None, Query(min_length=1, max_length=64)] = None,
        symbol: Annotated[str | None, Query(min_length=1, max_length=32)] = None,
        state: Annotated[list[OrderState], Query()] = [],
        start_date: date | None = None,
        end_date: date | None = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: Annotated[str | None, Query(max_length=2048)] = None,
    ) -> dict[str, object]:
        if order_id is not None and draft_id is not None:
            raise HTTPException(status_code=422, detail="Specify order_id or draft_id")
        if start_date is not None and end_date is not None and start_date > end_date:
            raise HTTPException(
                status_code=422, detail="start_date must be on or before end_date"
            )
        if order_id is not None and not order_exists(svc().db, order_id):
            raise HTTPException(status_code=404, detail="Order not found")
        if draft_id is not None and not order_draft_exists(svc().db, draft_id):
            raise HTTPException(status_code=404, detail="Order draft not found")
        if account_id is not None and not account_exists(svc().db, account_id):
            raise HTTPException(status_code=404, detail="Account not found")
        normalized_provider = provider.strip() if provider is not None else None
        normalized_symbol = symbol.strip().upper() if symbol is not None else None
        filters = OrderAuditFilters(
            order_id=order_id,
            draft_id=draft_id,
            account_id=account_id,
            provider=normalized_provider,
            symbol=normalized_symbol,
            states=tuple(sorted({value.value for value in state})),
            start_date=start_date,
            end_date=end_date,
        )
        try:
            after = decode_order_event_cursor(cursor, filters, limit, svc().db.user_id)
        except ValueError as error:
            raise HTTPException(
                status_code=422, detail="Invalid order-audit cursor"
            ) from error
        try:
            page = list_order_events(
                svc().db,
                limit=limit,
                after=after,
                order_id=order_id,
                draft_id=draft_id,
                account_id=account_id,
                provider=normalized_provider,
                symbol=normalized_symbol,
                states=filters.states,
                start_date=start_date,
                end_date=end_date,
            )
        except CorruptedAuditRecordError as error:
            raise HTTPException(
                status_code=500, detail="Order audit details are unavailable"
            ) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        return {
            "events": [event.to_dict() for event in page.items],
            "next_cursor": encode_order_event_cursor(page.next_cursor),
        }

    @app.post("/api/orders/{order_id}/refresh")
    async def refresh_order(
        order_id: str,
        request: RefreshOrderRequest = Body(default=RefreshOrderRequest()),
    ) -> dict[str, object]:
        user = svc()
        user.recover_orders()
        reconciliation = user.reconciliation
        if reconciliation is None:
            if load_order(user.db, order_id) is None:
                raise HTTPException(status_code=404, detail="Order not found")
            raise HTTPException(
                status_code=503, detail="Order reconciliation is unavailable"
            )
        try:
            result = await reconciliation.refresh(order_id, mode=request.mode)
        except ValueError as error:
            if str(error) == "Order not found":
                raise HTTPException(
                    status_code=404, detail="Order not found"
                ) from error
            raise
        return {
            "order": result.order.to_dict(),
            "refresh": {
                "status": result.status,
                "provider_read_started": result.provider_read_started,
                "next_refresh_at": (
                    result.next_refresh_at.isoformat()
                    if result.next_refresh_at is not None
                    else None
                ),
                "target_order_id": result.target_order_id,
                "server_time": result.server_time.isoformat(),
            },
        }

    @app.post("/api/orders/{order_id}/cancel/confirm")
    async def confirm_order_cancellation(
        order_id: str, request: ConfirmOrderCancellationRequest
    ) -> dict[str, object]:
        order = await svc().cancellation.cancel(
            order_id=order_id,
            expected_version=request.expected_version,
            expected_state=request.expected_state,
            confirmed=request.confirmed,
        )
        return {"order": order.to_dict()}

    @app.get("/api/orders/{order_id}")
    async def get_order(order_id: str) -> dict[str, object]:
        svc().recover_orders()
        order = load_order(svc().db, order_id)
        if order is None:
            raise HTTPException(status_code=404, detail="Order not found")
        return {"order": order.to_dict()}

    @app.post("/api/orders/{order_id}/reconcile")
    async def reconcile_order(order_id: str) -> dict[str, object]:
        if load_order(svc().db, order_id) is None:
            raise HTTPException(status_code=404, detail="Order not found")
        reconciliation = svc().reconciliation
        if reconciliation is None:
            raise HTTPException(
                status_code=503, detail="Order reconciliation is unavailable"
            )
        try:
            return {
                "order": (await reconciliation.reconcile_unknown(order_id)).to_dict()
            }
        except ValueError as error:
            if str(error) == "Order not found":
                raise HTTPException(
                    status_code=404, detail="Order not found"
                ) from error
            raise

    @app.post("/api/refresh")
    async def refresh_portfolio() -> dict[str, dict[str, object]]:
        if (
            svc().db.is_legacy_owner
            and type(provider) is FixturePortfolioProvider
            and not svc().connections.account_routes()
        ):
            await connect_provider("fixture")
        result = await svc().refresh.refresh()
        return {"refresh": result.to_dict()}

    @app.exception_handler(ConnectionBusyError)
    async def connection_busy(_: Request, error: ConnectionBusyError) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(error)})

    @app.exception_handler(InstrumentNotFoundError)
    async def instrument_not_found(
        _: Request, error: InstrumentNotFoundError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=404,
            content={"error": {"code": "instrument_not_found", "message": str(error)}},
        )

    @app.exception_handler(ProviderError)
    async def provider_error(_: Request, error: ProviderError) -> JSONResponse:
        return JSONResponse(
            status_code=_provider_status_code(error),
            content={"error": {"code": error.code, "message": str(error)}},
        )

    @app.exception_handler(_SchwabProviderHTTPException)
    async def schwab_provider_http_error(
        _: Request, error: _SchwabProviderHTTPException
    ) -> JSONResponse:
        return JSONResponse(
            status_code=error.status_code,
            content={
                "detail": error.detail,
                "error": {"code": error.provider_code, "message": error.detail},
            },
        )

    @app.exception_handler(TradingValidationError)
    async def trading_validation_error(
        _: Request, error: TradingValidationError
    ) -> JSONResponse:
        status_code = (
            404
            if error.code in {"order_not_found", "draft_not_found"}
            else 409
            if error.code in {"order_conflict", "stale_version"}
            else 422
        )
        return JSONResponse(
            status_code=status_code,
            content={"error": {"code": error.code, "message": str(error)}},
        )

    @app.exception_handler(TenantScopeError)
    async def tenant_scope_error(_: Request, error: TenantScopeError) -> JSONResponse:
        return JSONResponse(
            status_code=403,
            content={"error": {"code": "forbidden", "message": str(error)}},
        )

    @app.exception_handler(TradingSettingsError)
    async def trading_settings_error(
        _: Request, error: TradingSettingsError
    ) -> JSONResponse:
        status_code = 409 if error.code == "settings_conflict" else 422
        return JSONResponse(
            status_code=status_code,
            content={"error": {"code": error.code, "message": str(error)}},
        )

    @app.exception_handler(RequestValidationError)
    async def trading_settings_request_error(
        request: Request, error: RequestValidationError
    ) -> JSONResponse:
        if CREDENTIAL_PATHS.fullmatch(request.url.path):
            return JSONResponse(
                status_code=422, content={"detail": "Enter a valid key ID and secret"}
            )
        if request.url.path != "/api/trading/settings":
            return await request_validation_exception_handler(request, error)
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "validation_error",
                    "message": "Invalid trading settings request",
                }
            },
        )

    return app
