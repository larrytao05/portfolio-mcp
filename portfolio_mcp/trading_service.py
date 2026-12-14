from __future__ import annotations

import asyncio
import hashlib
import json
import weakref
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Literal
from uuid import uuid4

from portfolio_mcp.alpaca_market_data import AlpacaMarketDataProvider
from portfolio_mcp.authorization_records import (
    McpAuthorizationError,
    StoredCancellationRequest,
)
from portfolio_mcp.connection_store import ConnectionStore
from portfolio_mcp.execution import (
    CapabilityState,
    ExecutionCapability,
    ExecutionCommand,
    ExecutionIndeterminateError,
    ExecutionPreflightError,
    ExecutionProvider,
    ExecutionResult,
    FixtureExecutionProvider,
    OpenOrderReader,
    OrderState,
)
from portfolio_mcp.mandates import MandateError, MandateService
from portfolio_mcp.mcp_authorization import McpAuthorizationService
from portfolio_mcp.order_authorization_store import authorization_for_draft
from portfolio_mcp.order_cancellation_store import (
    CancellationObservation,
    begin_order_cancellation,
    create_cancellation_request,
    finish_order_cancellation,
    get_cancellation_request,
    invalidate_cancellation_requests_for_order,
    update_cancellation_request_status,
)
from portfolio_mcp.order_history import (
    OrderEventActor,
    OrderEventCode,
    OrderStatusSource,
)
from portfolio_mcp.order_query_store import order as load_order
from portfolio_mcp.order_query_store import (
    order_draft,
    order_for_draft,
)
from portfolio_mcp.order_submission_store import (
    begin_order_submission,
    finish_order_submission,
    mark_provider_submission_started,
    record_authorization_failure,
    record_draft_expiry,
    save_order_draft,
)
from portfolio_mcp.pilot_schedules import PILOT_ORDER_NOT_PERMITTED, PilotScheduleStore
from portfolio_mcp.portfolio_risk import RISK_STATE_UNAVAILABLE
from portfolio_mcp.portfolio_store import (
    account_capability,
)
from portfolio_mcp.portfolio_store import stored_account as load_stored_account
from portfolio_mcp.provider import MarketDataProvider, PortfolioProvider
from portfolio_mcp.risk_state import own_order_ids, risk_limits
from portfolio_mcp.stored_orders import (
    ConcurrentOrderUpdate,
    OrderDraft,
    StoredOrder,
    StoredOrderAuthorization,
)
from portfolio_mcp.submission_locks import SubmissionLockError
from portfolio_mcp.tenancy import ScopedDatabase
from portfolio_mcp.trading_safety import (
    RISK_MESSAGES,
    GuardDecision,
    TradeIntent,
    TradingGuard,
    TradingSettingsService,
    pilot_submission,
)


class TradingValidationError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class SubmissionCheck:
    intent: TradeIntent
    valid_until: datetime


SubmissionValidator = Callable[
    [OrderDraft, datetime], Awaitable[SubmissionCheck | None]
]


def _authorization_failure_code(value: str) -> OrderEventCode:
    try:
        return OrderEventCode(value)
    except ValueError:
        return OrderEventCode.VALIDATION_FAILED


def _mandate_failure_code(value: str) -> OrderEventCode:
    if value.startswith("mandate_"):
        return OrderEventCode.MANDATE_REJECTED
    if value in RISK_MESSAGES:
        return OrderEventCode.RISK_LIMIT_REACHED
    return _authorization_failure_code(value)


