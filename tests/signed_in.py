from portfolio_mcp.auth import (
    ClerkClaims,
    ClerkSessionError,
    ClerkSettings,
    ClerkVerifier,
)
from portfolio_mcp.database import Database
from portfolio_mcp.users import UserStore

ISSUER = "https://clerk.example.test"
OWNER_SUBJECT = "user_owner"
OWNER_SESSION = "eyJowner.session.token"
OWNER = {"Authorization": f"Bearer {OWNER_SESSION}"}


class StubClerk(ClerkVerifier):
    def __init__(self, issuer: str, subject: str) -> None:
        settings = ClerkSettings(
            ISSUER, frozenset({"https://desk.example.test"}), subject
        )
        super().__init__(settings, lambda url: {"keys": []})
        self._claims = ClerkClaims(issuer, subject, "sess_owner")

    def verify(self, token: str) -> ClerkClaims:
        if token != OWNER_SESSION:
            raise ClerkSessionError("Invalid session token")
        return self._claims


def owner_clerk(database_url: str) -> ClerkVerifier:
    store = UserStore(Database(database_url))
    owner = store.legacy_owner() or store.bind_owner(ISSUER, OWNER_SUBJECT)
    return StubClerk(owner.issuer, owner.subject)
