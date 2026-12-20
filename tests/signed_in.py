from urllib.parse import parse_qs, urlsplit

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import update

from portfolio_mcp.browser_sessions import BrowserSessionStore
from portfolio_mcp.database import Database
from portfolio_mcp.google_sign_in import (
    GOOGLE_ISSUER,
    GoogleSettings,
    GoogleSignIn,
    SignInAttempt,
)
from portfolio_mcp.schema import UserRecord
from portfolio_mcp.users import UserStore

ISSUER = GOOGLE_ISSUER
DASHBOARD = "https://testserver"
CLIENT_ID = "desk.apps.googleusercontent.com"
OWNER_SUBJECT = "100000000000000000001"
SESSION_COOKIE = "__Host-portfolio_session"


def settings(owner: str = OWNER_SUBJECT) -> GoogleSettings:
    return GoogleSettings(CLIENT_ID, "client-secret", DASHBOARD, owner)


class FakeGoogle(GoogleSignIn):
    """Google that vouches for whichever account the code names."""

    def __init__(self, owner: str = OWNER_SUBJECT) -> None:
        super().__init__(settings(owner), lambda url: {"keys": []})

    def subject(self, code: str, attempt: SignInAttempt) -> str:
        return code


def cookie(subject: str = OWNER_SUBJECT) -> dict[str, str]:
    return {"Cookie": f"{SESSION_COOKIE}=session-{subject}"}


OWNER = cookie()


def open_session(database_url: str, subject: str) -> dict[str, str]:
    """A signed-in session for an account that is already provisioned."""
    database = Database(database_url)
    user = UserStore(database).find(ISSUER, subject)
    assert user is not None
    BrowserSessionStore(database).create(user.id, f"session-{subject}")
    return cookie(subject)


def sign_in(app: FastAPI, subject: str) -> tuple[TestClient, str | None]:
    """Run the whole redirect flow; the client holds the session if admitted."""
    client = TestClient(app, base_url=DASHBOARD, follow_redirects=False)
    started = client.get("/api/auth/google/start")
    state = parse_qs(urlsplit(started.headers["location"]).query)["state"][0]
    finished = client.get(
        "/api/auth/google/callback", params={"code": subject, "state": state}
    )
    assert finished.status_code == 303
    outcome = parse_qs(urlsplit(finished.headers["location"]).query).get("sign_in")
    return client, outcome[0] if outcome else None


def owner_google(database_url: str) -> GoogleSignIn:
    """Sign-in for a desk whose owner is its bound Google account."""
    database = Database(database_url)
    store = UserStore(database)
    owner = store.legacy_owner()
    if owner is None:
        owner = store.bind_owner(ISSUER, OWNER_SUBJECT)
    elif owner.issuer != ISSUER:
        # A fixture desk: hand it to the Google account the tests sign in as.
        with database.unscoped_sessions.begin() as session:
            session.execute(
                update(UserRecord)
                .where(UserRecord.id == owner.id)
                .values(issuer=ISSUER, subject=OWNER_SUBJECT)
            )
        owner = store.get(owner.id)
        assert owner is not None
    open_session(database_url, owner.subject)
    return FakeGoogle(owner.subject)
