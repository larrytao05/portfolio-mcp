import os
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

from portfolio_mcp.connection_store import ConnectionStore, is_read_only
from portfolio_mcp.mandates import MANDATE_ENVIRONMENTS, MandateService
from portfolio_mcp.models import AccountCapabilities
from portfolio_mcp.pilot_schedules import (
    PILOT_ORDER_NOT_PERMITTED,
    PilotScheduleStore,
    pilot_order_permitted,
)
from portfolio_mcp.portfolio_risk import RISK_STATE_UNAVAILABLE, buy_violation
from portfolio_mcp.portfolio_store import account_capability
from portfolio_mcp.portfolio_store import list_positions as load_positions
from portfolio_mcp.risk_state import MARKET_TIME_ZONE, account_snapshot, risk_limits
from portfolio_mcp.schema import UserRecord
from portfolio_mcp.tenancy import ScopedDatabase
from portfolio_mcp.trading_settings_store import (
    StoredTradingSettings,
    replace_trading_settings,
    trading_settings,
)

EMERGENCY_STOP_ENV = "PORTFOLIO_EMERGENCY_STOP"
_STOP_VALUES = {"on", "true", "1"}
_RUN_VALUES = {"off", "false", "0"}


def emergency_stop_active(environment: Mapping[str, str] | None = None) -> bool:
    """Deployment-wide stop; hosted deployments stay stopped unless it is set off."""
    source = os.environ if environment is None else environment
    raw = source.get(EMERGENCY_STOP_ENV)
    if raw is None or not raw.strip():
        return bool(source.get("VERCEL"))
    value = raw.strip().lower()
    return value in _STOP_VALUES or value not in _RUN_VALUES


_pilot_submission: ContextVar[tuple[str, str] | None] = ContextVar(
    "pilot_submission", default=None
)


@contextmanager
def pilot_submission(pilot_id: str, draft_id: str) -> Iterator[None]:
    """Marks every guard check made while one pilot draft is being submitted."""
    token = _pilot_submission.set((pilot_id, draft_id))
    try:
        yield
    finally:
        _pilot_submission.reset(token)