class OrderDraftService:
    def __init__(
        self,
        database: ScopedDatabase,
        market_data_provider: MarketDataProvider,
        clock: Callable[[], datetime],
        trading_guard: TradingGuard | None = None,
    ) -> None:
        self._database = database
        self._market_data_provider = market_data_provider
        self._clock = clock
        self._trading_guard = trading_guard or TradingGuard(
            database, TradingSettingsService(database, clock)
        )

    async def create(
        self,
        *,
        account_id: str,
        instrument_id: str,
        side: str,
        order_type: str,
        quantity: str,
        limit_price: str | None,
        pilot_id: str | None = None,
    ) -> OrderDraft:
        parsed_quantity = _positive_decimal(quantity, "quantity", whole_shares=True)
        parsed_limit_price = _limit_price(order_type, limit_price)
        if side not in {"buy", "sell"}:
            raise TradingValidationError("invalid_side", "side must be buy or sell")
        if order_type not in {"market", "limit"}:
            raise TradingValidationError(
                "invalid_order_type", "type must be market or limit"
            )

        route = ConnectionStore(self._database).account_route(account_id)
        if (
            route is not None
            and route.provider_route == "alpaca"
            and order_type == "market"
        ):
            if not isinstance(self._market_data_provider, AlpacaMarketDataProvider):
                raise TradingValidationError(
                    "quote_unavailable", "A fresh Alpaca IEX quote is required"
                )
            quote = await self._market_data_provider.get_execution_quote(instrument_id)
        else:
            quote = await self._market_data_provider.get_quote(instrument_id)
        if quote.instrument.asset_class not in {"equity", "etf", "equity_etf"}:
            raise TradingValidationError(
                "unsupported_instrument", "Only US stocks and ETFs are supported"
            )
        now = _utc_now(self._clock())
        if order_type == "market":
            quote_age = now - quote.observed_at
            if quote_age < timedelta() or quote_age > timedelta(seconds=60):
                raise TradingValidationError(
                    "quote_stale", "A current quote is required for a market order"
                )
        if order_type == "market" and all(
            value is None
            for value in (quote.last_price, quote.bid_price, quote.ask_price)
        ):
            raise TradingValidationError(
                "quote_unavailable", "A price is required for a market order"
            )
        decision = _require_guard(
            self._trading_guard,
            TradeIntent(
                account_id=account_id,
                symbol=quote.instrument.symbol,
                asset_class=quote.instrument.asset_class,
                side=side,
                order_type=order_type,
                quantity=parsed_quantity,
                limit_price=parsed_limit_price,
                bid_price=quote.bid_price,
                ask_price=quote.ask_price,
                last_price=quote.last_price,
                pilot_id=pilot_id,
            ),
        )
        stored_account = load_stored_account(self._database, account_id)
        if stored_account is None:
            raise TradingValidationError("account_not_found", "Account not found")
        account = stored_account.account
        capability = account_capability(self._database, account.id)
        assert capability is not None
        fingerprint = _fingerprint(
            account_id,
            instrument_id,
            side,
            order_type,
            parsed_quantity,
            parsed_limit_price,
        )
        draft = OrderDraft(
            id=str(uuid4()),
            account_id=account.id,
            account_label=account.label,
            provider=account.provider,
            instrument_id=quote.instrument.id,
            symbol=quote.instrument.symbol,
            instrument_name=quote.instrument.name,
            asset_class=quote.instrument.asset_class,
            side=side,
            order_type=order_type,
            quantity=parsed_quantity,
            limit_price=parsed_limit_price,
            quote_observed_at=quote.observed_at,
            quote_last_price=quote.last_price,
            quote_bid_price=quote.bid_price,
            quote_ask_price=quote.ask_price,
            quote_source=quote.source,
            estimated_notional=decision.estimated_notional,
            account_refreshed_at=stored_account.source_refreshed_at,
            capability_observed_at=capability.observed_at,
            capability_last_success_at=capability.last_success_at,
            warnings=_draft_warnings(
                order_type, quote.last_price, quote.bid_price, quote.ask_price
            ),
            fingerprint=fingerprint,
            created_at=now,
            expires_at=now + timedelta(minutes=5),
        )
        save_order_draft(self._database, draft)
        return draft


