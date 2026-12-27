from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    false,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, declared_attr, mapped_column
from sqlalchemy.types import TypeDecorator


class Base(DeclarativeBase):
    pass


class UtcTimestamp(TypeDecorator[datetime]):
    impl = String(32)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: object) -> str | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("Timestamps must be timezone-aware")
        return value.astimezone(UTC).isoformat()

    def process_result_value(
        self, value: str | None, dialect: object
    ) -> datetime | None:
        return datetime.fromisoformat(value) if value is not None else None


class ExactDecimal(TypeDecorator[Decimal]):
    impl = Text
    cache_ok = True

    def process_bind_param(self, value: Decimal | None, dialect: object) -> str | None:
        return str(value) if value is not None else None

    def process_result_value(
        self, value: str | None, dialect: object
    ) -> Decimal | None:
        return Decimal(value) if value is not None else None


class Owned:
    """A private row that belongs to exactly one user."""

    @declared_attr
    def user_id(cls) -> Mapped[str]:
        return mapped_column(
            String(36), ForeignKey("users.id"), nullable=False, index=True
        )


def _owner_key(table: str) -> UniqueConstraint:
    return UniqueConstraint("user_id", "id", name=f"uq_{table}_owner_id")


def _owned_ref(columns: list[str], table: str, name: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["user_id", *columns],
        [f"{table}.user_id", f"{table}.id"],
        name=name,
    )