class TradingSettingsError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class TradingSettingsService:
    def __init__(
        self,
        database: ScopedDatabase,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._database = database
        self._clock = clock or (lambda: datetime.now(UTC))

    def get(self) -> StoredTradingSettings:
        return trading_settings(self._database)

    def replace(
        self,
        *,
        live_trading_enabled: bool,
        kill_switch_active: bool,
        max_order_shares: str | None,
        max_order_notional_usd: str | None,
        version: int,
        pilot_only: bool | None = None,
    ) -> StoredTradingSettings:
        """pilot_only left out keeps its saved value, so no caller lifts it unasked."""
        shares = _limit(max_order_shares, "max_order_shares")
        notional = _limit(max_order_notional_usd, "max_order_notional_usd")
        if live_trading_enabled and (shares is None or notional is None):
            raise TradingSettingsError(
                "validation_error",
                "Positive share and USD-notional limits are required to enable trading",
            )
        saved = replace_trading_settings(
            self._database,
            live_trading_enabled=live_trading_enabled,
            kill_switch_active=kill_switch_active,
            max_order_shares=shares,
            max_order_notional_usd=notional,
            expected_version=version,
            updated_at=_utc_now(self._clock),
            pilot_only=self.get().pilot_only if pilot_only is None else pilot_only,
        )
        if saved is None:
            raise TradingSettingsError(
                "settings_conflict", "Trading settings changed; reload and try again"
            )
        return saved


def settings_dict(
    settings: StoredTradingSettings, *, emergency_stop: bool = False
) -> dict[str, object]:
    if emergency_stop:
        state = "Emergency stop active"
    elif not settings.live_trading_enabled:
        state = "Trading blocked"
    elif settings.kill_switch_active:
        state = "Enabled but kill switch active"
    elif settings.pilot_only:
        state = "Pilot order only"
    else:
        state = "Trading enabled"
    return {
        "live_trading_enabled": settings.live_trading_enabled,
        "kill_switch_active": settings.kill_switch_active,
        "pilot_only": settings.pilot_only,
        "max_order_shares": (
            str(settings.max_order_shares)
            if settings.max_order_shares is not None
            else None
        ),
        "max_order_notional_usd": (
            str(settings.max_order_notional_usd)
            if settings.max_order_notional_usd is not None
            else None
        ),
        "updated_at": settings.updated_at.isoformat() if settings.updated_at else None,
        "version": settings.version,
        "effective_state": state,
        "emergency_stop_active": emergency_stop,
        "block_reasons": [
            {"code": violation.code, "message": violation.message}
            for violation in settings_violations(settings, emergency_stop)
        ],
    }


def settings_violations(
    settings: StoredTradingSettings, emergency_stop: bool
) -> list["GuardViolation"]:
    violations = []
    if emergency_stop:
        violations.append(
            GuardViolation(
                "emergency_stop_active", "Trading is stopped for this deployment."
            )
        )
    if not settings.live_trading_enabled:
        violations.append(
            GuardViolation("trading_disabled", "Order submission is disabled.")
        )
    if settings.kill_switch_active:
        violations.append(
            GuardViolation("kill_switch_active", "The kill switch is active.")
        )
    if settings.pilot_only:
        violations.append(
            GuardViolation(
                "pilot_only", "Trading is limited to the approved pilot order."
            )
        )
    return violations


def _limit(value: str | None, field: str) -> Decimal | None:
    if value is None:
        return None
    try:
        parsed = Decimal(value)
    except (InvalidOperation, ValueError) as error:
        raise TradingSettingsError(
            "validation_error", f"{field} must be numeric"
        ) from error
    if not parsed.is_finite() or parsed <= 0 or parsed.adjusted() > 12:
        raise TradingSettingsError(
            "validation_error", f"{field} must be a positive limit"
        )
    exponent = parsed.as_tuple().exponent
    if isinstance(exponent, int) and -exponent > 8:
        raise TradingSettingsError(
            "validation_error", f"{field} has too much precision"
        )
    return parsed


def _utc_now(clock: Callable[[], datetime]) -> datetime:
    value = clock()
    if value.tzinfo is None:
        raise ValueError("Clock must return a timezone-aware timestamp")
    return value.astimezone(UTC)


RISK_MESSAGES = {
    "daily_loss_limit_reached": "The daily loss limit has halted new buys.",
    "drawdown_limit_reached": "The drawdown breaker has halted new buys.",
    "position_cap_exceeded": "Order would exceed the position cap.",
    "risk_state_unavailable": "Current account risk state is unavailable.",
}


@dataclass(frozen=True)
class TradeIntent:
    account_id: str
    symbol: str
    asset_class: str
    side: str
    order_type: str
    quantity: Decimal
    limit_price: Decimal | None
    bid_price: Decimal | None
    ask_price: Decimal | None
    last_price: Decimal | None
    draft_id: str | None = None
    external_buy_notional: Decimal = Decimal("0")
    pilot_id: str | None = None


@dataclass(frozen=True)
class GuardViolation:
    code: str
    message: str


@dataclass(frozen=True)
class GuardDecision:
    violations: tuple[GuardViolation, ...]
    estimated_notional: Decimal | None

    @property
    def allowed(self) -> bool:
        return not self.violations


class TradingGuard:
    def __init__(
        self,
        database: ScopedDatabase,
        settings_service: TradingSettingsService,
        emergency_stop: Callable[[], bool] = emergency_stop_active,
    ) -> None:
        self._database = database
        self._emergency_stop = emergency_stop
        self._connections = ConnectionStore(database)
        self._settings_service = settings_service
        self._pilots = PilotScheduleStore(database)
        self._mandates = MandateService(database)

    def evaluate(self, intent: TradeIntent) -> GuardDecision:
        submitting = _pilot_submission.get()
        if intent.pilot_id is None and submitting is not None:
            intent = replace(intent, pilot_id=submitting[0], draft_id=submitting[1])
        settings = self._settings_service.get()
        violations = [
            *(
                violation
                for violation in settings_violations(settings, self._emergency_stop())
                if violation.code != "pilot_only"
            ),
            *self._user_violations(),
            *self._route_violations(intent),
            *self._capability_violations(intent),
            *self._quantity_violations(intent),
        ]
        if self._connections.has_unresolved_cancellations(intent.account_id):
            violations.append(
                GuardViolation(
                    "cancellation_unresolved",
                    "An earlier cancellation requires reconciliation before trading.",
                )
            )
        estimated_notional = self._notional(intent)
        if estimated_notional is None:
            violations.append(
                GuardViolation(
                    "quote_unavailable", "A price is required to evaluate this order."
                )
            )
        violations.extend(self._limit_violations(settings, intent, estimated_notional))
        violations.extend(self._pilot_violations(settings, intent, estimated_notional))
        violations.extend(self._holdings_violations(intent))
        violations.extend(self._risk_violations(intent, estimated_notional))
        return GuardDecision(tuple(violations), estimated_notional)

    def _user_violations(self) -> list[GuardViolation]:
        with self._database.sessions() as session:
            user = session.get(UserRecord, self._database.user_id)
            if user is not None and user.enabled:
                return []
        return [GuardViolation("user_disabled", "This account is disabled.")]

    def _pilot_violations(
        self,
        settings: StoredTradingSettings,
        intent: TradeIntent,
        estimated_notional: Decimal | None,
    ) -> list[GuardViolation]:
        if intent.pilot_id is None:
            if not settings.pilot_only:
                return []
            return [
                GuardViolation(
                    "pilot_only", "Trading is limited to the approved pilot order."
                )
            ]
        pilot = self._pilots.get(intent.pilot_id)
        mandate = self._mandates.get(pilot.mandate_id) if pilot else None
        if (
            settings.pilot_only
            and pilot is not None
            and mandate is not None
            and pilot.attempted_at is not None
            and pilot.trading_date
            == self._database.now().astimezone(MARKET_TIME_ZONE).date()
            and pilot.draft_id in (None, intent.draft_id)
            and mandate.account_id == intent.account_id
            and mandate.environment in MANDATE_ENVIRONMENTS
            and pilot_order_permitted(
                intent.symbol, intent.side, intent.quantity, estimated_notional
            )
        ):
            return []
        return [
            GuardViolation(
                PILOT_ORDER_NOT_PERMITTED,
                "The pilot allows one single-share SPY buy on its approved date, "
                "with trading limited to the pilot.",
            )
        ]

    def _risk_violations(
        self, intent: TradeIntent, estimated_notional: Decimal | None
    ) -> list[GuardViolation]:
        limits = risk_limits(self._database)[0]
        if intent.side != "buy" or not limits.configured:
            return []
        snapshot = account_snapshot(
            self._database,
            intent.account_id,
            self._database.now(),
            exclude_draft_id=intent.draft_id,
        )
        code = (
            RISK_STATE_UNAVAILABLE
            if snapshot is None or estimated_notional is None
            else buy_violation(
                snapshot,
                limits,
                intent.symbol,
                estimated_notional + intent.external_buy_notional,
            )
        )
        if code is None:
            return []
        return [GuardViolation(code, RISK_MESSAGES[code])]

    def _route_violations(self, intent: TradeIntent) -> list[GuardViolation]:
        route = self._connections.account_route(intent.account_id)
        if (
            route is not None
            and route.active
            and route.included
            and route.trade_enabled
            and not is_read_only(route.environment)
        ):
            return []
        return [
            GuardViolation(
                "account_route_unavailable", "The account is not enabled for trading."
            )
        ]

    def _capability_violations(self, intent: TradeIntent) -> list[GuardViolation]:
        capability = account_capability(self._database, intent.account_id)
        if capability is None or not capability.is_trade_capable:
            return [
                GuardViolation(
                    "capability_unavailable",
                    "Current account capability is unavailable for trading.",
                )
            ]
        if self._capability_supports(capability, intent):
            return []
        return [
            GuardViolation(
                "capability_unsupported",
                "This account does not support the requested order.",
            )
        ]

    def _quantity_violations(self, intent: TradeIntent) -> list[GuardViolation]:
        if (
            intent.quantity > 0
            and intent.quantity == intent.quantity.to_integral_value()
        ):
            return []
        return [
            GuardViolation(
                "invalid_quantity", "A positive whole-share quantity is required."
            )
        ]

    def _limit_violations(
        self,
        settings: StoredTradingSettings,
        intent: TradeIntent,
        estimated_notional: Decimal | None,
    ) -> list[GuardViolation]:
        violations = []
        if (
            settings.max_order_shares is not None
            and intent.quantity > settings.max_order_shares
        ):
            violations.append(
                GuardViolation("share_limit_exceeded", "Order exceeds the share limit.")
            )
        if (
            estimated_notional is not None
            and settings.max_order_notional_usd is not None
            and estimated_notional > settings.max_order_notional_usd
        ):
            violations.append(
                GuardViolation(
                    "notional_limit_exceeded", "Order exceeds the USD-notional limit."
                )
            )
        return violations

    def _holdings_violations(self, intent: TradeIntent) -> list[GuardViolation]:
        if intent.side != "sell":
            return []
        positions = load_positions(self._database, intent.account_id)
        held = sum(
            (
                position.position.quantity
                for position in positions or []
                if position.position.symbol == intent.symbol
            ),
            start=Decimal("0"),
        )
        if (
            positions
            and not any(position.is_stale for position in positions)
            and intent.quantity <= held
        ):
            return []
        return [
            GuardViolation(
                "insufficient_holdings", "Sell quantity exceeds current holdings."
            )
        ]

    def _capability_supports(
        self, capability: AccountCapabilities, intent: TradeIntent
    ) -> bool:
        asset_class_supported = intent.asset_class in capability.asset_classes
        if intent.asset_class == "equity_etf":
            asset_class_supported = bool(
                {"equity", "etf"}.intersection(capability.asset_classes)
            )
        return bool(
            asset_class_supported
            and intent.side in capability.supported_sides
            and intent.order_type in capability.order_types
            and "day" in capability.time_in_force
            and "whole_shares" in capability.sizing_modes
        )

    def _notional(self, intent: TradeIntent) -> Decimal | None:
        if intent.order_type == "limit":
            return intent.quantity * intent.limit_price if intent.limit_price else None
        price = (
            intent.ask_price if intent.side == "buy" else intent.bid_price
        ) or intent.last_price
        return intent.quantity * price if price else None