class OrderSubmissionService:
    def __init__(
        self,
        database: ScopedDatabase,
        execution_provider: ExecutionProvider,
        clock: Callable[[], datetime],
        validator: SubmissionValidator,
        trading_guard: TradingGuard | None = None,
        mcp_auth_service: McpAuthorizationService | None = None,
        provider_for_account: Callable[[str], ExecutionProvider] | None = None,
        mandate_service: MandateService | None = None,
        open_order_reader: OpenOrderReader | None = None,
    ) -> None:
        self._database = database
        if open_order_reader is None and isinstance(
            execution_provider, FixtureExecutionProvider
        ):
            open_order_reader = execution_provider
        self._open_orders = open_order_reader
        self._mandates = mandate_service or MandateService(database)
        self._pilots = PilotScheduleStore(database)
        self._execution_provider = execution_provider
        self._provider_for_account = provider_for_account or (
            lambda _account_id: execution_provider
        )
        self._clock = clock
        self._validator = validator
        self._trading_guard = trading_guard or TradingGuard(
            database, TradingSettingsService(database, clock)
        )
        self._mcp_auth_service = mcp_auth_service

    async def confirm(
        self, draft_id: str, expected_fingerprint: str, confirmed: bool
    ) -> StoredOrder:
        attempt_id = uuid4()
        try:
            with self._submission_claim(draft_id):
                return await self._confirm(draft_id, expected_fingerprint, confirmed)
        except TradingValidationError as error:
            if error.code in {"submission_in_progress", "submission_lock_unavailable"}:
                raise
            now = _utc_now(self._clock())
            record_authorization_failure(
                self._database,
                attempt_id=attempt_id,
                draft_id=draft_id,
                action="submit",
                actor=OrderEventActor.DASHBOARD,
                code=_authorization_failure_code(error.code),
                occurred_at=now,
            )
            if error.code == OrderEventCode.DRAFT_EXPIRED.value:
                record_draft_expiry(self._database, draft_id, observed_at=now)
            raise

    async def _confirm(
        self, draft_id: str, expected_fingerprint: str, confirmed: bool
    ) -> StoredOrder:
        if not confirmed:
            raise TradingValidationError(
                "confirmation_required", "Explicit confirmation is required"
            )
        draft = order_draft(self._database, draft_id)
        if draft is None:
            raise TradingValidationError("draft_not_found", "Order draft not found")
        if draft.fingerprint != expected_fingerprint:
            raise TradingValidationError(
                "draft_changed", "The reviewed draft no longer matches"
            )
        existing = order_for_draft(self._database, draft_id)
        if existing is not None:
            authorization = authorization_for_draft(self._database, draft_id)
            if (
                existing.draft_id != draft.id
                or existing.fingerprint != draft.fingerprint
                or existing.account_id != draft.account_id
                or not _authorization_binds_to_draft(
                    authorization, draft.account_id, draft.fingerprint
                )
            ):
                raise TradingValidationError(
                    "authorization_invalid", "Order authorization is invalid"
                )
            return existing
        return await self._execute_submission(draft, OrderEventActor.DASHBOARD)

    async def submit_authorized(self, draft_id: str, code: str) -> StoredOrder:
        with self._submission_claim(draft_id):
            return await self._submit_authorized(draft_id, code)

    async def _submit_authorized(self, draft_id: str, code: str) -> StoredOrder:
        if self._mcp_auth_service is None:
            raise TradingValidationError(
                "mcp_auth_unavailable", "MCP authorization service is unavailable"
            )
        draft = order_draft(self._database, draft_id)
        if draft is None:
            raise TradingValidationError("draft_not_found", "Order draft not found")
        now = _utc_now(self._clock())
        if now > draft.expires_at:
            raise TradingValidationError("draft_expired", "Order draft has expired")
        existing = order_for_draft(self._database, draft_id)
        if existing is not None:
            raise TradingValidationError(
                "draft_already_submitted",
                "An order has already been created for this draft",
            )
        try:
            self._mcp_auth_service.consume_authorization(
                action="submit",
                target_draft_id=draft.id,
                expected_fingerprint=draft.fingerprint,
                account_id=draft.account_id,
                candidate_code=code,
            )
        except McpAuthorizationError as error:
            raise TradingValidationError(
                error.code, "Authorization code is invalid or expired"
            ) from error

        return await self._execute_submission(draft, OrderEventActor.MCP)

    async def submit_by_mandate(
        self,
        draft_id: str,
        mandate_id: str,
        run_id: str,
        run_revision: int | None | Literal["any"] = "any",
        pilot_id: str | None = None,
    ) -> StoredOrder:
        """Submit a draft under a mandate's bounds instead of a one-time code."""
        attempt_id = uuid4()
        try:
            with self._submission_claim(draft_id):
                draft = order_draft(self._database, draft_id)
                if draft is None:
                    raise TradingValidationError(
                        "draft_not_found", "Order draft not found"
                    )
                now = _utc_now(self._clock())
                if now > draft.expires_at:
                    raise TradingValidationError(
                        "draft_expired", "Order draft has expired"
                    )
                if order_for_draft(self._database, draft_id) is not None:
                    raise TradingValidationError(
                        "draft_already_submitted",
                        "An order has already been created for this draft",
                    )
                external = await self._external_buys(draft, mandated=True)
                _require_guard(
                    self._trading_guard,
                    replace(
                        _trade_intent(draft),
                        draft_id=draft.id if pilot_id else None,
                        external_buy_notional=external,
                        pilot_id=pilot_id,
                    ),
                )
                if pilot_id is not None and not self._pilots.bind(pilot_id, draft.id):
                    raise TradingValidationError(
                        PILOT_ORDER_NOT_PERMITTED,
                        "The pilot's one order has already been used",
                    )
                try:
                    self._mandates.authorize(
                        draft, mandate_id, run_id, now, external, run_revision
                    )
                except MandateError as error:
                    raise TradingValidationError(error.code, str(error)) from error
                if pilot_id is None:
                    return await self._execute_submission(
                        draft, OrderEventActor.STRATEGY, external
                    )
                with pilot_submission(pilot_id, draft.id):
                    return await self._execute_submission(
                        draft, OrderEventActor.STRATEGY, external, pilot_id
                    )
        except TradingValidationError as error:
            if error.code in {"submission_in_progress", "submission_lock_unavailable"}:
                raise
            record_authorization_failure(
                self._database,
                attempt_id=attempt_id,
                draft_id=draft_id,
                action="submit",
                actor=OrderEventActor.STRATEGY,
                code=_mandate_failure_code(error.code),
                occurred_at=_utc_now(self._clock()),
            )
            raise

    @contextmanager
    def _submission_claim(self, draft_id: str) -> Iterator[None]:
        try:
            with self._database.submission_locks.claim(draft_id) as claimed:
                if not claimed:
                    raise TradingValidationError(
                        "submission_in_progress",
                        "A submission for this draft is already in progress",
                    )
                yield
        except SubmissionLockError as error:
            raise TradingValidationError(
                "submission_lock_unavailable",
                "Submission is unavailable because its ownership lock could not "
                "be acquired",
            ) from error

    async def _external_buys(self, draft: OrderDraft, *, mandated: bool) -> Decimal:
        """Notional of open broker buys in this symbol placed outside this app."""
        zero = Decimal("0")
        if draft.side != "buy":
            return zero
        capped = risk_limits(self._database)[0].max_position_weight is not None
        if not mandated and not capped:
            return zero
        unavailable = TradingValidationError(
            RISK_STATE_UNAVAILABLE, RISK_MESSAGES[RISK_STATE_UNAVAILABLE]
        )
        if self._open_orders is None or draft.estimated_notional is None:
            raise unavailable
        price = max(
            draft.estimated_notional / draft.quantity,
            draft.quote_ask_price or zero,
            draft.quote_last_price or zero,
        )
        try:
            orders = await self._open_orders.open_orders(draft.account_id, draft.symbol)
        except Exception as error:
            raise unavailable from error
        own = own_order_ids(self._database, draft.account_id)
        total = zero
        for order in orders:
            if order.broker_order_id in own or order.client_order_id in own:
                continue
            if order.side == "sell":
                continue
            quantity = order.quantity
            limit = order.limit_price
            if (
                order.side != "buy"
                or quantity is None
                or not quantity.is_finite()
                or quantity <= 0
                or (limit is not None and (not limit.is_finite() or limit <= 0))
            ):
                raise unavailable
            total += quantity * (limit if limit is not None else price)
        return total

    async def _execute_submission(
        self,
        draft: OrderDraft,
        actor: OrderEventActor,
        external_buys: Decimal | None = None,
        pilot_id: str | None = None,
    ) -> StoredOrder:
        await self._validator(draft, _utc_now(self._clock()))
        execution_provider = self._provider_for_account(draft.account_id)
        try:
            capability = await execution_provider.get_execution_capability(
                draft.account_id
            )
            if not _capability_is_well_formed(capability, draft.account_id):
                raise TradingValidationError(
                    "capability_unavailable", "Trading capability is unavailable"
                )
            permits_submission = capability.permits_submission
        except TradingValidationError:
            raise
        except Exception as error:
            raise TradingValidationError(
                "capability_unavailable", "Trading capability is unavailable"
            ) from error
        if not permits_submission:
            raise TradingValidationError(
                "execution_unsupported", "This account cannot submit orders"
            )
        if external_buys is None:
            external_buys = await self._external_buys(draft, mandated=False)
        now = _utc_now(self._clock())
        if now > draft.expires_at:
            raise TradingValidationError("draft_expired", "Order draft has expired")
        self._require_fresh_market_quote(draft, now)
        try:
            order, created = await asyncio.to_thread(
                begin_order_submission, self._database, draft, now, actor=actor
            )
        except ValueError:
            raise TradingValidationError(
                "reconciliation_required", "An earlier action requires reconciliation"
            ) from None
        if not created:
            return order
        command = ExecutionCommand(
            client_order_id=order.client_order_id,
            account_id=draft.account_id,
            provider=draft.provider,
            instrument_id=draft.instrument_id,
            symbol=draft.symbol,
            side=draft.side,
            order_type=draft.order_type,
            quantity=draft.quantity,
            limit_price=draft.limit_price,
        )
        final_now = _utc_now(self._clock())
        try:
            if final_now > draft.expires_at:
                raise TradingValidationError("draft_expired", "Order draft has expired")
            self._require_fresh_market_quote(draft, final_now)
            checked = await self._validator(draft, final_now)
            _require_guard(
                self._trading_guard,
                replace(
                    checked.intent if checked else _trade_intent(draft),
                    draft_id=draft.id,
                    external_buy_notional=external_buys,
                    pilot_id=pilot_id,
                ),
            )
            command = replace(
                command,
                valid_until=min(draft.expires_at, checked.valid_until)
                if checked
                else draft.expires_at,
                asset_class=draft.asset_class,
                guard_bid_price=checked.intent.bid_price
                if checked
                else draft.quote_bid_price,
                guard_ask_price=checked.intent.ask_price
                if checked
                else draft.quote_ask_price,
                guard_last_price=checked.intent.last_price
                if checked
                else draft.quote_last_price,
            )
        except TradingValidationError as error:
            return finish_order_submission(
                self._database,
                order.id,
                OrderState.REJECTED,
                final_now,
                result_code=error.code,
                result_message=str(error),
                expected_version=order.version,
                result_source=OrderStatusSource.LOCAL,
                actor=actor,
            )
        try:
            order = mark_provider_submission_started(
                self._database,
                order.id,
                expected_version=order.version,
                started_at=_utc_now(self._clock()),
            )
            result = await execution_provider.submit_order(command)
            observed_at = _utc_now(self._clock())
            return self._persist_provider_result(
                order, result, observed_at, actor=actor
            )
        except ExecutionPreflightError:
            return finish_order_submission(
                self._database,
                order.id,
                OrderState.REJECTED,
                _utc_now(self._clock()),
                result_code="dispatch_refused",
                result_message="Safeguards blocked the order before submission.",
                expected_version=order.version,
                result_source=OrderStatusSource.LOCAL,
                actor=actor,
            )
        except asyncio.CancelledError:
            self._unknown(order, _utc_now(self._clock()), actor=actor)
            raise
        except ConcurrentOrderUpdate:
            latest = load_order(self._database, order.id)
            if latest is None:
                raise
            return latest
        except (ExecutionIndeterminateError, TimeoutError):
            return self._unknown(order, _utc_now(self._clock()), actor=actor)
        except Exception:
            return self._unknown(order, _utc_now(self._clock()), actor=actor)

    async def reconcile(self, order_id: str) -> StoredOrder:
        order = load_order(self._database, order_id)
        if order is None:
            raise TradingValidationError("order_not_found", "Order not found")
        if order.state != OrderState.UNKNOWN:
            return order
        provider = self._provider_for_account(order.account_id)
        try:
            capability = await provider.get_execution_capability(order.account_id)
            if (
                not _capability_is_well_formed(capability, order.account_id)
                or not capability.permits_submission
            ):
                return order
            results = await provider.list_recent_orders(order.client_order_id, 1)
        except Exception:
            return order
        if len(results) != 1:
            return order
        result = results[0]
        if result.state not in {
            OrderState.ACCEPTED,
            OrderState.PARTIALLY_FILLED,
            OrderState.FILLED,
            OrderState.REJECTED,
        }:
            return order
        return self._persist_provider_result(order, result, _utc_now(self._clock()))

    def _persist_provider_result(
        self,
        order: StoredOrder,
        result: object,
        now: datetime,
        actor: OrderEventActor = OrderEventActor.DASHBOARD,
    ) -> StoredOrder:
        if not isinstance(result, ExecutionResult):
            return self._unknown(order, now, actor=actor)
        if not isinstance(result.state, OrderState):
            return self._unknown(order, now, actor=actor)
        if result.state not in {
            OrderState.ACCEPTED,
            OrderState.PARTIALLY_FILLED,
            OrderState.FILLED,
            OrderState.REJECTED,
        }:
            return self._unknown(order, now, actor=actor)
        broker_order_id = result.broker_order_id
        if result.state != OrderState.REJECTED and (
            not isinstance(broker_order_id, str) or not broker_order_id.strip()
        ):
            return self._unknown(order, now, actor=actor)
        return finish_order_submission(
            self._database,
            order.id,
            result.state,
            now,
            broker_order_id=(
                broker_order_id.strip() if isinstance(broker_order_id, str) else None
            ),
            result_code=result.state.lower(),
            result_message=_safe_message(result.state),
            expected_version=order.version,
            fill=result.fill,
            result_source=OrderStatusSource.PROVIDER,
            actor=actor,
        )

    def _require_fresh_market_quote(self, draft: OrderDraft, now: datetime) -> None:
        if draft.order_type != "market":
            return
        if draft.quote_observed_at is None:
            raise TradingValidationError(
                "quote_unavailable", "A current quote is required for a market order"
            )
        quote_age = now - draft.quote_observed_at
        if quote_age < timedelta() or quote_age > timedelta(seconds=60):
            raise TradingValidationError(
                "quote_stale", "The market quote is stale; create a new draft"
            )

    def _unknown(
        self,
        order: StoredOrder,
        now: datetime,
        actor: OrderEventActor = OrderEventActor.DASHBOARD,
    ) -> StoredOrder:
        return finish_order_submission(
            self._database,
            order.id,
            OrderState.UNKNOWN,
            now,
            result_code="unknown",
            result_message="Order outcome is unknown. Reconciliation is required.",
            expected_version=order.version,
            result_source=OrderStatusSource.SYSTEM,
            actor=actor,
        )


