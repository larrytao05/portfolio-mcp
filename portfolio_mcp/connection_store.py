from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import cast
from uuid import uuid4

from sqlalchemy import delete, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError

from portfolio_mcp.credential_crypto import EncryptedCredential
from portfolio_mcp.execution import ExecutionPreflightError, OrderState
from portfolio_mcp.schema import (
    AccountRouteRecord,
    CancellationAttemptRecord,
    ConnectionCredentialRecord,
    ConnectionRecord,
    ImportedCancellationEventRecord,
    OrderRecord,
)
from portfolio_mcp.tenancy import ScopedDatabase


@dataclass(frozen=True)
class AccountRoute:
    account_id: str
    connection_id: str
    provider_route: str
    environment: str
    upstream_account_id: str
    credential_reference: str
    active: bool
    included: bool
    trade_enabled: bool
    version: int
    credential_version: int = 0
    nickname: str | None = None

    @property
    def relink_required(self) -> bool:
        return self.credential_reference == RELINK_REQUIRED


ENCRYPTED = "encrypted"
RELINK_REQUIRED = "relink_required"
PAPER = "paper"


@dataclass(frozen=True)
class StoredCredential:
    connection_id: str
    upstream_account_id: str
    credential_version: int
    encrypted: EncryptedCredential


class ConnectionBusyError(ValueError):
    pass


class CredentialConflictError(ValueError):
    pass


class ReadOnlyAccountError(ValueError):
    pass


def is_read_only(environment: str) -> bool:
    """Real brokerage accounts are tracked only; paper and fixtures can trade."""
    return environment not in {PAPER, "fixture"}


def paper_binding(upstream_account_id: str) -> str:
    return f"alpaca:paper:{upstream_account_id}"


