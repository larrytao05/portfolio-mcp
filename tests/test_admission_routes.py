import pytest
from fastapi.testclient import TestClient

from portfolio_mcp.admission import AdmissionPolicy
from portfolio_mcp.api import create_app
from portfolio_mcp.database import Database
from portfolio_mcp.fixtures import FixturePortfolioProvider
from portfolio_mcp.users import UserStore
from tests.signed_in import ISSUER, FakeGoogle, cookie, open_session, sign_in

OWNER = "user_owner"


@pytest.fixture
def desk(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'portfolio.db'}"

    def build(mode: str) -> tuple[TestClient, UserStore]:
        monkeypatch.setenv("PORTFOLIO_ADMISSION_MODE", mode)
        app = create_app(
            FixturePortfolioProvider(), database_url=url, google=FakeGoogle(OWNER)
        )
        client = TestClient(app, base_url="https://testserver")
        client.database_url = url  # type: ignore[attr-defined]
        return client, UserStore(Database(url))

    return build


def refused(client: TestClient, subject: str) -> str | None:
    signed_in, outcome = sign_in(client.app, subject)  # type: ignore[arg-type]
    if outcome is not None:
        assert signed_in.get("/api/accounts").status_code == 401
    return outcome


def session_user(client: TestClient, subject: str) -> str:
    signed_in, outcome = sign_in(client.app, subject)  # type: ignore[arg-type]
    assert outcome is None
    return signed_in.get("/api/auth/session").json()["user_id"]


def session(client: TestClient, subject: str) -> dict[str, str]:
    return open_session(client.database_url, subject)  # type: ignore[attr-defined]


def test_owner_only_admits_only_the_bound_owner(desk) -> None:
    client, users = desk("owner_only")
    assert refused(client, OWNER) == "owner_binding_missing"
    owner = users.bind_owner(ISSUER, OWNER)
    assert owner.verified_at is None
    users.invite(ISSUER, "user_friend")

    assert session_user(client, OWNER) == owner.id
    verified = users.get(owner.id)
    assert verified is not None and verified.verified_at is not None
    assert refused(client, "user_friend") == "awaiting_access"
    response = client.get("/api/accounts", headers=session(client, "user_friend"))
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "awaiting_access"
    assert refused(client, "user_stranger") == "not_invited"
    assert users.find(ISSUER, "user_stranger") is None


def test_invited_mode_waits_for_explicit_provisioning(desk) -> None:
    client, users = desk("invited")
    users.bind_owner(ISSUER, OWNER)

    assert refused(client, "user_friend") == "awaiting_access"
    assert users.find(ISSUER, "user_friend") is None

    invited = users.invite(ISSUER, "user_friend")
    assert session_user(client, "user_friend") == invited.id


def test_open_mode_creates_once_and_restricting_again_keeps_signups_out(
    desk,
) -> None:
    client, users = desk("open")
    first = session_user(client, "user_stranger")
    assert session_user(client, "user_stranger") == first
    created = users.find(ISSUER, "user_stranger")
    assert created is not None and created.admitted_via == "open"
    headers = session(client, "user_stranger")
    assert client.get("/api/accounts", headers=headers).status_code == 200

    client, users = desk("invited")
    assert refused(client, "user_stranger") == "awaiting_access"
    response = client.get("/api/accounts", headers=headers)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "awaiting_access"


def test_open_mode_never_creates_the_owner(desk) -> None:
    client, users = desk("open")
    assert refused(client, OWNER) == "owner_binding_missing"
    assert users.find(ISSUER, OWNER) is None


def test_open_mode_signup_race_reloads_the_existing_user(tmp_path) -> None:
    users = UserStore(Database(f"sqlite:///{tmp_path / 'race.db'}"))
    first = users.admit_open(ISSUER, "user_racer")
    assert users.admit_open(ISSUER, "user_racer").id == first.id


def test_disabled_users_are_refused_and_not_re_enabled_by_invites(desk) -> None:
    client, users = desk("invited")
    friend = users.invite(ISSUER, "user_friend")
    headers = session(client, "user_friend")
    assert client.get("/api/accounts", headers=headers).status_code == 200
    users.set_enabled(friend.id, False)
    users.invite(ISSUER, "user_friend")

    response = client.get("/api/accounts", headers=headers)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "account_disabled"
    assert refused(client, "user_friend") == "account_disabled"


def test_unknown_admission_mode_closes_sign_in(desk) -> None:
    client, users = desk("everyone")
    users.bind_owner(ISSUER, OWNER)
    assert refused(client, OWNER) == "admission_not_configured"
    response = client.get("/api/accounts", headers=session(client, OWNER))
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
    assert refused(client, "user_former_owner") == "not_invited"
    response = client.get("/api/accounts", headers=session(client, "user_former_owner"))
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "not_invited"


def test_an_owner_bound_to_another_provider_cannot_hold_a_session(desk) -> None:
    client, users = desk("owner_only")
    users.bind_owner("https://clerk.example.test", OWNER)
    assert refused(client, OWNER) == "owner_binding_missing"


def test_bots_stop_when_their_owner_is_disabled(desk) -> None:
    client, users = desk("owner_only")
    owner = users.bind_owner(ISSUER, OWNER)
    created = client.post(
        "/api/bot-tokens",
        json={"name": "macro-bot", "role": "macro"},
        headers=session(client, OWNER),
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
    assert cookie(OWNER)
