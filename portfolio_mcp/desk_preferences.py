from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from portfolio_mcp.admission import AdmissionPolicy
from portfolio_mcp.alert_recipients import ContactDirectory, mask_address
from portfolio_mcp.auth import Principal, require_browser, require_user
from portfolio_mcp.connection_store import ENCRYPTED, PAPER, ConnectionStore
from portfolio_mcp.database import Database
from portfolio_mcp.schema import (
    DeskDispatchCursorRecord,
    DeskPreferenceRecord,
    UserRecord,
)
from portfolio_mcp.tenancy import ScopedDatabase
from portfolio_mcp.users import User, UserStore

CURSOR = "desk_tick"


class PreferenceConflictError(Exception):
    pass


@dataclass(frozen=True)
class DeskPreferences:
    automation_enabled: bool = False
    email_alerts_enabled: bool = False
    verified_destination_ref: str | None = None
    version: int = 0
    updated_at: datetime | None = None
    destination_since: datetime | None = None


class DeskPreferenceStore:
    """One user's desk preferences, read and written through their scope."""

    def __init__(self, database: ScopedDatabase) -> None:
        self._db = database

    def get(self) -> DeskPreferences:
        with self._db.sessions() as session:
            record = session.get(DeskPreferenceRecord, self._db.user_id)
            return _preferences(record)

    def save(
        self,
        *,
        automation_enabled: bool,
        email_alerts_enabled: bool,
        verified_destination_ref: str | None,
        version: int,
    ) -> DeskPreferences:
        now = self._db.now()
        values: dict[str, object] = {
            "automation_enabled": automation_enabled,
            "email_alerts_enabled": email_alerts_enabled,
            "verified_destination_ref": verified_destination_ref,
            "version": version + 1,
            "updated_at": now,
        }
        user_id = self._db.user_id
        try:
            with self._db.sessions.begin() as session:
                current = session.get(DeskPreferenceRecord, user_id)
                # Alerts raised before this address was confirmed never go to it.
                kept = current is not None and (
                    current.verified_destination_ref == verified_destination_ref
                )
                values["destination_since"] = (
                    None
                    if verified_destination_ref is None
                    else current.destination_since
                    if kept and current is not None
                    else now
                )
                if version == 0 and current is None:
                    session.add(DeskPreferenceRecord(user_id=user_id, **values))
                else:
                    result = session.execute(
                        update(DeskPreferenceRecord)
                        .where(
                            DeskPreferenceRecord.user_id == user_id,
                            DeskPreferenceRecord.version == version,
                        )
                        .values(**values)
                    )
                    if not getattr(result, "rowcount", 0):
                        raise PreferenceConflictError
        except IntegrityError:
            raise PreferenceConflictError from None
        return self.get()


def _preferences(record: DeskPreferenceRecord | None) -> DeskPreferences:
    if record is None:
        return DeskPreferences()
    return DeskPreferences(
        record.automation_enabled,
        record.email_alerts_enabled,
        record.verified_destination_ref,
        record.version,
        record.updated_at,
        record.destination_since,
    )


def preferences_for(database: Database, user_id: str) -> DeskPreferences:
    """Scheduler-side read of one user's preferences; never used by requests."""
    with database.unscoped_sessions() as session:
        return _preferences(session.get(DeskPreferenceRecord, user_id))


class EligibleDeskUsers:
    """Enabled, admitted users who turned scheduled jobs on."""

    def __init__(self, database: Database, policy: AdmissionPolicy) -> None:
        self._db = database
        self._policy = policy
        self._users = UserStore(database)

    def eligible(self) -> Sequence[str]:
        if not self._policy.configured:
            return []
        with self._db.unscoped_sessions() as session:
            rows = session.scalars(
                select(UserRecord)
                .join(
                    DeskPreferenceRecord, DeskPreferenceRecord.user_id == UserRecord.id
                )
                .where(
                    UserRecord.enabled.is_(True),
                    DeskPreferenceRecord.automation_enabled.is_(True),
                )
            ).all()
            admitted = [
                row.id
                for row in rows
                if self._policy.admits(
                    User(
                        row.id,
                        row.issuer,
                        row.subject,
                        row.enabled,
                        row.is_legacy_owner,
                        row.created_at,
                        row.verified_at,
                        row.admitted_via,
                    )
                )
            ]
            return sorted(admitted)

    def still_eligible(self, user_id: str) -> bool:
        user = self._users.get(user_id)
        if not self._policy.admits(user):
            return False
        return preferences_for(self._db, user_id).automation_enabled