async def allow_fixture_submission(_: OrderDraft, __: datetime) -> None:
    return None


def fixture_submission_validator(
    portfolio_provider: PortfolioProvider,
) -> SubmissionValidator:
    async def validate(draft: OrderDraft, _now: datetime) -> None:
        try:
            accounts = await portfolio_provider.list_accounts()
        except Exception as error:
            raise TradingValidationError(
                "fixture_state_unavailable",
                "Current fixture account state is unavailable",
            ) from error
        account = next((item for item in accounts if item.id == draft.account_id), None)
        if account is None:
            raise TradingValidationError("account_not_found", "Account not found")
        if account.provider != draft.provider:
            raise TradingValidationError(
                "fixture_state_stale", "Current fixture account state is stale"
            )
        try:
            holdings = await portfolio_provider.get_holdings(draft.account_id)
        except Exception as error:
            raise TradingValidationError(
                "fixture_state_unavailable",
                "Current fixture holdings are unavailable",
            ) from error
        if (
            holdings.account.id != draft.account_id
            or holdings.account.provider != draft.provider
            or any(
                position.account_id != draft.account_id
                for position in holdings.positions
            )
        ):
            raise TradingValidationError(
                "fixture_state_stale", "Current fixture holdings are stale"
            )
        if draft.side != "sell":
            return
        held = sum(
            (
                position.quantity
                for position in holdings.positions
                if position.symbol == draft.symbol
            ),
            start=Decimal("0"),
        )
        if not held.is_finite() or held < 0:
            raise TradingValidationError(
                "fixture_state_unavailable", "Current fixture holdings are invalid"
            )
        if draft.quantity > held:
            raise TradingValidationError(
                "insufficient_holdings", "Sell quantity exceeds current holdings"
            )

    return validate


