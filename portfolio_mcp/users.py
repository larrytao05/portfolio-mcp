import argparse
import os
import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import insert, inspect, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import defer

from portfolio_mcp.database import Database
from portfolio_mcp.google_sign_in import GOOGLE_ISSUER
from portfolio_mcp.schema import UserRecord

FIXTURE_ISSUER = "fixture://loopback"
FIXTURE_OWNER_SUBJECT = "fixture-owner"


class OwnerBindingError(Exception):
    pass


@dataclass(frozen=True)
class User:
    id: str
    issuer: str
    subject: str
    enabled: bool
    is_legacy_owner: bool
    created_at: datetime
    verified_at: datetime | None
    admitted_via: str | None = None


# Owner lookups skip admitted_via (revision 0033) so bind-owner works at 0029.
OWNER_ONLY = defer(UserRecord.admitted_via)


def _user(record: UserRecord) -> User:
    loaded = "admitted_via" not in inspect(record).unloaded
    return User(
        record.id,
        record.issuer,
        record.subject,
        record.enabled,
        record.is_legacy_owner,
        record.created_at,
        record.verified_at,
        record.admitted_via if loaded else None,
    )


class UserStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    def get(self, user_id: str) -> User | None:
        with self._db.sessions() as session:
            record = session.get(UserRecord, user_id)
            return _user(record) if record is not None else None

    def find(self, issuer: str, subject: str) -> User | None:
        with self._db.sessions() as session:
            record = session.scalar(
                select(UserRecord).where(
                    UserRecord.issuer == issuer, UserRecord.subject == subject
                )
            )
            return _user(record) if record is not None else None

    def enabled_ids(self) -> list[str]:
        with self._db.sessions() as session:
            return list(
                session.scalars(select(UserRecord.id).where(UserRecord.enabled))
            )

    def all(self) -> list[User]:
        with self._db.sessions() as session:
            return [
                _user(record)
                for record in session.scalars(
                    select(UserRecord).order_by(UserRecord.created_at)
                )
            ]

    def legacy_owner(self) -> User | None:
        with self._db.sessions() as session:
            record = session.scalar(
                select(UserRecord)
                .where(UserRecord.is_legacy_owner.is_(True))
                .options(OWNER_ONLY)
            )
            return _user(record) if record is not None else None

    def bind_owner(self, issuer: str, subject: str) -> User:
        if not issuer or not subject:
            raise OwnerBindingError("Owner issuer and subject are required")
        try:
            with self._db.sessions.begin() as session:
                owner = session.scalar(
                    select(UserRecord)
                    .where(UserRecord.is_legacy_owner.is_(True))
                    .options(OWNER_ONLY)
                    .with_for_update()
                )
                if owner is not None:
                    if (owner.issuer, owner.subject) != (issuer, subject):
                        raise OwnerBindingError(
                            "A different identity is already bound as the owner"
                        )
                    return _user(owner)
                existing = session.scalar(
                    select(UserRecord.id).where(
                        UserRecord.issuer == issuer, UserRecord.subject == subject
                    )
                )
                if existing is not None:
                    raise OwnerBindingError(
                        "This identity already exists as a non-owner user"
                    )
                bound = User(
                    str(uuid.uuid4()), issuer, subject, True, True, self._db.now(), None
                )
                session.execute(
                    insert(UserRecord).values(
                        id=bound.id,
                        issuer=issuer,
                        subject=subject,
                        enabled=True,
                        is_legacy_owner=True,
                        created_at=bound.created_at,
                        verified_at=None,
                    )
                )
                return bound
        except IntegrityError:
            raise OwnerBindingError(
                "Owner binding conflicted with a concurrent change; retry"
            ) from None

    def invite(self, issuer: str, subject: str) -> User:
        """Provision an invitation the person accepted; never re-enables anyone."""
        if not issuer or not subject:
            raise OwnerBindingError("Issuer and subject are required")
        try:
            with self._db.sessions.begin() as session:
                record = session.scalar(
                    select(UserRecord)
                    .where(UserRecord.issuer == issuer, UserRecord.subject == subject)
                    .with_for_update()
                )
                if record is None:
                    record = self._new(issuer, subject, "invited")
                    session.add(record)
                elif not record.is_legacy_owner:
                    record.admitted_via = "invited"
                session.flush()
                return _user(record)
        except IntegrityError:
            existing = self.find(issuer, subject)
            if existing is None:
                raise
            return self.invite(issuer, subject)

    def admit_open(self, issuer: str, subject: str) -> User:
        """Create the account on its first verified session in open mode."""
        try:
            with self._db.sessions.begin() as session:
                record = self._new(issuer, subject, "open")
                record.verified_at = self._db.now()
                session.add(record)
                session.flush()
                return _user(record)
        except IntegrityError:
            existing = self.find(issuer, subject)
            if existing is None:
                raise
            return existing

    def set_enabled(self, user_id: str, enabled: bool) -> bool:
        with self._db.sessions.begin() as session:
            result = session.execute(
                update(UserRecord)
                .where(UserRecord.id == user_id)
                .values(enabled=enabled)
            )
            return bool(getattr(result, "rowcount", 0))

    def _new(self, issuer: str, subject: str, admitted_via: str) -> UserRecord:
        return UserRecord(
            id=str(uuid.uuid4()),
            issuer=issuer,
            subject=subject,
            enabled=True,
            is_legacy_owner=False,
            created_at=self._db.now(),
            verified_at=None,
            admitted_via=admitted_via,
        )

    def mark_verified(self, user_id: str) -> None:
        with self._db.sessions.begin() as session:
            session.execute(
                update(UserRecord)
                .where(UserRecord.id == user_id, UserRecord.verified_at.is_(None))
                .values(verified_at=self._db.now())
            )

    def provision_fixture_user(
        self, subject: str = FIXTURE_OWNER_SUBJECT, legacy_owner: bool = True
    ) -> str:
        if legacy_owner:
            return self.bind_owner(FIXTURE_ISSUER, subject).id
        existing = self.find(FIXTURE_ISSUER, subject)
        if existing is not None:
            return existing.id
        with self._db.sessions.begin() as session:
            record = UserRecord(
                id=str(uuid.uuid4()),
                issuer=FIXTURE_ISSUER,
                subject=subject,
                enabled=True,
                is_legacy_owner=False,
                created_at=self._db.now(),
                verified_at=self._db.now(),
            )
            session.add(record)
            return record.id


