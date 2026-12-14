import os
from collections.abc import Callable
from datetime import datetime
from typing import Any, cast

from sqlalchemy import event, or_, select
from sqlalchemy.orm import (
    Mapper,
    ORMExecuteState,
    Session,
    sessionmaker,
    with_loader_criteria,
)

from portfolio_mcp.schema import (
    AccountCapabilityRecord,
    AccountRecord,
    ActivityRecord,
    Base,
    DailyAccountValueRecord,
    DailyBarRecord,
    PositionRecord,
    RefreshProviderOutcomeRecord,
    RefreshRunRecord,
    RiskLimitsRecord,
    TradingSettingsRecord,
    UniverseSymbolRecord,
    UserRecord,
)

TENANT_KEY = "tenant_user_id"
LEGACY_OWNER_KEY = "tenant_is_legacy_owner"
UNSCOPED_KEY = "tenant_unscoped"


class TenantScopeError(RuntimeError):
    pass


SHARED_TABLES = frozenset(
    {
        UserRecord.__tablename__,
        DailyBarRecord.__tablename__,
        UniverseSymbolRecord.__tablename__,
    }
)
LEGACY_SINGLETONS: tuple[type[Base], ...] = (TradingSettingsRecord, RiskLimitsRecord)
INHERITED_PARENTS: dict[type[Base], tuple[str, type[Base]]] = {
    PositionRecord: ("account_id", AccountRecord),
    DailyAccountValueRecord: ("account_id", AccountRecord),
    ActivityRecord: ("account_id", AccountRecord),
    AccountCapabilityRecord: ("account_id", AccountRecord),
    RefreshProviderOutcomeRecord: ("refresh_id", RefreshRunRecord),
}


def _mapped_classes() -> list[type[Base]]:
    return [mapper.class_ for mapper in Base.registry.mappers]


def owned_classes() -> list[type[Base]]:
    return [
        cls
        for cls in _mapped_classes()
        if "user_id" in cls.__table__.columns  # type: ignore[attr-defined]
        and cls.__tablename__ != UserRecord.__tablename__
    ]


def private_classes() -> list[type[Base]]:
    return [*owned_classes(), *INHERITED_PARENTS]


def unclassified_tables() -> set[str]:
    classified = {cls.__tablename__ for cls in private_classes()}  # type: ignore[attr-defined]
    classified |= {cls.__tablename__ for cls in LEGACY_SINGLETONS}  # type: ignore[attr-defined]
    classified |= SHARED_TABLES
    return set(Base.metadata.tables) - classified


def _owner_filter(cls: Any, user_id: str, legacy_owner: bool) -> Any:
    if legacy_owner and cls.__table__.c.user_id.nullable:
        return or_(cls.user_id == user_id, cls.user_id.is_(None))
    return cls.user_id == user_id


def _owner_criteria(user_id: str, legacy_owner: bool) -> list[Any]:
    options: list[Any] = [
        with_loader_criteria(cls, _owner_filter(cls, user_id, legacy_owner))
        for cls in owned_classes()
    ]
    for cls, (column, parent) in INHERITED_PARENTS.items():
        owned_parents = select(parent.id).where(parent.user_id == user_id)  # type: ignore[attr-defined]
        options.append(
            with_loader_criteria(
                cls,
                getattr(cls, column).in_(owned_parents),
                include_aliases=True,
            )
        )
    if not legacy_owner:
        options.extend(
            with_loader_criteria(cls, cls.id.is_(None), include_aliases=True)  # type: ignore[attr-defined]
            for cls in LEGACY_SINGLETONS
        )
    return options


def _touches(state: ORMExecuteState, classes: set[type[Base]]) -> bool:
    mappers: list[Mapper[Any]] = list(state.all_mappers)
    return any(mapper.class_ in classes for mapper in mappers)


@event.listens_for(Session, "do_orm_execute")
def _scope_statement(state: ORMExecuteState) -> None:
    info = state.session.info
    user_id = info.get(TENANT_KEY)
    if user_id is None:
        if not info.get(UNSCOPED_KEY) and _touches(state, set(private_classes())):
            raise TenantScopeError("Private data requires a user scope")
        return
    legacy_owner = bool(info.get(LEGACY_OWNER_KEY))
    if (
        not legacy_owner
        and not (state.is_select)
        and _touches(state, set(LEGACY_SINGLETONS))
    ):
        raise TenantScopeError("Only the desk owner may change shared settings")
    if state.is_insert:
        if _touches(state, set(owned_classes())):
            _require_owned_insert(state, user_id)
        return
    if state.is_select or state.is_update or state.is_delete:
        state.statement = state.statement.options(
            *_owner_criteria(user_id, legacy_owner)
        )


