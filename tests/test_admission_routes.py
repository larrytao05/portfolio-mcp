import pytest
from fastapi.testclient import TestClient

from portfolio_mcp.admission import AdmissionPolicy
from portfolio_mcp.api import create_app
from portfolio_mcp.auth import ClerkClaims, ClerkSettings, ClerkVerifier
from portfolio_mcp.database import Database
from portfolio_mcp.fixtures import FixturePortfolioProvider
from portfolio_mcp.users import UserStore

ISSUER = "https://clerk.example.test"
OWNER = "user_owner"


class FakeClerk(ClerkVerifier):
    def __init__(self) -> None:
        super().__init__(
            ClerkSettings(ISSUER, frozenset({"https://desk.example.test"}), OWNER)
        )

    def verify(self, token: str) -> ClerkClaims:
        subject = token.split(".")[1]
        return ClerkClaims(ISSUER, subject, f"sess_{subject}")


def bearer(subject: str) -> dict[str, str]:
    return {"Authorization": f"Bearer eyJ.{subject}.sig"}


@pytest.fixture
def desk(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'portfolio.db'}"

    def build(mode: str) -> tuple[TestClient, UserStore]:
        monkeypatch.setenv("PORTFOLIO_ADMISSION_MODE", mode)
        app = create_app(
            FixturePortfolioProvider(), database_url=url, clerk=FakeClerk()
        )
        return TestClient(app, base_url="https://testserver"), UserStore(Database(url))

    return build


def session_user(client: TestClient, subject: str):
    return client.get("/api/auth/session", headers=bearer(subject))


def test_owner_only_admits_only_the_bound_owner(desk) -> None:
    client, users = desk("owner_only")
    assert session_user(client, OWNER).json()["error"]["code"] == (
        "owner_binding_missing"
    )
    owner = users.bind_owner(ISSUER, OWNER)
    users.invite(ISSUER, "user_friend")

    assert session_user(client, OWNER).json()["user_id"] == owner.id
    response = client.get("/api/accounts", headers=bearer("user_friend"))
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "awaiting_access"
    stranger = client.get("/api/accounts", headers=bearer("user_stranger"))
    assert stranger.status_code == 403
    assert stranger.json()["error"]["code"] == "not_invited"
    assert users.find(ISSUER, "user_stranger") is None


def test_invited_mode_waits_for_explicit_provisioning(desk) -> None:
    client, users = desk("invited")
    users.bind_owner(ISSUER, OWNER)

    waiting = client.get("/api/accounts", headers=bearer("user_friend"))
    assert waiting.status_code == 403
    assert waiting.json()["error"]["code"] == "awaiting_access"
    assert users.find(ISSUER, "user_friend") is None

    invited = users.invite(ISSUER, "user_friend")
    assert session_user(client, "user_friend").json()["user_id"] == invited.id


def test_open_mode_creates_once_and_restricting_again_keeps_signups_out(
    desk,
) -> None:
    client, users = desk("open")
    first = session_user(client, "user_stranger").json()["user_id"]
    assert session_user(client, "user_stranger").json()["user_id"] == first
    created = users.find(ISSUER, "user_stranger")
    assert created is not None and created.admitted_via == "open"

    client, users = desk("invited")
    response = client.get("/api/accounts", headers=bearer("user_stranger"))
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "awaiting_access"


def test_open_mode_signup_race_reloads_the_existing_user(tmp_path) -> None:
    users = UserStore(Database(f"sqlite:///{tmp_path / 'race.db'}"))
    first = users.admit_open(ISSUER, "user_racer")
    assert users.admit_open(ISSUER, "user_racer").id == first.id


def test_disabled_users_are_refused_and_not_re_enabled_by_invites(desk) -> None:
    client, users = desk("invited")
    friend = users.invite(ISSUER, "user_friend")
    users.set_enabled(friend.id, False)
    users.invite(ISSUER, "user_friend")

    response = client.get("/api/accounts", headers=bearer("user_friend"))
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "account_disabled"


def test_unknown_admission_mode_closes_sign_in(desk) -> None:
    client, users = desk("everyone")
    users.bind_owner(ISSUER, OWNER)
    response = client.get("/api/accounts", headers=bearer(OWNER))
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "admission_not_configured"


def test_unknown_admission_mode_closes_local_access(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("PORTFOLIO_ADMISSION_MODE", "everyone")
    url = f"sqlite:///{tmp_path / 'portfolio.db'}"
    UserStore(Database(url)).bind_owner(ISSUER, OWNER)
    client = TestClient(create_app(FixturePortfolioProvider(), database_url=url))
    response = client.get("/api/accounts")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "admission_not_configured"


def test_a_stale_owner_binding_is_refused_after_the_owner_changes(desk) -> None:
    client, users = desk("owner_only")
    users.bind_owner(ISSUER, "user_former_owner")
    response = client.get("/api/accounts", headers=bearer("user_former_owner"))
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "not_invited"


def test_bots_stop_when_their_owner_is_disabled(desk) -> None:
    client, users = desk("owner_only")
    owner = users.bind_owner(ISSUER, OWNER)
    created = client.post(
        "/api/bot-tokens",
        json={"name": "macro-bot", "role": "macro"},
        headers=bearer(OWNER),
    )
    token = created.json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/overview", headers=headers).status_code == 200

    users.set_enabled(owner.id, False)
    response = client.get("/api/overview", headers=headers)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "account_disabled"


def test_policy_is_injectable() -> None:
    assert AdmissionPolicy("invited").configured
