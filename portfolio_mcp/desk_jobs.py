"""Scheduled jobs that run the paper trading desk.

Plain scheduler code: it decides when jobs run, never what to trade. Strategies
produce target weights; mandates, risk limits and the shared guard decide orders.
"""

import asyncio
import json
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from hashlib import sha256
from typing import TYPE_CHECKING, Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from portfolio_mcp.auth import Principal, require_browser
from portfolio_mcp.backtest.engine import BacktestError, Strategy, decide
from portfolio_mcp.backtest.rules import RULES_STRATEGY
from portfolio_mcp.backtest.runs import load_history
from portfolio_mcp.backtest.strategies import STRATEGIES
from portfolio_mcp.bot_tokens import CRON_ROUTE
from portfolio_mcp.desk_alerts import (
    CALENDAR_UNAVAILABLE,
    JOB_NOT_FINISHED,
    STUCK_AFTER,
    DeskAlerts,
)
from portfolio_mcp.desk_dispatch import PausedError
from portfolio_mcp.execution import OrderState
from portfolio_mcp.mandate_runs import MandateRunner
from portfolio_mcp.mandates import Mandate, MandateError, MandateService
from portfolio_mcp.market_calendar import (
    MARKET_TIME_ZONE,
    MarketCalendar,
    MarketSession,
)
from portfolio_mcp.order_query_store import order as load_order
from portfolio_mcp.order_reconciliation import OrderReconciliationService
from portfolio_mcp.order_submission_store import recover_stranded_submissions
from portfolio_mcp.pilot_schedules import PilotScheduleStore
from portfolio_mcp.price_store import DailyBarProvider, backfill_daily_bars
from portfolio_mcp.refresh import PortfolioRefreshService
from portfolio_mcp.schema import (
    DeskJobRunRecord,
    MandateOrderRecord,
    OrderRecord,
    ResearchThesisRecord,
    StrategyMandateRecord,
    StrategyRevisionRecord,
    StrategyScheduleRecord,
)
from portfolio_mcp.strategy_revisions import (
    STRATEGY_ID,
    params_json,
    resolve_revision,
)
from portfolio_mcp.tenancy import ScopedDatabase
from portfolio_mcp.trading_service import TradingValidationError

if TYPE_CHECKING:
    from portfolio_mcp.api.services import UserServices


PREMARKET = time(8, 30)
RECONCILE_AFTER_CLOSE = timedelta(minutes=30)
# After the last reconcile, so the summary holds the day's final fills.
SUMMARY_DELAY = RECONCILE_AFTER_CLOSE + timedelta(minutes=5)
BAR_LOOKBACK = timedelta(days=7)
STALE_DATA = "stale_data"
UNKNOWN_ORDER = "unknown_order"
_SYNCABLE = (
    OrderState.ACCEPTED.value,
    OrderState.PARTIALLY_FILLED.value,
    OrderState.CANCEL_PENDING.value,
    OrderState.UNKNOWN.value,
)
_RUN_AT = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]")


def _run_id(
    today: date, schedule: "StrategySchedule", tenant: str | None = None
) -> str:
    # The legacy owner keeps the historical form so earlier claims still match.
    prefix = f"{today}:{tenant}" if tenant else f"{today}"
    run_id = f"{prefix}:{schedule.strategy_id}"
    # Mandate run ids are capped at 64 characters; strategy ids may use all 64.
    return run_id if len(run_id) <= 64 else sha256(run_id.encode()).hexdigest()


Status = Literal["running", "ok", "halted", "refused", "failed", "skipped", "missed"]
Detail = dict[str, object]


class DeskJobError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class StrategySchedule:
    strategy_id: str
    strategy: str
    params: Mapping[str, str]
    run_at: str
    active: bool
    revision: int | None = None

    def to_dict(self) -> Detail:
        return {
            "strategy_id": self.strategy_id,
            "strategy_revision": self.revision,
            "strategy": self.strategy,
            "params": dict(self.params),
            "run_at": self.run_at,
            "active": self.active,
        }


def _schedule(record: StrategyScheduleRecord) -> StrategySchedule:
    return StrategySchedule(
        record.strategy_id,
        record.strategy,
        json.loads(record.params_json),
        record.run_at,
        record.active,
        record.strategy_revision,
    )