class ConnectionStore:
    def __init__(self, database: ScopedDatabase) -> None:
        self._sessions = database.sessions
        self._locks = database.submission_locks
        self._clock = database.clock

    @contextmanager
    def _claim_connection(self, connection_id: str) -> Iterator[None]:
        with self._locks.claim(f"connection:{connection_id}") as acquired:
            if not acquired:
                raise ConnectionBusyError("An account action is in progress; try again")
            yield

    def dispatch_cancellation(
        self, route: AccountRoute, dispatch: Callable[[], tuple[int, object]]
    ) -> tuple[int, object]:
        return self._dispatch_owned(route, dispatch, "cancellation")

    def dispatch_submission(
        self, route: AccountRoute, dispatch: Callable[[], tuple[int, object]]
    ) -> tuple[int, object]:
        return self._dispatch_owned(route, dispatch, "submission")

    def _dispatch_owned(
        self,
        route: AccountRoute,
        dispatch: Callable[[], tuple[int, object]],
        action: str,
    ) -> tuple[int, object]:
        try:
            with self._claim_connection(route.connection_id):
                current = self.account_route(route.account_id)
                if (
                    current is None
                    or current != route
                    or not current.active
                    or not current.included
                    or not current.trade_enabled
                    or current.provider_route != "alpaca"
                    or current.credential_reference != ENCRYPTED
                    or current.environment != PAPER
                ):
                    raise ExecutionPreflightError(
                        f"Account route changed before {action}"
                    )
                return dispatch()
        except ConnectionBusyError:
            raise ExecutionPreflightError("Account action is in progress") from None

    def reserve_cancellation(
        self, account_id: str, broker_order_id: str, now: datetime
    ) -> tuple[str, bool]:
        try:
            with self._sessions.begin() as session:
                locked = session.execute(
                    update(AccountRouteRecord)
                    .where(AccountRouteRecord.account_id == account_id)
                    .values(version=AccountRouteRecord.version)
                )
                if not cast(CursorResult[object], locked).rowcount:
                    raise ValueError("Account route unavailable")
                existing_order = session.scalar(
                    select(OrderRecord.id)
                    .where(
                        OrderRecord.account_id == account_id,
                        OrderRecord.state.in_(
                            (
                                OrderState.SUBMITTING,
                                OrderState.UNKNOWN,
                                OrderState.CANCEL_PENDING,
                            )
                        ),
                    )
                    .limit(1)
                )
                if existing_order is not None:
                    raise ValueError("A submission requires reconciliation")
                record = CancellationAttemptRecord(
                    account_id=account_id,
                    broker_order_id=broker_order_id,
                    state="UNKNOWN",
                    created_at=now,
                    updated_at=now,
                )
                session.add(record)
                session.flush()
                session.add(
                    ImportedCancellationEventRecord(
                        account_id=account_id,
                        broker_order_id=broker_order_id,
                        kind="reserved",
                        state="UNKNOWN",
                        occurred_at=now,
                    )
                )
                return record.state, True
        except IntegrityError:
            state = self.cancellation_state(account_id, broker_order_id)
            if state is None:
                raise
            return state, False

    def cancellation_state(self, account_id: str, broker_order_id: str) -> str | None:
        with self._sessions() as session:
            record = session.get(
                CancellationAttemptRecord, (account_id, broker_order_id)
            )
            return record.state if record else None

    def finish_cancellation(
        self,
        account_id: str,
        broker_order_id: str,
        state: str,
        now: datetime,
        *,
        kind: str = "result",
    ) -> None:
        if kind not in {"result", "reconciliation"}:
            raise ValueError("Invalid cancellation event kind")
        if state not in {"UNKNOWN", "CANCEL_PENDING", "CANCELED", "FILLED", "REJECTED"}:
            raise ValueError("Invalid cancellation state")
        with self._sessions.begin() as session:
            result = session.execute(
                update(CancellationAttemptRecord)
                .where(
                    CancellationAttemptRecord.account_id == account_id,
                    CancellationAttemptRecord.broker_order_id == broker_order_id,
                    CancellationAttemptRecord.state.in_(("UNKNOWN", "CANCEL_PENDING")),
                )
                .values(state=state, updated_at=now)
            )
            if not cast(CursorResult[object], result).rowcount:
                raise ValueError("Cancellation is not unresolved")
            session.add(
                ImportedCancellationEventRecord(
                    account_id=account_id,
                    broker_order_id=broker_order_id,
                    kind=kind,
                    state=state,
                    occurred_at=now,
                )
            )

    def unresolved_cancellations(self, account_id: str) -> list[dict[str, str]]:
        with self._sessions() as session:
            records = session.scalars(
                select(CancellationAttemptRecord).where(
                    CancellationAttemptRecord.account_id == account_id,
                    CancellationAttemptRecord.state.in_(("UNKNOWN", "CANCEL_PENDING")),
                )
            )
            return [
                {"broker_order_id": record.broker_order_id, "state": record.state}
                for record in records
            ]

    def cancellation_attempts(self, account_id: str) -> list[dict[str, str]]:
        with self._sessions() as session:
            records = session.scalars(
                select(CancellationAttemptRecord)
                .where(CancellationAttemptRecord.account_id == account_id)
                .order_by(CancellationAttemptRecord.created_at.desc())
            )
            return [
                {
                    "broker_order_id": record.broker_order_id,
                    "state": record.state,
                    "created_at": record.created_at.isoformat(),
                    "updated_at": record.updated_at.isoformat(),
                }
                for record in records
            ]

    def cancellation_events(self, account_id: str) -> list[dict[str, str]]:
        with self._sessions() as session:
            records = session.scalars(
                select(ImportedCancellationEventRecord)
                .where(ImportedCancellationEventRecord.account_id == account_id)
                .order_by(ImportedCancellationEventRecord.id)
            )
            return [
                {
                    "broker_order_id": record.broker_order_id,
                    "kind": record.kind,
                    "state": record.state,
                    "occurred_at": record.occurred_at.isoformat(),
                }
                for record in records
            ]

    def has_unresolved_cancellations(self, account_id: str) -> bool:
        with self._sessions() as session:
            return (
                session.scalar(
                    select(CancellationAttemptRecord.account_id)
                    .where(
                        CancellationAttemptRecord.account_id == account_id,
                        CancellationAttemptRecord.state.in_(
                            ("UNKNOWN", "CANCEL_PENDING")
                        ),
                    )
                    .limit(1)
                )
                is not None
            )

    def save_connection(
        self,
        connection_id: str,
        provider_route: str,
        environment: str,
        credential_reference: str,
        active: bool,
    ) -> None:
        if provider_route not in {"alpaca", "snaptrade", "schwab", "fixture"}:
            raise ValueError("Unknown provider route")
        if environment not in {"live", "paper", "fixture"}:
            raise ValueError("Unknown connection environment")
        with self._claim_connection(connection_id):
            with self._sessions.begin() as session:
                record = session.get(ConnectionRecord, connection_id)
                if record is None:
                    record = ConnectionRecord(id=connection_id)
                    session.add(record)
                elif (
                    record.provider_route,
                    record.environment,
                    record.credential_reference,
                ) != (provider_route, environment, credential_reference):
                    raise ValueError("Connection identity cannot be reassigned")
                record.provider_route = provider_route
                record.environment = environment
                record.credential_reference = credential_reference
                record.active = active

    def save_account_route(
        self,
        account_id: str,
        connection_id: str,
        upstream_account_id: str,
        *,
        included: bool = True,
        trade_enabled: bool = False,
    ) -> None:
        with self._claim_connection(connection_id):
            with self._sessions.begin() as session:
                if session.get(ConnectionRecord, connection_id) is None:
                    raise ValueError("Connection not found")
                record = session.get(AccountRouteRecord, account_id)
                if record is None:
                    record = AccountRouteRecord(account_id=account_id)
                    session.add(record)
                elif (record.connection_id, record.upstream_account_id) != (
                    connection_id,
                    upstream_account_id,
                ):
                    raise ValueError("Account route cannot be reassigned")
                record.connection_id = connection_id
                record.upstream_account_id = upstream_account_id
                record.included = included
                record.trade_enabled = trade_enabled if included else False

    def change_account_settings(
        self,
        account_id: str,
        version: int,
        *,
        included: bool | None = None,
        trade_enabled: bool | None = None,
    ) -> bool:
        route = self.account_route(account_id)
        if route is None:
            return False
        if trade_enabled and is_read_only(route.environment):
            raise ReadOnlyAccountError(
                "Real accounts are read-only; only paper accounts can trade"
            )
        connection_id = route.connection_id
        with self._claim_connection(connection_id):
            with self._sessions.begin() as session:
                active_connection = select(ConnectionRecord.id).where(
                    ConnectionRecord.active.is_(True)
                )
                query = update(AccountRouteRecord).where(
                    AccountRouteRecord.account_id == account_id,
                    AccountRouteRecord.version == version,
                    AccountRouteRecord.connection_id.in_(active_connection),
                )
                if included is not None:
                    values = {
                        "included": included,
                        "version": AccountRouteRecord.version + 1,
                    }
                    if not included:
                        values["trade_enabled"] = False
                else:
                    query = query.where(AccountRouteRecord.included.is_(True))
                    values = {
                        "trade_enabled": bool(trade_enabled),
                        "version": AccountRouteRecord.version + 1,
                    }
                result = cast(
                    CursorResult[object], session.execute(query.values(**values))
                )
                return result.rowcount == 1

    def rename_account(
        self, account_id: str, version: int, nickname: str | None
    ) -> bool:
        with self._sessions.begin() as session:
            result = cast(
                CursorResult[object],
                session.execute(
                    update(AccountRouteRecord)
                    .where(
                        AccountRouteRecord.account_id == account_id,
                        AccountRouteRecord.version == version,
                    )
                    .values(nickname=nickname, version=AccountRouteRecord.version + 1)
                ),
            )
            return result.rowcount == 1

    def disconnect_connection(self, connection_id: str) -> bool:
        with self._claim_connection(connection_id):
            with self._sessions.begin() as session:
                connection = session.get(ConnectionRecord, connection_id)
                if connection is None:
                    return False
                connection.active = False
                connection.credential_version += 1
                session.execute(
                    delete(ConnectionCredentialRecord).where(
                        ConnectionCredentialRecord.connection_id == connection_id
                    )
                )
                session.execute(
                    update(AccountRouteRecord)
                    .where(AccountRouteRecord.connection_id == connection_id)
                    .values(trade_enabled=False, version=AccountRouteRecord.version + 1)
                )
                return True

    def link_paper_account(
        self,
        upstream_account_id: str,
        encrypt: Callable[[str], EncryptedCredential],
    ) -> AccountRoute:
        existing = [
            route
            for route in self.account_routes()
            if route.provider_route == "alpaca"
            and route.environment == PAPER
            and route.upstream_account_id == upstream_account_id
        ]
        if existing:
            route = existing[0]
            if route.active and route.credential_reference == ENCRYPTED:
                raise CredentialConflictError(
                    "This paper account is already linked; replace its keys instead"
                )
            restored = self.store_credentials(
                route.connection_id,
                route.credential_version,
                upstream_account_id,
                encrypt,
            )
            if restored is None:
                raise CredentialConflictError(
                    "Connection changed; refresh and try again"
                )
            return restored
        connection_id = f"conn_{uuid4().hex}"
        account_id = f"acct_{uuid4().hex}"
        encrypted = encrypt(connection_id)
        with self._claim_connection(connection_id):
            try:
                with self._sessions.begin() as session:
                    session.add(
                        ConnectionRecord(
                            id=connection_id,
                            provider_route="alpaca",
                            environment=PAPER,
                            credential_reference=ENCRYPTED,
                            active=True,
                            credential_version=1,
                            upstream_binding=paper_binding(upstream_account_id),
                        )
                    )
                    session.flush()
                    session.add(
                        _credential_record(connection_id, 1, encrypted, self._clock())
                    )
                    session.add(
                        AccountRouteRecord(
                            account_id=account_id,
                            connection_id=connection_id,
                            upstream_account_id=upstream_account_id,
                            included=True,
                            trade_enabled=False,
                        )
                    )
            except IntegrityError:
                raise CredentialConflictError(
                    "This Alpaca paper account cannot be linked"
                ) from None
        route = self.account_route(account_id)
        assert route is not None
        return route

    def store_credentials(
        self,
        connection_id: str,
        expected_version: int,
        upstream_account_id: str,
        encrypt: Callable[[str], EncryptedCredential],
    ) -> AccountRoute | None:
        encrypted = encrypt(connection_id)
        with self._claim_connection(connection_id):
            try:
                with self._sessions.begin() as session:
                    connection = session.get(ConnectionRecord, connection_id)
                    if connection is None or connection.provider_route != "alpaca":
                        return None
                    if connection.credential_version != expected_version:
                        raise CredentialConflictError(
                            "Connection changed; refresh and try again"
                        )
                    routes = list(
                        session.scalars(
                            select(AccountRouteRecord).where(
                                AccountRouteRecord.connection_id == connection_id
                            )
                        )
                    )
                    if (
                        connection.environment != PAPER
                        or len(routes) != 1
                        or routes[0].upstream_account_id != upstream_account_id
                    ):
                        raise CredentialConflictError(
                            "These keys belong to a different Alpaca paper account"
                        )
                    version = connection.credential_version + 1
                    connection.credential_version = version
                    connection.credential_reference = ENCRYPTED
                    connection.active = True
                    connection.upstream_binding = paper_binding(upstream_account_id)
                    routes[0].trade_enabled = False
                    routes[0].version += 1
                    session.execute(
                        delete(ConnectionCredentialRecord).where(
                            ConnectionCredentialRecord.connection_id == connection_id
                        )
                    )
                    session.flush()
                    session.add(
                        _credential_record(
                            connection_id, version, encrypted, self._clock()
                        )
                    )
                    account_id = routes[0].account_id
            except IntegrityError:
                raise CredentialConflictError(
                    "This Alpaca paper account cannot be linked"
                ) from None
        return self.account_route(account_id)

    def credential(self, connection_id: str) -> StoredCredential | None:
        with self._sessions() as session:
            connection = session.get(ConnectionRecord, connection_id)
            record = session.get(ConnectionCredentialRecord, connection_id)
            route = session.scalar(
                select(AccountRouteRecord).where(
                    AccountRouteRecord.connection_id == connection_id
                )
            )
            if (
                connection is None
                or record is None
                or route is None
                or not connection.active
                or connection.credential_reference != ENCRYPTED
                or record.revision != connection.credential_version
            ):
                return None
            return StoredCredential(
                connection_id,
                route.upstream_account_id,
                record.revision,
                EncryptedCredential(
                    record.key_version, record.nonce, record.ciphertext
                ),
            )

    def rotate_credential(
        self, connection_id: str, revision: int, encrypted: EncryptedCredential
    ) -> bool:
        try:
            claim = self._claim_connection(connection_id)
            with claim, self._sessions.begin() as session:
                record = session.get(ConnectionCredentialRecord, connection_id)
                if record is None or record.revision != revision:
                    return False
                record.key_version = encrypted.key_version
                record.nonce = encrypted.nonce
                record.ciphertext = encrypted.ciphertext
                record.updated_at = self._clock()
                return True
        except ConnectionBusyError:
            return False

    def account_routes(self) -> list[AccountRoute]:
        with self._sessions() as session:
            ids = list(session.scalars(select(AccountRouteRecord.account_id)))
        return [
            route for account_id in ids if (route := self.account_route(account_id))
        ]

    def account_route(self, account_id: str) -> AccountRoute | None:
        with self._sessions() as session:
            route = session.get(AccountRouteRecord, account_id)
            if route is None:
                return None
            connection = session.get(ConnectionRecord, route.connection_id)
            if connection is None:
                return None
            return AccountRoute(
                account_id=route.account_id,
                connection_id=connection.id,
                provider_route=connection.provider_route,
                environment=connection.environment,
                upstream_account_id=route.upstream_account_id,
                credential_reference=connection.credential_reference,
                active=connection.active,
                included=route.included,
                trade_enabled=route.trade_enabled,
                version=route.version,
                credential_version=connection.credential_version,
                nickname=route.nickname,
            )


def _credential_record(
    connection_id: str,
    revision: int,
    encrypted: EncryptedCredential,
    now: datetime,
) -> ConnectionCredentialRecord:
    return ConnectionCredentialRecord(
        connection_id=connection_id,
        key_version=encrypted.key_version,
        nonce=encrypted.nonce,
        ciphertext=encrypted.ciphertext,
        revision=revision,
        updated_at=now,
    )