def _capability_is_well_formed(capability: object, account_id: str) -> bool:
    return (
        isinstance(capability, ExecutionCapability)
        and isinstance(capability.account_id, str)
        and bool(capability.account_id.strip())
        and capability.account_id == account_id
        and isinstance(capability.state, CapabilityState)
        and isinstance(capability.can_submit, bool)
        and isinstance(capability.can_cancel, bool)
    )


def _authorization_binds_to_draft(
    authorization: StoredOrderAuthorization | None, account_id: str, fingerprint: str
) -> bool:
    return (
        authorization is not None
        and authorization.action == "submit"
        and authorization.expected_fingerprint == fingerprint
        and authorization.account_id == account_id
        and authorization.consumed_at is not None
    )


def _positive_decimal(
    value: str, field_name: str, *, whole_shares: bool = False
) -> Decimal:
    try:
        parsed = Decimal(value)
    except (InvalidOperation, ValueError) as error:
        raise TradingValidationError(
            "invalid_value", f"{field_name} must be numeric"
        ) from error
    if not parsed.is_finite() or parsed <= 0:
        raise TradingValidationError(
            "invalid_value", f"{field_name} must be greater than zero"
        )
    if whole_shares and parsed != parsed.to_integral_value():
        raise TradingValidationError(
            "whole_shares_required", f"{field_name} must be a whole-share quantity"
        )
    return parsed