USERS_REVISION = "20261214_0029"


def main(argv: list[str] | None = None) -> int:
    from portfolio_mcp.bootstrap import create_database_url
    from portfolio_mcp.database import (
        auto_upgrade_allowed,
        reaches_revision,
        resolve_database_url,
        upgrade_database,
    )

    parser = argparse.ArgumentParser(prog="python -m portfolio_mcp.users")
    commands = parser.add_subparsers(dest="command", required=True)
    bind = commands.add_parser(
        "bind-owner", help="Pin the Google account that owns the existing desk"
    )
    bind.add_argument("--issuer", default=GOOGLE_ISSUER)
    bind.add_argument(
        "--subject", default=os.environ.get("PORTFOLIO_OWNER_GOOGLE_SUBJECT")
    )
    commands.add_parser("show-owner")
    commands.add_parser("list", help="Every provisioned user and their state")
    for name, summary in (
        ("invite", "Provision a Google account whose invitation was accepted"),
        ("disable", "Stop a user's sessions, bots, jobs and alerts"),
        ("enable", "Re-enable a disabled user"),
    ):
        command = commands.add_parser(name, help=summary)
        command.add_argument("--issuer", default=GOOGLE_ISSUER)
        command.add_argument("--subject", required=True)
    args = parser.parse_args(argv)
    url = resolve_database_url(create_database_url())
    if auto_upgrade_allowed(url) and not reaches_revision(url, USERS_REVISION):
        upgrade_database(url, USERS_REVISION)
    store = UserStore(Database(url, auto_upgrade=False, require_head=False))
    if args.command == "list":
        for user in store.all():
            state = "enabled" if user.enabled else "disabled"
            via = "owner" if user.is_legacy_owner else user.admitted_via or "-"
            print(f"user {user.id}\t{user.subject}\t{via}\t{state}")
        return 0
    if args.command in {"invite", "disable", "enable"}:
        issuer = (args.issuer or "").rstrip("/")
        if not issuer.startswith("https://"):
            parser.exit(1, "An https --issuer is required\n")
        if args.command == "invite":
            user = store.invite(issuer, args.subject)
        else:
            found = store.find(issuer, args.subject)
            if found is None:
                parser.exit(1, "No such user\n")
            store.set_enabled(found.id, args.command == "enable")
            user = store.get(found.id)
            assert user is not None
        state = "enabled" if user.enabled else "disabled"
        print(
            f"user {user.id}\t{user.subject}\t{user.admitted_via or 'owner'}\t{state}"
        )
        return 0
    if args.command == "bind-owner":
        issuer = (args.issuer or "").strip().rstrip("/")
        subject = (args.subject or "").strip()
        if not issuer.startswith("https://") or not subject:
            parser.exit(1, "An https --issuer and a --subject are required\n")
        try:
            owner = store.bind_owner(issuer, subject)
        except OwnerBindingError as error:
            parser.exit(1, f"{error}\n")
        state = "verified" if owner.verified_at else "pending first sign-in"
        print(f"owner {owner.id}\t{owner.issuer}\t{owner.subject}\t{state}")
        return 0
    owner = store.legacy_owner()
    if owner is None:
        parser.exit(1, "No owner is bound\n")
    state = "verified" if owner.verified_at else "pending first sign-in"
    print(f"owner {owner.id}\t{owner.issuer}\t{owner.subject}\t{state}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
