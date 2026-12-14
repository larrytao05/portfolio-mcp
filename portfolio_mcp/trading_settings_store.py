from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import cast

from sqlalchemy import (
    update,
)
from sqlalchemy.engine import CursorResult

from portfolio_mcp.schema import (
    TradingSettingsRecord,
)
from portfolio_mcp.schema_dialect import upsert_insert
from portfolio_mcp.tenancy import ScopedDatabase


@dataclass(frozen=True)
class StoredTradingSettings:
    live_trading_enabled: bool
    kill_switch_active: bool
    max_order_shares: Decimal | None
    max_order_notional_usd: Decimal | None
    updated_at: datetime | None
    version: int
    pilot_only: bool = False


def trading_settings(db: ScopedDatabase) -> StoredTradingSettings:
    with db.sessions() as session:
        record = session.get(TradingSettingsRecord, db.user_id)
        if record is None:
            return StoredTradingSettings(
                False, True, None, None, None, 0, pilot_only=True
            )
        return _stored_trading_settings(record)


def replace_trading_settings(
    db: ScopedDatabase,
    *,
    live_trading_enabled: bool,
    kill_switch_active: bool,
    max_order_shares: Decimal | None,
    max_order_notional_usd: Decimal | None,
    expected_version: int,
    updated_at: datetime,
    pilot_only: bool = False,
) -> StoredTradingSettings | None:
    values = {
        "live_trading_enabled": live_trading_enabled,
        "kill_switch_active": kill_switch_active,
        "max_order_shares": max_order_shares,
        "max_order_notional_usd": max_order_notional_usd,
        "updated_at": updated_at,
        "version": expected_version + 1,
        "pilot_only": pilot_only,
    }
    with db.sessions.begin() as session:
        if expected_version == 0:
            inserted = cast(
                CursorResult[object],
                session.execute(
                    upsert_insert(session, TradingSettingsRecord)
                    .values(user_id=db.user_id, **values)
                    .on_conflict_do_nothing(index_elements=("user_id",))
                ),
            )
            if inserted.rowcount == 1:
                record = session.get(TradingSettingsRecord, db.user_id)
                assert record is not None
                return _stored_trading_settings(record)
        updated = cast(
            CursorResult[object],
            session.execute(
                update(TradingSettingsRecord)
                .where(
                    TradingSettingsRecord.user_id == db.user_id,
                    TradingSettingsRecord.version == expected_version,
                )
                .values(**values)
            ),
        )
        if updated.rowcount != 1:
            return None
        record = session.get(TradingSettingsRecord, db.user_id)
        assert record is not None
        return _stored_trading_settings(record)


def _stored_trading_settings(record: TradingSettingsRecord) -> StoredTradingSettings:
    return StoredTradingSettings(
        live_trading_enabled=record.live_trading_enabled,
        kill_switch_active=record.kill_switch_active,
        max_order_shares=record.max_order_shares,
        max_order_notional_usd=record.max_order_notional_usd,
        updated_at=record.updated_at,
        version=record.version,
        pilot_only=record.pilot_only,
    )
