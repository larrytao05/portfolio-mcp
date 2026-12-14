"""A one-time paper pilot: one SPY buy of one share on one approved trading date."""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import cast

from sqlalchemy import or_, select, update
from sqlalchemy.engine import CursorResult

from portfolio_mcp.mandates import MANDATE_ENVIRONMENTS, MandateError, MandateService
from portfolio_mcp.schema import PilotScheduleRecord
from portfolio_mcp.tenancy import ScopedDatabase

PILOT_SYMBOL = "SPY"
PILOT_QUANTITY = Decimal(1)
PILOT_MAX_NOTIONAL_USD = Decimal(1000)
PILOT_ORDER_NOT_PERMITTED = "pilot_order_not_permitted"


@dataclass(frozen=True)
class PilotSchedule:
    strategy_id: str
    strategy_revision: int
    mandate_id: str
    trading_date: date
    approved_at: datetime
    attempted_at: datetime | None
    draft_id: str | None

    def to_dict(self) -> dict[str, object]:
        return {
            "strategy_id": self.strategy_id,
            "strategy_revision": self.strategy_revision,
            "mandate_id": self.mandate_id,
            "trading_date": self.trading_date.isoformat(),
            "symbol": PILOT_SYMBOL,
            "side": "buy",
            "quantity": str(PILOT_QUANTITY),
            "max_notional_usd": str(PILOT_MAX_NOTIONAL_USD),
            "approved_at": self.approved_at.isoformat(),
            "attempted_at": (
                self.attempted_at.isoformat() if self.attempted_at else None
            ),
        }


def pilot_order_permitted(
    symbol: str, side: str, quantity: Decimal, notional: Decimal | None
) -> bool:
    return (
        symbol == PILOT_SYMBOL
        and side == "buy"
        and quantity == PILOT_QUANTITY
        and notional is not None
        and 0 < notional <= PILOT_MAX_NOTIONAL_USD
    )


class PilotScheduleStore:
    def __init__(self, database: ScopedDatabase) -> None:
        self._db = database

    def get(self, strategy_id: str) -> PilotSchedule | None:
        with self._db.sessions() as session:
            record = session.get(PilotScheduleRecord, (self._db.user_id, strategy_id))
            return _pilot(record) if record is not None else None

    def list(self) -> list[PilotSchedule]:
        with self._db.sessions() as session:
            return [
                _pilot(record)
                for record in session.scalars(
                    select(PilotScheduleRecord).order_by(
                        PilotScheduleRecord.strategy_id
                    )
                )
            ]

    def approve(
        self,
        mandates: MandateService,
        strategy_id: str,
        strategy_revision: int,
        mandate_id: str,
        trading_date: date,
        today: date,
    ) -> PilotSchedule:
        """The owner's approval; it can change until its one attempt is spent."""
        mandate = mandates.get(mandate_id)
        if mandate is None or mandate.strategy_id != strategy_id:
            raise MandateError("mandate_not_found", "Mandate not found")
        if (
            mandate.environment not in MANDATE_ENVIRONMENTS
            or mandate.allowed_symbols != {PILOT_SYMBOL}
            or mandate.strategy_revision != strategy_revision
        ):
            raise MandateError(
                "validation_error",
                "The pilot needs a paper mandate pinned to this revision "
                f"that allows only {PILOT_SYMBOL}",
            )
        if trading_date < today:
            raise MandateError("validation_error", "trading_date is in the past")
        with self._db.sessions.begin() as session:
            record = session.get(
                PilotScheduleRecord,
                (self._db.user_id, strategy_id),
                with_for_update=True,
            )
            if record is None:
                record = PilotScheduleRecord(strategy_id=strategy_id)
                session.add(record)
            elif record.attempted_at is not None:
                raise MandateError(
                    "pilot_already_attempted", "The pilot's one attempt has been used"
                )
            record.strategy_revision = strategy_revision
            record.mandate_id = mandate_id
            record.trading_date = trading_date
            record.approved_at = self._db.now()
            session.flush()
            return _pilot(record)

    def claim(self, pilot: PilotSchedule) -> bool:
        """Spends the one attempt of this exact approval; anyone else gets False."""
        return self._set(
            {"attempted_at": self._db.now()},
            PilotScheduleRecord.strategy_id == pilot.strategy_id,
            PilotScheduleRecord.strategy_revision == pilot.strategy_revision,
            PilotScheduleRecord.mandate_id == pilot.mandate_id,
            PilotScheduleRecord.trading_date == pilot.trading_date,
            PilotScheduleRecord.attempted_at.is_(None),
        )

    def bind(self, strategy_id: str, draft_id: str) -> bool:
        """Ties the attempt to its one order draft; a second draft gets False."""
        return self._set(
            {"draft_id": draft_id},
            PilotScheduleRecord.strategy_id == strategy_id,
            PilotScheduleRecord.attempted_at.is_not(None),
            or_(
                PilotScheduleRecord.draft_id.is_(None),
                PilotScheduleRecord.draft_id == draft_id,
            ),
        )

    def _set(self, values: dict[str, object], *where: object) -> bool:
        with self._db.sessions.begin() as session:
            result = cast(
                CursorResult[object],
                session.execute(
                    update(PilotScheduleRecord).where(*where).values(**values)  # type: ignore[arg-type]
                ),
            )
            return result.rowcount == 1


def _pilot(record: PilotScheduleRecord) -> PilotSchedule:
    return PilotSchedule(
        strategy_id=record.strategy_id,
        strategy_revision=record.strategy_revision,
        mandate_id=record.mandate_id,
        trading_date=record.trading_date,
        approved_at=record.approved_at,
        attempted_at=record.attempted_at,
        draft_id=record.draft_id,
    )