class DispatchCursorStore:
    def __init__(self, database: Database, name: str = CURSOR) -> None:
        self._db = database
        self._name = name

    def last_served(self) -> str | None:
        with self._db.sessions() as session:
            record = session.get(DeskDispatchCursorRecord, self._name)
            return record.last_served_user_id if record else None

    def mark_served(self, user_id: str) -> None:
        with self._db.sessions.begin() as session:
            record = session.get(DeskDispatchCursorRecord, self._name)
            if record is None:
                session.add(
                    DeskDispatchCursorRecord(
                        name=self._name,
                        last_served_user_id=user_id,
                        updated_at=self._db.now(),
                    )
                )
                return
            record.last_served_user_id = user_id
            record.updated_at = self._db.now()

    def claim_bar_sync(self, day: date, lease: timedelta) -> str:
        """Takes the day's shared bar sync: "claimed", "done" or "busy".

        The claim is a lease, so a tick killed mid-sync lets a later one retry;
        the day counts as synced only after `finish_bar_sync`.
        """
        now = self._db.now()
        try:
            with self._db.sessions.begin() as session:
                record = session.get(DeskDispatchCursorRecord, self._name)
                if record is None:
                    session.add(
                        DeskDispatchCursorRecord(
                            name=self._name,
                            bars_sync_lease_until=now + lease,
                            updated_at=now,
                        )
                    )
                    return "claimed"
                if record.bars_synced_on is not None and record.bars_synced_on >= day:
                    return "done"
                held = record.bars_sync_lease_until
                if held is not None and held > now:
                    return "busy"
                lease_column = DeskDispatchCursorRecord.bars_sync_lease_until
                claimed = session.execute(
                    update(DeskDispatchCursorRecord)
                    .where(
                        DeskDispatchCursorRecord.name == self._name,
                        lease_column.is_(None)
                        if held is None
                        else lease_column == held,
                    )
                    .values(bars_sync_lease_until=now + lease)
                )
                return "claimed" if getattr(claimed, "rowcount", 0) else "busy"
        except IntegrityError:
            return "busy"

    def finish_bar_sync(self, day: date) -> None:
        self._set_bar_sync(bars_synced_on=day, bars_sync_lease_until=None)

    def release_bar_sync(self) -> None:
        self._set_bar_sync(bars_sync_lease_until=None)

    def _set_bar_sync(self, **values: object) -> None:
        with self._db.sessions.begin() as session:
            session.execute(
                update(DeskDispatchCursorRecord)
                .where(DeskDispatchCursorRecord.name == self._name)
                .values(**values, updated_at=self._db.now())
            )


def has_verified_paper_connection(database: ScopedDatabase) -> bool:
    """An active Alpaca paper link whose stored keys match it, or a local fixture."""
    connections = ConnectionStore(database)
    for route in connections.account_routes():
        if not route.active:
            continue
        if route.provider_route == "fixture":
            return True
        if (
            route.provider_route == "alpaca"
            and route.environment == PAPER
            and route.credential_reference == ENCRYPTED
            and connections.credential(route.connection_id) is not None
        ):
            return True
    return False


class SavePreferencesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    automation_enabled: bool
    email_alerts_enabled: bool
    version: int


def register_desk_preference_routes(
    app: FastAPI,
    scoped: Callable[[], ScopedDatabase],
    users: UserStore,
    directory: ContactDirectory | None,
) -> None:
    async def lookup(user_id: str):  # type: ignore[no-untyped-def]
        user = users.get(user_id)
        if directory is None or user is None:
            return None, False
        try:
            return await directory.primary_contact(user.subject), True
        except Exception:
            return None, False

    async def contact(user_id: str, reference: str | None) -> dict[str, str] | None:
        if reference is None:
            return None
        current, reachable = await lookup(user_id)
        if not reachable or current is None:
            return {"masked": "unavailable", "status": "unavailable"}
        status = "verified" if current.reference == reference else "changed"
        return {"masked": mask_address(current.address), "status": status}

    async def body(user_id: str, preferences: DeskPreferences) -> dict[str, object]:
        return {
            "preferences": {
                "automation_enabled": preferences.automation_enabled,
                "email_alerts_enabled": preferences.email_alerts_enabled,
                "contact": await contact(user_id, preferences.verified_destination_ref),
                "version": preferences.version,
                "updated_at": preferences.updated_at,
            }
        }

    async def verified_reference(user_id: str) -> str:
        found, reachable = await lookup(user_id)
        if not reachable:
            raise HTTPException(
                status_code=503, detail="Your sign-in email could not be checked"
            )
        if found is None:
            raise HTTPException(
                status_code=422, detail="Verify your sign-in email first"
            )
        return found.reference

    @app.get("/api/desk/preferences")
    async def get_preferences(
        _: Annotated[Principal, Depends(require_browser)],
    ) -> dict[str, object]:
        database = scoped()
        return await body(database.user_id, DeskPreferenceStore(database).get())

    @app.put("/api/desk/preferences")
    async def save_preferences(
        request: SavePreferencesRequest,
        _: Annotated[Principal, Depends(require_browser)],
        __: Annotated[str, Depends(require_user)],
    ) -> dict[str, object]:
        database = scoped()
        store = DeskPreferenceStore(database)
        current = store.get()
        if (
            request.automation_enabled
            and not current.automation_enabled
            and not has_verified_paper_connection(database)
        ):
            raise HTTPException(
                status_code=422,
                detail="Link a verified paper account before running scheduled jobs",
            )
        reference = current.verified_destination_ref
        if not request.email_alerts_enabled:
            reference = None
        elif not current.email_alerts_enabled or reference is None:
            reference = await verified_reference(database.user_id)
        try:
            saved = store.save(
                automation_enabled=request.automation_enabled,
                email_alerts_enabled=request.email_alerts_enabled,
                verified_destination_ref=reference,
                version=request.version,
            )
        except PreferenceConflictError:
            raise HTTPException(
                status_code=409, detail="Desk preferences changed; reload and retry"
            ) from None
        return await body(database.user_id, saved)