def _require_guard(trading_guard: TradingGuard, intent: TradeIntent) -> GuardDecision:
    decision = trading_guard.evaluate(intent)
    if decision.allowed:
        return decision
    violation = decision.violations[0]
    raise TradingValidationError(violation.code, violation.message)


def _trade_intent(draft: OrderDraft) -> TradeIntent:
    return TradeIntent(
        account_id=draft.account_id,
        symbol=draft.symbol,
        asset_class=draft.asset_class,
        side=draft.side,
        order_type=draft.order_type,
        quantity=draft.quantity,
        limit_price=draft.limit_price,
        bid_price=draft.quote_bid_price,
        ask_price=draft.quote_ask_price,
        last_price=draft.quote_last_price,
    )


def _limit_price(order_type: str, value: str | None) -> Decimal | None:
    if order_type == "market":
        if value is not None:
            raise TradingValidationError(
                "invalid_limit_price", "Market orders cannot include a limit price"
            )
        return None
    if order_type == "limit" and value is not None:
        return _positive_decimal(value, "limit_price")
    raise TradingValidationError(
        "invalid_limit_price", "Limit orders require a positive limit price"
    )


def _fingerprint(
    account_id: str,
    instrument_id: str,
    side: str,
    order_type: str,
    quantity: Decimal,
    limit_price: Decimal | None,
) -> str:
    payload = {
        "account_id": account_id,
        "instrument_id": instrument_id,
        "side": side,
        "order_type": order_type,
        "quantity": _decimal_string(quantity),
        "limit_price": _decimal_string(limit_price)
        if limit_price is not None
        else None,
        "time_in_force": "day",
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def _decimal_string(value: Decimal) -> str:
    return format(value.normalize(), "f")


def _utc_now(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("Clock must return a timezone-aware value")
    return value.astimezone(UTC)


def _safe_message(state: OrderState) -> str:
    if state == OrderState.ACCEPTED:
        return "Execution provider accepted the order."
    if state == OrderState.PARTIALLY_FILLED:
        return "Execution provider partially filled the order."
    if state == OrderState.FILLED:
        return "Execution provider filled the order."
    return "Execution provider rejected the order."


def _draft_warnings(
    order_type: str,
    last_price: Decimal | None,
    bid_price: Decimal | None,
    ask_price: Decimal | None,
) -> tuple[str, ...]:
    warnings: list[str] = ["preview_unavailable", "impact_unavailable"]
    if last_price is None and bid_price is None and ask_price is None:
        warnings.insert(0, "quote_unavailable")
    if order_type == "market":
        return tuple(warning for warning in warnings if warning != "quote_unavailable")
    return tuple(warnings)


def _classify_cancel_result(
    raw: object, pending: StoredOrder
) -> CancellationObservation:
    if not isinstance(raw, ExecutionResult):
        return CancellationObservation(kind="unknown")
    if (
        raw.broker_order_id is not None
        and pending.broker_order_id is not None
        and raw.broker_order_id != pending.broker_order_id
    ):
        return CancellationObservation(kind="unknown")
    if raw.state == OrderState.CANCELED:
        return CancellationObservation(
            kind="canceled",
            observed_order_state=OrderState.CANCELED,
            fill=raw.fill,
        )
    if raw.state in {
        OrderState.ACCEPTED,
        OrderState.PARTIALLY_FILLED,
        OrderState.FILLED,
        OrderState.EXPIRED,
    }:
        return CancellationObservation(
            kind="refused",
            observed_order_state=raw.state,
            fill=raw.fill,
        )
    return CancellationObservation(kind="unknown")


class OrderCancellationService:
    def __init__(
        self,
        database: ScopedDatabase,
        execution_provider: ExecutionProvider | None = None,
        clock: Callable[[], datetime] | None = None,
        mcp_auth_service: McpAuthorizationService | None = None,
        provider_for_account: Callable[[str], ExecutionProvider] | None = None,
        mandate_service: MandateService | None = None,
    ) -> None:
        self._database = database
        self._mandates = mandate_service or MandateService(database)
        self._execution_provider = execution_provider
        self._provider_for_account = provider_for_account
        self._clock = clock or (lambda: datetime.now(UTC))
        self._mcp_auth_service = mcp_auth_service
        self._locks: weakref.WeakValueDictionary[str, asyncio.Lock] = (
            weakref.WeakValueDictionary()
        )

    def _lock_for(self, order_id: str) -> asyncio.Lock:
        lock = self._locks.get(order_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[order_id] = lock
        return lock

    async def cancel(
        self,
        *,
        order_id: str,
        expected_version: int,
        expected_state: OrderState,
        confirmed: bool,
        actor: OrderEventActor = OrderEventActor.DASHBOARD,
    ) -> StoredOrder:
        if not confirmed:
            raise TradingValidationError(
                "confirmation_required", "Order cancellation confirmation is required"
            )
        order = load_order(self._database, order_id)
        if order is None:
            raise TradingValidationError("order_not_found", "Order not found")
        execution = (
            self._provider_for_account(order.account_id)
            if self._provider_for_account is not None
            else self._execution_provider
        )
        if execution is None:
            raise TradingValidationError(
                "execution_unavailable", "Execution provider is not configured"
            )

        try:
            capability = await execution.get_execution_capability(order.account_id)
        except Exception as error:
            raise TradingValidationError(
                "capability_unavailable", "Trading capability is unavailable"
            ) from error
        if (
            not _capability_is_well_formed(capability, order.account_id)
            or not capability.permits_cancellation
        ):
            raise TradingValidationError(
                "execution_unsupported", "This account cannot cancel orders"
            )

        async with self._lock_for(order_id):
            now = _utc_now(self._clock())
            try:
                order_pending, attempt_id, started = await asyncio.to_thread(
                    begin_order_cancellation,
                    self._database,
                    order_id,
                    expected_version=expected_version,
                    expected_state=expected_state,
                    now=now,
                    actor=actor,
                )
            except ConcurrentOrderUpdate:
                raise TradingValidationError(
                    "order_conflict", "Order changed before cancellation"
                )
            except ValueError as error:
                raise TradingValidationError("order_not_cancelable", str(error))

            if not started or attempt_id is None:
                return order_pending

            assert order_pending.broker_order_id is not None
            try:
                result = await asyncio.wait_for(
                    execution.cancel_order(order_pending.broker_order_id),
                    timeout=10.0,
                )
                observation = _classify_cancel_result(result, order_pending)
            except asyncio.CancelledError:
                finish_order_cancellation(
                    self._database,
                    order_id,
                    attempt_id=attempt_id,
                    observation=CancellationObservation(kind="unknown"),
                    now=_utc_now(self._clock()),
                    actor=actor,
                )
                raise
            except Exception:
                observation = CancellationObservation(kind="unknown")

            return finish_order_cancellation(
                self._database,
                order_id,
                attempt_id=attempt_id,
                observation=observation,
                now=_utc_now(self._clock()),
                actor=actor,
            )

    def create_request(self, order_id: str) -> StoredCancellationRequest:
        now = _utc_now(self._clock())
        order = load_order(self._database, order_id)
        if order is None:
            raise TradingValidationError("order_not_found", "Order not found")
        if not order.can_cancel:
            raise TradingValidationError(
                "order_not_cancelable",
                order.blocking_reason or "Order cannot be canceled",
            )
        expires_at = now + timedelta(minutes=5)
        return create_cancellation_request(
            self._database, order=order, now=now, expires_at=expires_at
        )

    def get_request(self, request_id: str) -> StoredCancellationRequest | None:
        return get_cancellation_request(self._database, request_id)

    async def cancel_authorized(
        self,
        *,
        cancellation_request_id: str,
        code: str,
    ) -> StoredOrder:
        if not cancellation_request_id or not cancellation_request_id.strip():
            raise TradingValidationError(
                "invalid_cancellation_request_id",
                "Cancellation request ID is required",
            )
        if not code or not code.strip():
            raise TradingValidationError(
                "invalid_code", "Authorization code is required"
            )
        if self._mcp_auth_service is None:
            raise TradingValidationError(
                "mcp_auth_unavailable", "MCP authorization service is unavailable"
            )

        req = get_cancellation_request(self._database, cancellation_request_id.strip())
        if req is None:
            raise TradingValidationError(
                "cancellation_request_not_found", "Cancellation request not found"
            )
        if req.status != "authorized":
            if req.status == "pending":
                raise TradingValidationError(
                    "cancellation_request_not_authorized",
                    "Cancellation request has not been authorized on the dashboard",
                )
            if req.status in ("invalidated", "expired"):
                raise TradingValidationError(
                    f"cancellation_request_{req.status}",
                    f"Cancellation request is {req.status}",
                )
            if req.status in ("attempted", "executed"):
                raise TradingValidationError(
                    "cancellation_request_already_consumed",
                    "Cancellation request has already been attempted",
                )
            raise TradingValidationError(
                "cancellation_request_not_authorized",
                f"Cancellation request is {req.status}",
            )

        now = _utc_now(self._clock())
        if now > req.expires_at:
            update_cancellation_request_status(self._database, req.id, status="expired")
            raise TradingValidationError(
                "cancellation_request_expired",
                "Cancellation request has expired",
            )

        order = load_order(self._database, req.order_id)
        if order is None:
            raise TradingValidationError("order_not_found", "Order not found")
        if (
            order.version != req.expected_order_version
            or order.state != req.expected_order_state
        ):
            invalidate_cancellation_requests_for_order(
                self._database, req.order_id, reason="order_state_changed"
            )
            raise TradingValidationError(
                "order_conflict", "Order changed before cancellation"
            )
        if not order.can_cancel:
            invalidate_cancellation_requests_for_order(
                self._database, req.order_id, reason="order_not_cancelable"
            )
            raise TradingValidationError(
                "order_not_cancelable",
                order.blocking_reason or "Order cannot be canceled",
            )

        try:
            self._mcp_auth_service.consume_authorization(
                action="cancel",
                target_cancellation_request_id=req.id,
                expected_fingerprint=req.action_fingerprint,
                account_id=req.account_id,
                candidate_code=code.strip(),
            )
        except McpAuthorizationError as error:
            raise TradingValidationError(
                error.code, "Authorization code is invalid or expired"
            ) from error

        update_cancellation_request_status(self._database, req.id, status="attempted")

        return await self.cancel(
            order_id=req.order_id,
            expected_version=req.expected_order_version,
            expected_state=OrderState(req.expected_order_state),
            confirmed=True,
            actor=OrderEventActor.MCP,
        )


OrderCancellationRequestService = OrderCancellationService