class AccountRecord(Owned, Base):
    __tablename__ = "accounts"
    __table_args__ = (_owner_key("accounts"),)

    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    label: Mapped[str] = mapped_column(String(256), nullable=False)
    account_type: Mapped[str] = mapped_column(String(64), nullable=False)
    currency: Mapped[str] = mapped_column(String(8), nullable=False)
    refreshed_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)
    is_stale: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class PositionRecord(Base):
    __tablename__ = "positions"
    __table_args__ = (UniqueConstraint("account_id", "symbol"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"), nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    asset_class: Mapped[str] = mapped_column(String(64), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(ExactDecimal(), nullable=False)
    current_price: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    market_value: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    cost_basis: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    currency: Mapped[str] = mapped_column(String(8), nullable=False)
    as_of: Mapped[date] = mapped_column(Date, nullable=False)


class DailyAccountValueRecord(Base):
    __tablename__ = "daily_account_values"
    __table_args__ = (UniqueConstraint("account_id", "snapshot_date"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"), nullable=False)
    snapshot_date: Mapped[date] = mapped_column(Date, nullable=False)
    value: Mapped[Decimal] = mapped_column(ExactDecimal(), nullable=False)
    currency: Mapped[str] = mapped_column(String(8), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)


class RefreshRunRecord(Owned, Base):
    __tablename__ = "refresh_runs"
    __table_args__ = (_owner_key("refresh_runs"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    started_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)
    completed_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    account_count: Mapped[int] = mapped_column(Integer, nullable=False)
    position_count: Mapped[int] = mapped_column(Integer, nullable=False)
    snapshot_count: Mapped[int] = mapped_column(Integer, nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_message: Mapped[str | None] = mapped_column(String(256))


class RefreshProviderOutcomeRecord(Base):
    __tablename__ = "refresh_provider_outcomes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    refresh_id: Mapped[int] = mapped_column(
        ForeignKey("refresh_runs.id"), nullable=False
    )
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    accounts_refreshed: Mapped[int] = mapped_column(Integer, nullable=False)
    stale_accounts: Mapped[int] = mapped_column(Integer, nullable=False)
    excluded_accounts: Mapped[int] = mapped_column(Integer, nullable=False)
    warning: Mapped[str | None] = mapped_column(String(256))


class ActivityRecord(Base):
    __tablename__ = "activities"
    __table_args__ = (UniqueConstraint("account_id", "provider_transaction_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"), nullable=False)
    provider_transaction_id: Mapped[str] = mapped_column(String(128), nullable=False)
    occurred_on: Mapped[date] = mapped_column(Date, nullable=False)
    occurred_at: Mapped[datetime | None] = mapped_column(UtcTimestamp())
    transaction_type: Mapped[str] = mapped_column(String(64), nullable=False)
    symbol: Mapped[str | None] = mapped_column(String(32))
    description: Mapped[str] = mapped_column(String(512), nullable=False)
    quantity: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    amount: Mapped[Decimal] = mapped_column(ExactDecimal(), nullable=False)
    fees: Mapped[Decimal] = mapped_column(ExactDecimal(), nullable=False)
    currency: Mapped[str] = mapped_column(String(8), nullable=False)
    imported_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)


class AccountCapabilityRecord(Base):
    __tablename__ = "account_capabilities"

    account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"), primary_key=True)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    asset_classes: Mapped[str] = mapped_column(Text, nullable=False)
    supported_sides: Mapped[str] = mapped_column(Text, nullable=False)
    order_types: Mapped[str] = mapped_column(Text, nullable=False)
    time_in_force: Mapped[str] = mapped_column(Text, nullable=False)
    sizing_modes: Mapped[str] = mapped_column(Text, nullable=False)
    preview_supported: Mapped[bool] = mapped_column(Boolean, nullable=False)
    cancellation_supported: Mapped[bool] = mapped_column(Boolean, nullable=False)
    observed_at: Mapped[datetime | None] = mapped_column(UtcTimestamp())
    last_success_at: Mapped[datetime | None] = mapped_column(UtcTimestamp())
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    blocks: Mapped[str] = mapped_column(Text, nullable=False)
    is_stale: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_current: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class TradingSettingsRecord(Base):
    __tablename__ = "trading_settings"

    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), primary_key=True
    )
    live_trading_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    kill_switch_active: Mapped[bool] = mapped_column(Boolean, nullable=False)
    max_order_shares: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    max_order_notional_usd: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    updated_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    pilot_only: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )


class OrderDraftRecord(Owned, Base):
    __tablename__ = "order_drafts"
    __table_args__ = (_owner_key("order_drafts"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    account_id: Mapped[str] = mapped_column(String(128), nullable=False)
    account_label: Mapped[str] = mapped_column(String(256), nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    instrument_id: Mapped[str] = mapped_column(String(128), nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    instrument_name: Mapped[str] = mapped_column(String(256), nullable=False)
    asset_class: Mapped[str] = mapped_column(String(64), nullable=False)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    order_type: Mapped[str] = mapped_column(String(8), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(ExactDecimal(), nullable=False)
    limit_price: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    quote_observed_at: Mapped[datetime | None] = mapped_column(UtcTimestamp())
    quote_last_price: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    quote_bid_price: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    quote_ask_price: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    quote_source: Mapped[str | None] = mapped_column(String(64))
    estimated_notional: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    account_refreshed_at: Mapped[datetime | None] = mapped_column(UtcTimestamp())
    capability_observed_at: Mapped[datetime | None] = mapped_column(UtcTimestamp())
    capability_last_success_at: Mapped[datetime | None] = mapped_column(UtcTimestamp())
    warnings: Mapped[str] = mapped_column(Text, nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)


class McpAuthorizationRecord(Owned, Base):
    __tablename__ = "mcp_authorizations"
    __table_args__ = (
        Index(
            "ix_mcp_authorizations_action_target_draft",
            "action",
            "target_draft_id",
        ),
        Index(
            "ix_mcp_authorizations_action_target_req",
            "action",
            "target_cancellation_request_id",
        ),
        _owned_ref(["target_draft_id"], "order_drafts", "fk_mcp_auth_owner_draft"),
        _owned_ref(
            ["target_cancellation_request_id"],
            "cancellation_requests",
            "fk_mcp_auth_owner_request",
        ),
        _owned_ref(["target_order_id"], "orders", "fk_mcp_auth_owner_order"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    target_draft_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    target_cancellation_request_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True
    )
    target_order_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    payload_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    account_id: Mapped[str] = mapped_column(String(128), nullable=False)
    salt: Mapped[str] = mapped_column(String(64), nullable=False)
    digest: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(UtcTimestamp(), nullable=True)
    failed_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    invalidation_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)


class SchwabAccountMappingRecord(Owned, Base):
    __tablename__ = "schwab_account_mappings"
    __table_args__ = (
        Index("ix_schwab_account_mappings_account_id", "account_id", unique=True),
        Index(
            "ix_schwab_account_mappings_hash",
            "user_id",
            "schwab_account_hash",
            unique=True,
        ),
        UniqueConstraint(
            "user_id",
            "schwab_account_hash",
            name="uq_schwab_account_mappings_owner_hash",
        ),
        _owned_ref(["account_id"], "accounts", "fk_schwab_mappings_owner_account"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    account_id: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    schwab_account_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    masked_account_number: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)


class CancellationRequestRecord(Owned, Base):
    __tablename__ = "cancellation_requests"
    __table_args__ = (
        Index(
            "ix_cancellation_requests_order_status",
            "order_id",
            "status",
        ),
        _owner_key("cancellation_requests"),
        _owned_ref(["order_id"], "orders", "fk_cancellation_requests_owner_order"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    order_id: Mapped[str] = mapped_column(String(36), nullable=False)
    expected_order_version: Mapped[int] = mapped_column(Integer, nullable=False)
    expected_order_state: Mapped[str] = mapped_column(String(32), nullable=False)
    account_id: Mapped[str] = mapped_column(String(128), nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    broker_order_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    remaining_quantity: Mapped[Decimal] = mapped_column(ExactDecimal(), nullable=False)
    action_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    invalidation_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)


class OrderRecord(Owned, Base):
    __tablename__ = "orders"
    __table_args__ = (
        UniqueConstraint("draft_id"),
        UniqueConstraint("client_order_id"),
        _owner_key("orders"),
        _owned_ref(["draft_id"], "order_drafts", "fk_orders_owner_draft"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    draft_id: Mapped[str] = mapped_column(String(36), nullable=False)
    client_order_id: Mapped[str] = mapped_column(String(64), nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    account_id: Mapped[str] = mapped_column(String(128), nullable=False)
    account_label: Mapped[str] = mapped_column(String(256), nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    instrument_id: Mapped[str] = mapped_column(String(128), nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    order_type: Mapped[str] = mapped_column(String(8), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(ExactDecimal(), nullable=False)
    limit_price: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    state: Mapped[str] = mapped_column(String(32), nullable=False)
    broker_order_id: Mapped[str | None] = mapped_column(String(128))
    result_code: Mapped[str | None] = mapped_column(String(64))
    result_message: Mapped[str | None] = mapped_column(String(256))
    result_source: Mapped[str | None] = mapped_column(String(16))
    filled_quantity: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    average_fill_price: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    provider_submission_started_at: Mapped[datetime | None] = mapped_column(
        UtcTimestamp()
    )
    provider_updated_at: Mapped[datetime | None] = mapped_column(UtcTimestamp())
    provider_status_label: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class OrderAuthorizationRecord(Owned, Base):
    __tablename__ = "order_authorizations"
    __table_args__ = (
        _owned_ref(["draft_id"], "order_drafts", "fk_order_authorizations_owner_draft"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    draft_id: Mapped[str] = mapped_column(String(36), nullable=False)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    expected_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    account_id: Mapped[str] = mapped_column(String(128), nullable=False)
    actor: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)
    consumed_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)


class OrderEventRecord(Owned, Base):
    __tablename__ = "order_events"
    __table_args__ = (
        UniqueConstraint("deduplication_key"),
        CheckConstraint(
            "actor IN ('dashboard', 'mcp', 'system', 'strategy')",
            name="ck_order_events_actor",
        ),
        CheckConstraint(
            "event_type IN ("
            "'draft_created', 'draft_expired', 'authorization_created', "
            "'authorization_consumed', 'authorization_failed', "
            "'submission_started', 'submission_result', 'status_transition', "
            "'reconciliation_attempted', 'reconciliation_result', "
            "'cancellation_requested', 'cancellation_result', "
            "'cancellation_request_created', 'cancellation_request_invalidated')",
            name="ck_order_events_type",
        ),
        _owned_ref(["draft_id"], "order_drafts", "fk_order_events_owner_draft"),
        _owned_ref(["order_id"], "orders", "fk_order_events_owner_order"),
    )

    event_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    draft_id: Mapped[str | None] = mapped_column(String(36))
    order_id: Mapped[str | None] = mapped_column(String(36))
    account_id: Mapped[str | None] = mapped_column(String(128))
    event_type: Mapped[str] = mapped_column(String(40), nullable=False)
    actor: Mapped[str] = mapped_column(String(16), nullable=False)
    previous_state: Mapped[str | None] = mapped_column(String(32))
    next_state: Mapped[str | None] = mapped_column(String(32))
    code: Mapped[str | None] = mapped_column(String(64))
    details_schema_version: Mapped[int] = mapped_column(Integer, nullable=False)
    details_json: Mapped[str] = mapped_column(Text, nullable=False)
    deduplication_key: Mapped[str] = mapped_column(String(160), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)


class ReconciliationGateRecord(Owned, Base):
    __tablename__ = "order_reconciliation_gates"
    __table_args__ = (UniqueConstraint("user_id", "provider", "account_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    account_id: Mapped[str] = mapped_column(String(128), nullable=False)
    last_attempt_at_us: Mapped[int] = mapped_column(BigInteger, nullable=False)


class ConnectionRecord(Owned, Base):
    __tablename__ = "connections"
    __table_args__ = (
        _owner_key("connections"),
        UniqueConstraint("upstream_binding", name="uq_connections_upstream_binding"),
    )

    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    provider_route: Mapped[str] = mapped_column(String(32), nullable=False)
    environment: Mapped[str] = mapped_column(String(16), nullable=False)
    credential_reference: Mapped[str] = mapped_column(String(128), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False)
    credential_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    upstream_binding: Mapped[str | None] = mapped_column(String(160), nullable=True)


class ConnectionCredentialRecord(Owned, Base):
    __tablename__ = "connection_credentials"
    __table_args__ = (
        _owned_ref(["connection_id"], "connections", "fk_connection_credentials_owner"),
    )

    connection_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    key_version: Mapped[int] = mapped_column(Integer, nullable=False)
    nonce: Mapped[bytes] = mapped_column(LargeBinary(12), nullable=False)
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)


class ProviderAppCredentialRecord(Owned, Base):
    __tablename__ = "provider_app_credentials"

    provider: Mapped[str] = mapped_column(String(32), primary_key=True)
    key_version: Mapped[int] = mapped_column(Integer, nullable=False)
    nonce: Mapped[bytes] = mapped_column(LargeBinary(12), nullable=False)
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)


class AccountRouteRecord(Owned, Base):
    __tablename__ = "account_routes"
    __table_args__ = (
        UniqueConstraint("connection_id", "upstream_account_id"),
        _owned_ref(["connection_id"], "connections", "fk_account_routes_owner_conn"),
    )

    account_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    connection_id: Mapped[str] = mapped_column(String(128), nullable=False)
    upstream_account_id: Mapped[str] = mapped_column(String(128), nullable=False)
    included: Mapped[bool] = mapped_column(Boolean, nullable=False)
    trade_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    nickname: Mapped[str | None] = mapped_column(String(60))


class CancellationAttemptRecord(Owned, Base):
    __tablename__ = "cancellation_attempts"

    account_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    broker_order_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    state: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)


class ImportedCancellationEventRecord(Owned, Base):
    __tablename__ = "imported_cancellation_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[str] = mapped_column(String(128), nullable=False)
    broker_order_id: Mapped[str] = mapped_column(String(128), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    state: Mapped[str] = mapped_column(String(32), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)


class BotTokenRecord(Owned, Base):
    __tablename__ = "bot_tokens"
    __table_args__ = (
        CheckConstraint(
            "role IN ('macro', 'research', 'post_trade_review')",
            name="ck_bot_tokens_role",
        ),
        Index(
            "ix_bot_tokens_active_name",
            "user_id",
            "name",
            unique=True,
            sqlite_where=text("revoked_at IS NULL"),
            postgresql_where=text("revoked_at IS NULL"),
        ),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(UtcTimestamp())


class BrowserSessionRecord(Owned, Base):
    __tablename__ = "browser_sessions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(UtcTimestamp())


class BotTokenCallRecord(Base):
    __tablename__ = "bot_token_calls"
    __table_args__ = (Index("ix_bot_token_calls_token_id", "token_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id"), index=True
    )
    token_id: Mapped[str | None] = mapped_column(String(32))
    token_name: Mapped[str | None] = mapped_column(String(64))
    role: Mapped[str | None] = mapped_column(String(32))
    method: Mapped[str] = mapped_column(String(16), nullable=False)
    path: Mapped[str] = mapped_column(String(512), nullable=False)
    route: Mapped[str | None] = mapped_column(String(256))
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    status_code: Mapped[int] = mapped_column(Integer, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)


class ResearchThesisRecord(Owned, Base):
    __tablename__ = "research_theses"
    __table_args__ = (
        CheckConstraint(
            "(memo_role = 'macro' AND regime IS NOT NULL"
            " AND regime IN ('risk_on', 'neutral', 'defensive')"
            " AND symbol IS NULL AND score IS NULL AND earnings_flag IS NULL)"
            " OR (memo_role = 'research' AND regime IS NULL AND symbol IS NOT NULL"
            " AND score IS NOT NULL AND earnings_flag IS NOT NULL)"
            " OR (memo_role = 'post_trade_review' AND regime IS NULL"
            " AND symbol IS NULL AND score IS NULL AND earnings_flag IS NULL)",
            name="ck_research_theses_shape",
        ),
        CheckConstraint(
            "score IS NULL OR CAST(score AS REAL) BETWEEN -1 AND 1",
            name="ck_research_theses_score",
        ),
        CheckConstraint(
            "confidence IS NULL OR CAST(confidence AS REAL) BETWEEN 0 AND 1",
            name="ck_research_theses_confidence",
        ),
        Index("ix_research_theses_role", "memo_role", "id"),
        Index("ix_research_theses_symbol", "symbol", "id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    memo_role: Mapped[str] = mapped_column(String(32), nullable=False)
    token_id: Mapped[str] = mapped_column(String(32), nullable=False)
    token_name: Mapped[str] = mapped_column(String(64), nullable=False)
    as_of: Mapped[date] = mapped_column(Date, nullable=False)
    symbol: Mapped[str | None] = mapped_column(String(16))
    regime: Mapped[str | None] = mapped_column(String(16))
    score: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    earnings_flag: Mapped[bool | None] = mapped_column(Boolean)
    confidence: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    catalysts_json: Mapped[str | None] = mapped_column(Text)
    invalidation_rule: Mapped[str | None] = mapped_column(Text)
    sources_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)


class DailyBarRecord(Base):
    __tablename__ = "daily_bars"

    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    bar_date: Mapped[date] = mapped_column(Date, primary_key=True)
    open: Mapped[Decimal] = mapped_column(ExactDecimal(), nullable=False)
    high: Mapped[Decimal] = mapped_column(ExactDecimal(), nullable=False)
    low: Mapped[Decimal] = mapped_column(ExactDecimal(), nullable=False)
    close: Mapped[Decimal] = mapped_column(ExactDecimal(), nullable=False)
    volume: Mapped[int] = mapped_column(BigInteger, nullable=False)
    adjusted_close: Mapped[Decimal] = mapped_column(ExactDecimal(), nullable=False)
    source: Mapped[str] = mapped_column(String(64), nullable=False)


class UniverseSymbolRecord(Base):
    __tablename__ = "universe_symbols"

    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    asset_class: Mapped[str] = mapped_column(String(64), nullable=False)
    avg_dollar_volume: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    active: Mapped[bool] = mapped_column(Boolean, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)


class RiskLimitsRecord(Base):
    __tablename__ = "risk_limits"

    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), primary_key=True
    )
    max_position_weight: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    max_daily_loss_pct: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    max_drawdown_pct: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    updated_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)


class StrategyMandateRecord(Owned, Base):
    __tablename__ = "strategy_mandates"
    __table_args__ = (
        CheckConstraint(
            "environment IN ('paper', 'fixture')",
            name="ck_strategy_mandates_environment",
        ),
        _owner_key("strategy_mandates"),
        Index(
            "ix_strategy_mandates_strategy_account",
            "user_id",
            "strategy_id",
            "account_id",
            unique=True,
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    strategy_id: Mapped[str] = mapped_column(String(64), nullable=False)
    strategy_revision: Mapped[int | None] = mapped_column(Integer)
    account_id: Mapped[str] = mapped_column(String(128), nullable=False)
    environment: Mapped[str] = mapped_column(String(16), nullable=False)
    allowed_symbols_json: Mapped[str] = mapped_column(Text, nullable=False)
    max_position_weight: Mapped[Decimal] = mapped_column(ExactDecimal(), nullable=False)
    max_daily_notional_usd: Mapped[Decimal] = mapped_column(
        ExactDecimal(), nullable=False
    )
    max_daily_orders: Mapped[int] = mapped_column(Integer, nullable=False)
    max_daily_loss_pct: Mapped[Decimal] = mapped_column(ExactDecimal(), nullable=False)
    max_drawdown_pct: Mapped[Decimal] = mapped_column(ExactDecimal(), nullable=False)
    market_hours_only: Mapped[bool] = mapped_column(Boolean, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)


class MandateOrderRecord(Owned, Base):
    __tablename__ = "mandate_orders"
    __table_args__ = (
        Index("ix_mandate_orders_mandate_date", "mandate_id", "trading_date"),
        _owned_ref(["draft_id"], "order_drafts", "fk_mandate_orders_owner_draft"),
        _owned_ref(
            ["mandate_id"], "strategy_mandates", "fk_mandate_orders_owner_mandate"
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    draft_id: Mapped[str] = mapped_column(String(36), nullable=False, unique=True)
    mandate_id: Mapped[str] = mapped_column(String(36), nullable=False)
    mandate_version: Mapped[int] = mapped_column(Integer, nullable=False)
    run_id: Mapped[str] = mapped_column(String(64), nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    notional_usd: Mapped[Decimal] = mapped_column(ExactDecimal(), nullable=False)
    trading_date: Mapped[date] = mapped_column(Date, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)


class BacktestRunRecord(Owned, Base):
    __tablename__ = "backtest_runs"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "strategy_id",
            "trial_number",
            name="uq_backtest_runs_strategy_id_trial",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    strategy_id: Mapped[str] = mapped_column(String(64), nullable=False)
    strategy_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    strategy: Mapped[str] = mapped_column(String(64), nullable=False)
    params: Mapped[str] = mapped_column(Text, nullable=False)
    trial_number: Mapped[int] = mapped_column(Integer, nullable=False)
    holdout: Mapped[bool] = mapped_column(Boolean, nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)
    sessions: Mapped[int] = mapped_column(Integer, nullable=False)
    initial_cash: Mapped[Decimal] = mapped_column(ExactDecimal(), nullable=False)
    fee_bps: Mapped[Decimal] = mapped_column(ExactDecimal(), nullable=False)
    slippage_bps: Mapped[Decimal] = mapped_column(ExactDecimal(), nullable=False)
    trade_count: Mapped[int] = mapped_column(Integer, nullable=False)
    final_equity: Mapped[Decimal] = mapped_column(ExactDecimal(), nullable=False)
    total_return: Mapped[Decimal] = mapped_column(ExactDecimal(), nullable=False)
    annual_return: Mapped[Decimal] = mapped_column(ExactDecimal(), nullable=False)
    max_drawdown: Mapped[Decimal] = mapped_column(ExactDecimal(), nullable=False)
    sharpe: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    turnover: Mapped[Decimal] = mapped_column(ExactDecimal(), nullable=False)
    benchmark_symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    benchmark_final_equity: Mapped[Decimal] = mapped_column(
        ExactDecimal(), nullable=False
    )
    benchmark_total_return: Mapped[Decimal] = mapped_column(
        ExactDecimal(), nullable=False
    )
    benchmark_annual_return: Mapped[Decimal] = mapped_column(
        ExactDecimal(), nullable=False
    )
    benchmark_max_drawdown: Mapped[Decimal] = mapped_column(
        ExactDecimal(), nullable=False
    )
    benchmark_sharpe: Mapped[Decimal | None] = mapped_column(ExactDecimal())
    benchmark_turnover: Mapped[Decimal] = mapped_column(ExactDecimal(), nullable=False)
    data_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    equity_curve: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)


class StrategyRevisionRecord(Base):
    """One immutable (factory, params) pair a strategy id has stood for.

    An authored revision also keeps the owner's description, which is prose
    for people and is never read by the engine.
    """

    __tablename__ = "strategy_revisions"

    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), primary_key=True
    )
    strategy_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, primary_key=True)
    strategy: Mapped[str] = mapped_column(String(64), nullable=False)
    params_json: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)


class StrategyScheduleRecord(Base):
    __tablename__ = "strategy_schedules"

    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), primary_key=True
    )
    strategy_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    strategy_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    strategy: Mapped[str] = mapped_column(String(64), nullable=False)
    params_json: Mapped[str] = mapped_column(Text, nullable=False)
    run_at: Mapped[str] = mapped_column(String(5), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)


class PilotScheduleRecord(Base):
    __tablename__ = "pilot_schedules"

    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), primary_key=True
    )
    strategy_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    strategy_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    mandate_id: Mapped[str] = mapped_column(String(36), nullable=False)
    trading_date: Mapped[date] = mapped_column(Date, nullable=False)
    approved_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)
    attempted_at: Mapped[datetime | None] = mapped_column(UtcTimestamp())
    draft_id: Mapped[str | None] = mapped_column(String(36))


class DeskJobRunRecord(Owned, Base):
    __tablename__ = "desk_job_runs"
    __table_args__ = (UniqueConstraint("user_id", "trading_date", "job", "key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    trading_date: Mapped[date] = mapped_column(Date, nullable=False)
    job: Mapped[str] = mapped_column(String(32), nullable=False)
    key: Mapped[str] = mapped_column(String(64), nullable=False)
    scheduled_for: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)
    started_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(UtcTimestamp())
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    detail_json: Mapped[str] = mapped_column(Text, nullable=False)


class DeskAlertRecord(Owned, Base):
    __tablename__ = "desk_alerts"
    __table_args__ = (
        UniqueConstraint("user_id", "trading_date", "job", "key", "code"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    trading_date: Mapped[date] = mapped_column(Date, nullable=False)
    job: Mapped[str] = mapped_column(String(32), nullable=False)
    key: Mapped[str] = mapped_column(String(64), nullable=False)
    code: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False)
    sent_at: Mapped[datetime | None] = mapped_column(UtcTimestamp())
    channel: Mapped[str | None] = mapped_column(String(16))
    last_error: Mapped[str | None] = mapped_column(String(64))


class UserRecord(Base):
    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("issuer", "subject", name="uq_users_identity"),
        Index(
            "uq_users_single_legacy_owner",
            "is_legacy_owner",
            unique=True,
            sqlite_where=text("is_legacy_owner"),
            postgresql_where=text("is_legacy_owner"),
        ),
        CheckConstraint(
            "admitted_via IN ('invited', 'open')", name="ck_users_admitted_via"
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    issuer: Mapped[str] = mapped_column(String(512), nullable=False)
    subject: Mapped[str] = mapped_column(String(255), nullable=False)
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true")
    )
    is_legacy_owner: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=false()
    )
    created_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)
    verified_at: Mapped[datetime | None] = mapped_column(UtcTimestamp())
    admitted_via: Mapped[str | None] = mapped_column(String(16))


class DeskPreferenceRecord(Base):
    __tablename__ = "desk_preferences"

    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    automation_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=false()
    )
    email_alerts_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=false()
    )
    verified_destination_ref: Mapped[str | None] = mapped_column(String(64))
    destination_since: Mapped[datetime | None] = mapped_column(UtcTimestamp())
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    updated_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)


class DeskDispatchCursorRecord(Base):
    __tablename__ = "desk_dispatch_cursor"

    name: Mapped[str] = mapped_column(String(32), primary_key=True)
    last_served_user_id: Mapped[str | None] = mapped_column(String(36))
    bars_synced_on: Mapped[date | None] = mapped_column(Date)
    bars_sync_lease_until: Mapped[datetime | None] = mapped_column(UtcTimestamp())
    updated_at: Mapped[datetime] = mapped_column(UtcTimestamp(), nullable=False)
