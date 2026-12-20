"""Dashboard sessions: an opaque cookie whose hash is stored server side."""

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, select, update

from portfolio_mcp.database import Database
from portfolio_mcp.schema import BrowserSessionRecord

SESSION_LIFETIME = timedelta(hours=12)


@dataclass(frozen=True)
class BrowserSession:
    id: str
    user_id: str
    expires_at: datetime


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class BrowserSessionStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    def create(self, user_id: str, token: str | None = None) -> str:
        token = token or secrets.token_urlsafe(32)
        now = self._db.now()
        with self._db.unscoped_sessions.begin() as session:
            session.execute(
                delete(BrowserSessionRecord).where(
                    BrowserSessionRecord.user_id == user_id,
                    BrowserSessionRecord.expires_at <= now,
                )
            )
            session.add(
                BrowserSessionRecord(
                    id=secrets.token_hex(16),
                    user_id=user_id,
                    token_hash=_hash(token),
                    created_at=now,
                    expires_at=now + SESSION_LIFETIME,
                )
            )
        return token

    def find(self, token: str) -> BrowserSession | None:
        """The live session for this cookie; expired and revoked ones are gone."""
        with self._db.unscoped_sessions() as session:
            record = session.scalar(
                select(BrowserSessionRecord).where(
                    BrowserSessionRecord.token_hash == _hash(token)
                )
            )
        if record is None or record.revoked_at is not None:
            return None
        if record.expires_at <= self._db.now():
            return None
        return BrowserSession(record.id, record.user_id, record.expires_at)

    def revoke(self, token: str) -> None:
        with self._db.unscoped_sessions.begin() as session:
            session.execute(
                update(BrowserSessionRecord)
                .where(
                    BrowserSessionRecord.token_hash == _hash(token),
                    BrowserSessionRecord.revoked_at.is_(None),
                )
                .values(revoked_at=self._db.now())
            )

    def revoke_user(self, user_id: str) -> None:
        with self._db.unscoped_sessions.begin() as session:
            session.execute(
                update(BrowserSessionRecord)
                .where(
                    BrowserSessionRecord.user_id == user_id,
                    BrowserSessionRecord.revoked_at.is_(None),
                )
                .values(revoked_at=self._db.now())
            )