def _run(record: DeskJobRunRecord) -> Detail:
    return {
        "trading_date": record.trading_date.isoformat(),
        "job": record.job,
        "key": record.key,
        "scheduled_for": record.scheduled_for.isoformat(),
        "started_at": record.started_at.isoformat(),
        "finished_at": (
            record.finished_at.isoformat() if record.finished_at is not None else None
        ),
        "status": record.status,
        "detail": json.loads(record.detail_json),
    }


def _keep_authored(
    session: Session, strategy_id: str, factory: str, strategy: Strategy
) -> None:
    """A schedule never adds a revision to an authored strategy or mints one.

    Authored revisions come only from the owner's reviewed save.
    """
    saved = session.execute(
        select(
            StrategyRevisionRecord.strategy, StrategyRevisionRecord.params_json
        ).where(StrategyRevisionRecord.strategy_id == strategy_id)
    ).all()
    authored = any(name == RULES_STRATEGY for name, _ in saved)
    if factory != RULES_STRATEGY:
        if authored:
            raise DeskJobError(
                "validation_error", "strategy_id belongs to an authored strategy"
            )
        return
    if (RULES_STRATEGY, params_json(strategy.params)) not in saved:
        raise DeskJobError(
            "validation_error", "Rules must be a saved revision of this strategy"
        )


def _same_revision(
    session: Session, record: StrategyScheduleRecord, factory: str, strategy: Strategy
) -> bool:
    pinned = session.get(
        StrategyRevisionRecord,
        (record.user_id, record.strategy_id, record.strategy_revision),
    )
    return (
        pinned is not None
        and pinned.strategy == factory
        and pinned.params_json == params_json(strategy.params)
    )