def _require_owned_insert(state: ORMExecuteState, user_id: str) -> None:
    parameters: Any = state.parameters
    rows: list[Any] = (
        [parameters] if isinstance(parameters, dict) else list(parameters or [])
    )
    if not rows:
        params = cast(Any, state.statement).compile().params
        rows = [{"user_id": v} for k, v in params.items() if k.startswith("user_id")]
    if not rows or any(row.get("user_id") != user_id for row in rows):
        raise TenantScopeError("Inserted rows must belong to the current user")


@event.listens_for(Session, "before_flush")
def _stamp_owner(session: Session, flush_context: object, instances: object) -> None:
    user_id = session.info.get(TENANT_KEY)
    if user_id is None:
        private = tuple(private_classes())
        touched = [*session.new, *session.dirty, *session.deleted]
        if not session.info.get(UNSCOPED_KEY) and any(
            isinstance(instance, private) for instance in touched
        ):
            raise TenantScopeError("Private data requires a user scope")
        return
    owned = tuple(owned_classes())
    legacy_owner = bool(session.info.get(LEGACY_OWNER_KEY))
    for instance in [*session.new, *session.dirty, *session.deleted]:
        if not legacy_owner and isinstance(instance, LEGACY_SINGLETONS):
            raise TenantScopeError("Only the desk owner may change shared settings")
    for instance in session.dirty:
        if isinstance(instance, owned) and instance.user_id != user_id:  # type: ignore[attr-defined]
            raise TenantScopeError("Rows cannot change owner")
    with session.no_autoflush:
        for instance in session.new:
            if isinstance(instance, owned):
                current = instance.user_id  # type: ignore[attr-defined]
                if current is None:
                    instance.user_id = user_id  # type: ignore[attr-defined]
                elif current != user_id:
                    raise TenantScopeError("Rows must belong to the current user")
                continue
            parent = INHERITED_PARENTS.get(type(instance))
            if parent is not None:
                column, parent_class = parent
                parent_id = getattr(instance, column)
                if session.get(parent_class, parent_id) is None:
                    raise TenantScopeError("Parent row is not owned by this user")


def session_user_id(session: Session) -> str:
    user_id = session.info.get(TENANT_KEY)
    if not user_id:
        raise TenantScopeError("Private data requires a user scope")
    return user_id


class ScopedDatabase:
    """A database view that only sees and writes one user's private rows."""

    def __init__(
        self,
        database: Any,
        user_id: str,
        *,
        is_legacy_owner: bool = False,
    ) -> None:
        if not user_id:
            raise TenantScopeError("A user id is required")
        self.base = database
        self.user_id = user_id
        self.is_legacy_owner = is_legacy_owner
        self.engine = database.engine
        self.submission_locks = database.submission_locks
        self.clock: Callable[[], datetime] = database.clock
        self.sessions = sessionmaker(
            self.engine,
            expire_on_commit=False,
            info={TENANT_KEY: user_id, LEGACY_OWNER_KEY: is_legacy_owner},
        )

    def now(self) -> datetime:
        return self.base.now()


FIXTURE_ISSUER = "fixture://loopback"


def fixture_owner(database: Any) -> ScopedDatabase:
    """The loopback fixture owner of a scratch database; refused when hosted."""
    if os.environ.get("VERCEL"):
        raise TenantScopeError("Fixture identity is refused when hosted")
    from portfolio_mcp.users import UserStore

    return ScopedDatabase(
        database, UserStore(database).provision_fixture_user(), is_legacy_owner=True
    )


def local_owner(database: Any) -> ScopedDatabase:
    """The desk owner for local tools: a signed-in binding or the scratch fixture."""
    if os.environ.get("PORTFOLIO_FIXTURE_IDENTITY") == "1":
        return fixture_owner(database)
    with database.sessions() as session:
        owner = session.scalar(select(UserRecord).where(UserRecord.is_legacy_owner))
        if (
            owner is None
            or not owner.enabled
            or (owner.verified_at is None and owner.issuer != FIXTURE_ISSUER)
        ):
            raise TenantScopeError(
                "Local tools need a signed-in owner binding or the fixture identity"
            )
        return ScopedDatabase(database, owner.id, is_legacy_owner=True)
