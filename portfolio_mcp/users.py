import argparse
import os
import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from portfolio_mcp.database import Database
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


def _user(record: UserRecord) -> User:
    return User(
        record.id,
        record.issuer,
        record.subject,
        record.enabled,
        record.is_legacy_owner,
        record.created_at,
        record.verified_at,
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

    def legacy_owner(self) -> User | None:
        with self._db.sessions() as session:
            record = session.scalar(
                select(UserRecord).where(UserRecord.is_legacy_owner.is_(True))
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
                    .with_for_update()
                )
                if owner is not None:
                    if (owner.issuer, owner.subject) != (issuer, subject):
                        raise OwnerBindingError(
                            "A different identity is already bound as the owner"
                        )
                    return _user(owner)
                existing = session.scalar(
                    select(UserRecord).where(
                        UserRecord.issuer == issuer, UserRecord.subject == subject
                    )
                )
                if existing is not None:
                    raise OwnerBindingError(
                        "This identity already exists as a non-owner user"
                    )
                record = UserRecord(
                    id=str(uuid.uuid4()),
                    issuer=issuer,
                    subject=subject,
                    enabled=True,
                    is_legacy_owner=True,
                    created_at=self._db.now(),
                    verified_at=None,
                )
                session.add(record)
                session.flush()
                return _user(record)
        except IntegrityError:
            raise OwnerBindingError(
                "Owner binding conflicted with a concurrent change; retry"
            ) from None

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
        "bind-owner", help="Pin the Clerk identity that owns the existing desk"
    )
    bind.add_argument("--issuer", default=os.environ.get("CLERK_ISSUER"))
    bind.add_argument(
        "--subject", default=os.environ.get("PORTFOLIO_OWNER_CLERK_SUBJECT")
    )
    commands.add_parser("show-owner")
    args = parser.parse_args(argv)
    url = resolve_database_url(create_database_url())
    if auto_upgrade_allowed(url) and not reaches_revision(url, USERS_REVISION):
        upgrade_database(url, USERS_REVISION)
    store = UserStore(Database(url, auto_upgrade=False, require_head=False))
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