class DeskJobStore:
    def __init__(
        self,
        database: ScopedDatabase,
        strategies: Mapping[str, Callable[..., Strategy]] = STRATEGIES,
    ) -> None:
        self._db = database
        self._strategies = strategies

    def build(self, schedule: StrategySchedule) -> Strategy:
        factory = self._strategies.get(schedule.strategy)
        if factory is None:
            raise DeskJobError("unknown_strategy", "The strategy is not registered")
        try:
            return factory(**schedule.params)
        except (TypeError, ValueError) as error:
            raise DeskJobError(
                "validation_error", "Strategy parameters are invalid"
            ) from error

    def _named_revision(self, schedule: StrategySchedule) -> StrategySchedule:
        """The schedule with the factory and params of the revision it names."""
        with self._db.sessions() as session:
            pinned = session.get(
                StrategyRevisionRecord,
                (self._db.user_id, schedule.strategy_id, schedule.revision),
            )
        if pinned is None:
            raise DeskJobError("validation_error", "strategy_revision does not exist")
        params = json.loads(pinned.params_json)
        if schedule.strategy not in ("", pinned.strategy) or schedule.params:
            raise DeskJobError(
                "validation_error",
                "Name a strategy_revision or a strategy with params, not both",
            )
        return replace(schedule, strategy=pinned.strategy, params=params)

    def schedules(self) -> list[StrategySchedule]:
        with self._db.sessions() as session:
            records = session.scalars(
                select(StrategyScheduleRecord).order_by(
                    StrategyScheduleRecord.run_at, StrategyScheduleRecord.strategy_id
                )
            )
            return [_schedule(record) for record in records]

    def save_schedule(self, schedule: StrategySchedule) -> StrategySchedule:
        if not STRATEGY_ID.fullmatch(schedule.strategy_id):
            raise DeskJobError("validation_error", "strategy_id is invalid")
        if not _RUN_AT.fullmatch(schedule.run_at):
            raise DeskJobError(
                "validation_error", "run_at must be HH:MM in New York time"
            )
        if schedule.revision is not None:
            schedule = self._named_revision(schedule)
        strategy = self.build(schedule)
        with self._db.sessions.begin() as session:
            _keep_authored(session, schedule.strategy_id, schedule.strategy, strategy)
            # The owner named the revision: the schedule is pinned to it.
            revision = schedule.revision
            if revision is None:
                # The built strategy's params include defaults, as a backtest's do.
                revision = resolve_revision(
                    session,
                    schedule.strategy_id,
                    schedule.strategy,
                    strategy.params,
                    self._db.now(),
                )
            encoded = json.dumps(dict(schedule.params), sort_keys=True)
            record = session.get(
                StrategyScheduleRecord, (self._db.user_id, schedule.strategy_id)
            )
            if record is None:
                record = StrategyScheduleRecord(strategy_id=schedule.strategy_id)
                session.add(record)
            if (
                schedule.revision is None
                and record.strategy_revision is not None
                and (
                    (record.strategy, record.params_json)
                    == (schedule.strategy, encoded)
                    or _same_revision(session, record, schedule.strategy, strategy)
                )
            ):
                # Changing only the time or the switch keeps the pinned revision.
                revision = record.strategy_revision
            record.strategy_revision = revision
            record.strategy = schedule.strategy
            record.params_json = encoded
            record.run_at = schedule.run_at
            record.active = schedule.active
            record.updated_at = self._db.now()
            session.flush()
            return _schedule(record)

    def claim(self, day: date, job: str, key: str, scheduled_for: datetime) -> bool:
        """Starts a job once per trading day; a second caller gets False."""
        try:
            with self._db.sessions.begin() as session:
                session.add(
                    DeskJobRunRecord(
                        trading_date=day,
                        job=job,
                        key=key,
                        scheduled_for=scheduled_for,
                        started_at=self._db.now(),
                        status="running",
                        detail_json="{}",
                    )
                )
        except IntegrityError:
            return False
        return True

    def finish(
        self, day: date, job: str, key: str, status: Status, detail: Detail
    ) -> Detail:
        with self._db.sessions.begin() as session:
            record = session.scalars(
                select(DeskJobRunRecord).where(
                    DeskJobRunRecord.trading_date == day,
                    DeskJobRunRecord.job == job,
                    DeskJobRunRecord.key == key,
                )
            ).one()
            record.status = status
            record.detail_json = json.dumps(detail, sort_keys=True)
            record.finished_at = self._db.now()
            return _run(record)

    def runs(self, day: date) -> list[Detail]:
        with self._db.sessions() as session:
            records = session.scalars(
                select(DeskJobRunRecord)
                .where(DeskJobRunRecord.trading_date == day)
                .order_by(DeskJobRunRecord.id)
            )
            return [_run(record) for record in records]

    def opened(self, strategy_id: str, revision: int | None) -> bool:
        """Whether a scheduled run of this revision has already traded targets."""
        with self._db.sessions() as session:
            details = session.scalars(
                select(DeskJobRunRecord.detail_json).where(
                    DeskJobRunRecord.job == "strategy",
                    DeskJobRunRecord.key == strategy_id,
                    DeskJobRunRecord.status == "ok",
                )
            ).all()
        return any(
            detail.get("strategy_revision") == revision
            and detail.get("target_weights") is not None
            for detail in map(json.loads, details)
        )

    def unfinished(self, day: date, started_before: datetime) -> list[Detail]:
        return [
            run
            for run in self.runs(day)
            if run["status"] == "running"
            and datetime.fromisoformat(str(run["started_at"])) < started_before
        ]

    def latest_trading_date(self) -> date | None:
        with self._db.sessions() as session:
            return session.scalar(select(func.max(DeskJobRunRecord.trading_date)))


