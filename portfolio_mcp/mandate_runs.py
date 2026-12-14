from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

from portfolio_mcp.mandates import (
    MANDATE_REVISION_CHANGED,
    Mandate,
    MandateError,
    MandateService,
)
from portfolio_mcp.pilot_schedules import (
    PILOT_ORDER_NOT_PERMITTED,
    PILOT_QUANTITY,
    pilot_order_permitted,
)
from portfolio_mcp.portfolio_risk import (
    DAILY_LOSS_LIMIT_REACHED,
    DRAWDOWN_LIMIT_REACHED,
    RISK_STATE_UNAVAILABLE,
    PlannedOrder,
    plan_orders,
)
from portfolio_mcp.provider import MarketDataProvider
from portfolio_mcp.risk_state import account_snapshot
from portfolio_mcp.tenancy import ScopedDatabase
from portfolio_mcp.trading_service import (
    OrderDraftService,
    OrderSubmissionService,
    TradingValidationError,
)

_BREAKERS = {DAILY_LOSS_LIMIT_REACHED, DRAWDOWN_LIMIT_REACHED, RISK_STATE_UNAVAILABLE}


class MandateRunner:
    """Rebalances one mandate's account toward target weights."""

    def __init__(
        self,
        database: ScopedDatabase,
        mandates: MandateService,
        market_data: MarketDataProvider,
        drafts: OrderDraftService,
        submission: OrderSubmissionService,
        clock: Callable[[], datetime],
    ) -> None:
        self._database = database
        self._mandates = mandates
        self._market_data = market_data
        self._drafts = drafts
        self._submission = submission
        self._clock = clock

    async def run(
        self,
        mandate_id: str,
        run_id: str,
        target_weights: Mapping[str, str],
        strategy_revision: int | None = None,
        pilot_id: str | None = None,
    ) -> dict[str, object]:
        """strategy_revision is the revision that produced target_weights.

        pilot_id limits the run to the one order its pilot schedule allows.
        """
        mandate = self._mandates.get(mandate_id)
        if mandate is None:
            raise MandateError("mandate_not_found", "Mandate not found")
        if not mandate.enabled:
            raise MandateError("mandate_disabled", "The mandate is disabled")
        if strategy_revision is not None and mandate.strategy_revision not in (
            None,
            strategy_revision,
        ):
            raise MandateError(
                MANDATE_REVISION_CHANGED,
                "The mandate is pinned to another strategy revision",
            )
        try:
            weights = {
                symbol: Decimal(weight) for symbol, weight in target_weights.items()
            }
        except (InvalidOperation, ValueError) as error:
            raise MandateError(
                "validation_error", "Target weights must be numeric"
            ) from error
        now = self._clock().astimezone(UTC)
        snapshot = account_snapshot(self._database, mandate.account_id, now)
        if snapshot is None:
            return _result(mandate_id, run_id, RISK_STATE_UNAVAILABLE, [], [])
        prices = dict(snapshot.prices)
        sell_prices: dict[str, Decimal] = {}
        instruments: dict[str, str] = {}
        for symbol in sorted(weights):
            if symbol not in mandate.allowed_symbols:
                continue
            prices.pop(symbol, None)
            for instrument in await self._market_data.search_instruments(symbol):
                if instrument.symbol != symbol:
                    continue
                quote = await self._market_data.get_quote(instrument.id)
                price = quote.ask_price or quote.last_price
                if price is not None:
                    instruments[symbol] = instrument.id
                    prices[symbol] = price
                    sell_prices[symbol] = quote.bid_price or price
                break
        try:
            plan = plan_orders(
                replace(snapshot, prices=prices),
                weights,
                self._mandates.effective_limits(mandate),
                self._mandates.budget(mandate, now),
            )
        except ValueError as error:
            raise MandateError("validation_error", str(error)) from error
        orders, skipped = plan.orders, plan.skipped
        if pilot_id is not None:
            orders, refused = _pilot_orders(orders)
            skipped = (*skipped, *refused)
        outcomes: list[dict[str, object]] = []
        for order in orders:
            outcome = await self._submit(
                mandate, run_id, order, instruments, sell_prices, pilot_id
            )
            outcomes.append(outcome)
            if outcome["code"] in _BREAKERS | {MANDATE_REVISION_CHANGED}:
                break
        return _result(mandate_id, run_id, plan.breaker, outcomes, skipped)

    async def _submit(
        self,
        mandate: Mandate,
        run_id: str,
        order: PlannedOrder,
        instruments: Mapping[str, str],
        sell_prices: Mapping[str, Decimal],
        pilot_id: str | None = None,
    ) -> dict[str, object]:
        price = order.price if order.side == "buy" else sell_prices[order.symbol]
        outcome: dict[str, object] = {
            "symbol": order.symbol,
            "side": order.side,
            "quantity": str(order.quantity),
            "limit_price": str(price),
            "order_id": None,
            "state": None,
            "code": None,
        }
        try:
            draft = await self._drafts.create(
                account_id=mandate.account_id,
                instrument_id=instruments[order.symbol],
                side=order.side,
                order_type="limit",
                quantity=str(order.quantity),
                limit_price=str(price),
                pilot_id=pilot_id,
            )
            # The revision pinned when this run began: a re-pin since refuses it.
            stored = await self._submission.submit_by_mandate(
                draft.id, mandate.id, run_id, mandate.strategy_revision, pilot_id
            )
        except TradingValidationError as error:
            return {**outcome, "code": error.code}
        return {
            **outcome,
            "order_id": stored.id,
            "state": stored.state.value,
            "code": stored.result_code,
        }


def _pilot_orders(
    orders: Iterable[PlannedOrder],
) -> tuple[tuple[PlannedOrder, ...], list[tuple[str, str]]]:
    """At most the pilot's one buy, cut to its single share; the rest is refused."""
    allowed: list[PlannedOrder] = []
    refused: list[tuple[str, str]] = []
    for order in orders:
        single = PlannedOrder(order.symbol, order.side, PILOT_QUANTITY, order.price)
        if not allowed and pilot_order_permitted(
            single.symbol, single.side, single.quantity, single.notional
        ):
            allowed.append(single)
        else:
            refused.append((order.symbol, PILOT_ORDER_NOT_PERMITTED))
    return tuple(allowed), refused


def _result(
    mandate_id: str,
    run_id: str,
    breaker: str | None,
    orders: list[dict[str, object]],
    skipped: Iterable[tuple[str, str]],
) -> dict[str, object]:
    return {
        "mandate_id": mandate_id,
        "run_id": run_id,
        "breaker": breaker,
        "orders": orders,
        "skipped": [{"symbol": symbol, "reason": reason} for symbol, reason in skipped],
    }