class DeskScheduler:
    def __init__(
        self,
        database: ScopedDatabase,
        store: DeskJobStore,
        calendar: MarketCalendar,
        clock: Callable[[], datetime],
        *,
        refresh: PortfolioRefreshService,
        mandates: MandateService,
        runner: MandateRunner,
        reconciliation: OrderReconciliationService | None,
        bar_provider: DailyBarProvider | None = None,
        alerts: DeskAlerts | None = None,
    ) -> None:
        self._db = database
        self._store = store
        self._calendar = calendar
        self._clock = clock
        self._refresh = refresh
        self._mandates = mandates
        self._pilots = PilotScheduleStore(database)
        self._runner = runner
        self._reconciliation = reconciliation
        self._bars = bar_provider
        self._alerts = alerts or DeskAlerts(database)

    async def tick(
        self,
        may_start: Callable[[], bool] | None = None,
        sync_bars: bool = True,
        trading: bool = True,
    ) -> Detail:
        """Runs every job that is due and has not run today, in schedule order.

        `may_start` bounds the run: work it refuses stays unclaimed for the next
        tick. `sync_bars=False` leaves the shared bar sync to the dispatcher.
        """
        now = self._clock().astimezone(UTC)
        today = now.astimezone(MARKET_TIME_ZONE).date()
        # Alerts this tick has already tried to send: one attempt each per tick.
        tried: set[int] = set()
        try:
            sessions = await self._calendar.sessions(today - timedelta(days=10), today)
        except Exception:
            # Without the calendar nothing is known to be due: run nothing.
            await self._alert(
                today,
                tried,
                lambda: self._alerts.raise_alert(
                    today, "tick", "", "failed", CALENDAR_UNAVAILABLE
                ),
            )
            return {"status": "calendar_unavailable", "ran": []}
        session = next((item for item in sessions if item.day == today), None)
        previous = max(
            (item.day for item in sessions if item.day < today), default=None
        )
        if session is None or previous is None:
            return {"status": "market_closed", "ran": []}

        for stuck in self._store.unfinished(today, now - STUCK_AFTER):
            await self._alert(
                today,
                tried,
                lambda stuck=stuck: self._alerts.raise_alert(
                    today,
                    str(stuck["job"]),
                    str(stuck["key"]),
                    "failed",
                    JOB_NOT_FINISHED,
                    [f"Started {stuck['started_at']} and never finished."],
                ),
            )
        # Retries any alert an earlier tick could not send.
        await self._alert(today, tried, lambda: None)

        ran: list[Detail] = []
        deferred: list[str] = []
        blocked: list[str] = []

        async def once(
            job: str,
            key: str,
            due: datetime,
            work: Callable[[], Awaitable[tuple[Status, Detail]]],
        ) -> None:
            if now < due:
                return
            if may_start is not None and not may_start():
                deferred.append(job)
                return
            if not self._store.claim(today, job, key, due):
                return
            try:
                status, detail = await work()
            except Exception as error:
                failure: Detail = {"code": type(error).__name__}
                status, detail = "failed", failure
            run = self._store.finish(today, job, key, status, detail)
            ran.append(run)
            await self._alert(today, tried, lambda: self._alerts.raise_for_run(run))

        premarket = datetime.combine(today, PREMARKET, MARKET_TIME_ZONE)
        if sync_bars:
            await once("sync_bars", "", premarket, lambda: self._sync_bars(previous))
        await once("refresh", "", premarket, self._refresh_portfolio)
        await once("memo_check", "", premarket, lambda: self._memo_check(today))
        reconcile_until = session.close_at + RECONCILE_AFTER_CLOSE
        if session.open_at <= now <= reconcile_until and self._order_ids(_SYNCABLE):
            minute = now.astimezone(MARKET_TIME_ZONE).strftime("%H:%M")
            await once("reconcile", minute, now, self._reconcile)
        for schedule in self._store.schedules():
            if not schedule.active:
                continue
            due = datetime.combine(
                today, time.fromisoformat(schedule.run_at), MARKET_TIME_ZONE
            )
            if not trading and now < session.close_at:
                # No usable bars yet: leave it and any pilot unclaimed.
                if now >= due:
                    blocked.append(schedule.strategy_id)
                continue
            await once(
                "strategy",
                schedule.strategy_id,
                due,
                lambda schedule=schedule: self._run_strategy(
                    schedule, today, previous, session, now
                ),
            )
        await once(
            "summary",
            "",
            session.close_at + SUMMARY_DELAY,
            lambda: self._summary(today),
        )
        result: Detail = {"status": "ok", "trading_date": today.isoformat(), "ran": ran}
        if deferred:
            result["deferred"] = len(deferred)
        if blocked:
            result["trading_blocked"] = len(blocked)
        return result

    async def _alert(
        self, today: date, tried: set[int], raise_alert: Callable[[], None]
    ) -> None:
        # Alerting must never stop the jobs that follow.
        try:
            raise_alert()
            await self._alerts.deliver(today, tried)
        except Exception:
            pass

    async def _sync_bars(self, previous: date) -> tuple[Status, Detail]:
        if self._bars is None:
            return "skipped", {"code": "bar_provider_unavailable"}
        result = await asyncio.to_thread(
            backfill_daily_bars, self._db, self._bars, previous - BAR_LOOKBACK, previous
        )
        return "ok", {
            "through": previous.isoformat(),
            "inserted": result.inserted,
            "updated": result.updated,
            "missing_symbols": list(result.missing_symbols),
        }

    async def _refresh_portfolio(self) -> tuple[Status, Detail]:
        result = await self._refresh.refresh()
        status: Status = "ok" if result.error_code is None else "failed"
        return status, {
            "refresh_status": result.status,
            "accounts": result.account_count,
            "code": result.error_code,
        }

    async def _memo_check(self, today: date) -> tuple[Status, Detail]:
        # Logged only: a late or missing memo never blocks or changes trading.
        with self._db.sessions() as session:
            rows = session.execute(
                select(ResearchThesisRecord.memo_role, func.count())
                .where(ResearchThesisRecord.as_of == today)
                .group_by(ResearchThesisRecord.memo_role)
            ).all()
            regime = session.scalar(
                select(ResearchThesisRecord.regime)
                .where(ResearchThesisRecord.memo_role == "macro")
                .order_by(ResearchThesisRecord.id.desc())
                .limit(1)
            )
        counts = {role: count for role, count in rows}
        return "ok", {
            "macro_memo_today": counts.get("macro", 0) > 0,
            "research_scores_today": counts.get("research", 0),
            "latest_regime": regime,
        }

    def _order_ids(
        self, states: tuple[str, ...], account_id: str | None = None
    ) -> list[str]:
        query = select(OrderRecord.id).where(OrderRecord.state.in_(states))
        if account_id is not None:
            query = query.where(OrderRecord.account_id == account_id)
        with self._db.sessions() as session:
            return list(session.scalars(query.order_by(OrderRecord.created_at)))

    async def _reconcile(self) -> tuple[Status, Detail]:
        recovered = recover_stranded_submissions(self._db, self._db.now())
        if self._reconciliation is None:
            return "failed", {"code": "order_reader_unavailable"}
        orders = tuple(
            order
            for order_id in self._order_ids(_SYNCABLE)
            if (order := load_order(self._db, order_id)) is not None
        )
        states = {order.id: order.state.value for order in orders}
        outcomes: list[Detail] = []
        for plan in self._reconciliation.plan_for_orders(orders):
            result = await self._reconciliation.refresh(
                plan.target_order_id, mode="scheduled"
            )
            outcomes.append(
                {
                    "order_id": result.order.id,
                    "symbol": result.order.symbol,
                    "before": states.get(result.order.id),
                    "after": result.order.state.value,
                    "filled_quantity": (
                        str(result.order.filled_quantity)
                        if result.order.filled_quantity is not None
                        else None
                    ),
                    "result": result.order.result_code
                    if result.status == "attempted"
                    else result.status,
                }
            )
        unknown = [
            o["order_id"] for o in outcomes if o["before"] == OrderState.UNKNOWN.value
        ]
        return "ok", {
            "open_orders": len(orders),
            "recovered_submissions": recovered,
            "unknown_orders_caught": unknown,
            "orders": outcomes,
        }

    async def _run_strategy(
        self,
        schedule: StrategySchedule,
        today: date,
        previous: date,
        session: MarketSession,
        now: datetime,
    ) -> tuple[Status, Detail]:
        if now >= session.close_at:
            return "missed", {"code": "market_closed"}
        pilot = self._pilots.get(schedule.strategy_id)
        if pilot is not None:
            # A pilot strategy never runs outside its one approved attempt.
            if pilot.trading_date != today:
                return "skipped", {"code": "pilot_not_designated_date"}
            if pilot.strategy_revision != schedule.revision:
                return "skipped", {"code": "pilot_revision_mismatch"}
            if not self._pilots.claim(pilot):
                return "skipped", {"code": "pilot_already_attempted"}
        mandates = [
            mandate
            for mandate in self._mandates.list()
            if mandate.strategy_id == schedule.strategy_id
            and mandate.enabled
            and (pilot is None or mandate.id == pilot.mandate_id)
        ]
        if not mandates:
            return "skipped", {"code": "no_enabled_mandate"}
        # A mandate approved for one revision never trades another.
        mandates = [
            mandate
            for mandate in mandates
            if mandate.strategy_revision in (None, schedule.revision)
        ]
        if not mandates:
            return "skipped", {
                "code": "mandate_revision_mismatch",
                "strategy_revision": schedule.revision,
            }
        try:
            strategy = self._store.build(schedule)
        except DeskJobError as error:
            return "failed", {"code": error.code}
        bars = load_history(self._db, sorted(strategy.symbols), previous)
        latest = {
            symbol: series[-1].bar_date.isoformat() if series else None
            for symbol, series in bars.items()
        }
        stale = sorted(s for s, day in latest.items() if day != previous.isoformat())
        if stale or len({len(series) for series in bars.values()}) != 1:
            return "halted", {
                "code": STALE_DATA,
                "expected_bar_date": previous.isoformat(),
                "latest_bar_dates": latest,
                "stale_symbols": stale,
            }
        try:
            weights = decide(
                strategy,
                bars,
                len(next(iter(bars.values()))),
                opening=not self._store.opened(schedule.strategy_id, schedule.revision),
            )
        except BacktestError as error:
            return "failed", {"code": "invalid_target_weights", "message": str(error)}
        detail: Detail = {
            "strategy_revision": schedule.revision,
            "bars_through": previous.isoformat(),
            "memo": (await self._memo_check(today))[1],
            "target_weights": (
                {symbol: str(weight) for symbol, weight in weights.items()}
                if weights is not None
                else None
            ),
        }
        if weights is None:
            return "ok", {**detail, "decision": "hold"}
        runs = [
            await self._run_mandate(
                mandate,
                _run_id(
                    today,
                    schedule,
                    None if self._db.is_legacy_owner else self._db.user_id,
                ),
                weights,
                schedule.revision,
                pilot.strategy_id if pilot else None,
            )
            for mandate in mandates
        ]
        halted = next(
            (code for run in runs if (code := run["breaker"] or run.get("code"))), None
        )
        refused = [
            order["code"]
            for run in runs
            for order in run.get("orders", [])  # type: ignore[union-attr]
            if order["order_id"] is None
        ]
        status: Status = "halted" if halted else "refused" if refused else "ok"
        return status, {**detail, "code": halted, "runs": runs}

    async def _run_mandate(
        self,
        mandate: Mandate,
        run_id: str,
        weights: Mapping[str, object],
        revision: int | None,
        pilot_id: str | None = None,
    ) -> Detail:
        unknown = self._order_ids((OrderState.UNKNOWN.value,), mandate.account_id)
        if unknown:
            return {
                "mandate_id": mandate.id,
                "breaker": UNKNOWN_ORDER,
                "unknown_orders": unknown,
            }
        try:
            return await self._runner.run(
                mandate.id,
                run_id,
                {s: str(w) for s, w in weights.items()},
                revision,
                pilot_id,
            )
        except (MandateError, TradingValidationError) as error:
            return {"mandate_id": mandate.id, "breaker": None, "code": error.code}

    async def _summary(self, today: date) -> tuple[Status, Detail]:
        runs = self._store.runs(today)
        with self._db.sessions() as session:
            orders = session.execute(
                select(
                    StrategyMandateRecord.strategy_id,
                    OrderRecord.symbol,
                    OrderRecord.side,
                    OrderRecord.quantity,
                    OrderRecord.state,
                    OrderRecord.filled_quantity,
                    OrderRecord.average_fill_price,
                )
                .join(
                    MandateOrderRecord,
                    MandateOrderRecord.draft_id == OrderRecord.draft_id,
                )
                .join(
                    StrategyMandateRecord,
                    StrategyMandateRecord.id == MandateOrderRecord.mandate_id,
                )
                .where(MandateOrderRecord.trading_date == today)
                .order_by(OrderRecord.created_at)
            ).all()
        return "ok", {
            "jobs": [
                {"job": run["job"], "key": run["key"], "status": run["status"]}
                for run in runs
                if run["job"] not in {"summary", "reconcile"}
            ],
            "halts": [
                {"job": run["job"], "key": run["key"], "code": detail.get("code")}
                for run in runs
                if run["status"] == "halted"
                and isinstance(detail := run["detail"], dict)
            ],
            "reconcile_runs": sum(run["job"] == "reconcile" for run in runs),
            "unknown_orders_caught": sorted(
                {
                    str(order_id)
                    for run in runs
                    if run["job"] == "reconcile" and isinstance(run["detail"], dict)
                    for order_id in run["detail"].get("unknown_orders_caught", [])
                }
            ),
            "orders": [
                {
                    "strategy_id": strategy_id,
                    "symbol": symbol,
                    "side": side,
                    "quantity": str(quantity),
                    "state": state,
                    "filled_quantity": str(filled) if filled is not None else None,
                    "average_fill_price": str(price) if price is not None else None,
                }
                for strategy_id, symbol, side, quantity, state, filled, price in orders
            ],
            "still_open": len(self._order_ids(_SYNCABLE)),
        }


class StrategyScheduleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Name a saved strategy_revision, or a strategy and params that resolve to one.
    strategy: str = ""
    params: dict[str, str] = {}
    strategy_revision: StrictInt | None = Field(default=None, ge=1)
    run_at: str
    active: StrictBool


def register_desk_job_routes(
    app: FastAPI,
    services: Callable[[], "UserServices"],
    dispatch: Callable[[], Awaitable[Detail]],
    manual: Callable[[str], Awaitable[Detail]],
) -> None:
    # The scheduler calls GET with the cron secret: it names no user and gets
    # back only aggregate counts. A signed-in user may run their own desk by POST.
    @app.get(CRON_ROUTE)
    async def cron_tick(request: Request) -> Detail:
        principal = getattr(request.state, "principal", None)
        if principal is None or principal.kind != "scheduler":
            raise HTTPException(status_code=403, detail="Only the scheduler may tick")
        return await dispatch()

    @app.post(CRON_ROUTE)
    async def tick(
        principal: Annotated[Principal, Depends(require_browser)],
    ) -> Detail:
        if principal.user_id is None:
            raise HTTPException(status_code=503, detail="No signed-in user")
        try:
            return await manual(principal.user_id)
        except PausedError:
            raise HTTPException(
                status_code=409,
                detail="Scheduled jobs are paused; turn on Desk automation first",
            ) from None

    @app.get("/api/jobs/runs")
    async def job_runs(trading_date: date | None = None) -> Detail:
        day = trading_date or services().desk_jobs.latest_trading_date()
        return {
            "trading_date": day.isoformat() if day is not None else None,
            "runs": services().desk_jobs.runs(day) if day is not None else [],
        }

    @app.get("/api/jobs/alerts")
    async def job_alerts(trading_date: date | None = None) -> Detail:
        day = trading_date or services().desk_jobs.latest_trading_date()
        return {
            "trading_date": day.isoformat() if day is not None else None,
            "channel": services().alerts.channel,
            "alerts": services().alerts.list(day) if day is not None else [],
        }

    @app.get("/api/strategy-schedules")
    async def list_schedules() -> Detail:
        return {
            "schedules": [item.to_dict() for item in services().desk_jobs.schedules()]
        }

    @app.put("/api/strategy-schedules/{strategy_id}")
    async def save_schedule(
        strategy_id: str, request: StrategyScheduleRequest
    ) -> Detail:
        try:
            schedule = services().desk_jobs.save_schedule(
                StrategySchedule(
                    strategy_id,
                    request.strategy,
                    request.params,
                    request.run_at,
                    request.active,
                    request.strategy_revision,
                )
            )
        except DeskJobError as error:
            raise HTTPException(
                status_code=422,
                detail={"code": error.code, "message": str(error)},
            ) from error
        return {"schedule": schedule.to_dict()}
