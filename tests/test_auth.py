import json
import time
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Depends
from fastapi.testclient import TestClient
from jwt.algorithms import RSAAlgorithm
from sqlalchemy import update

from portfolio_mcp.api import create_app
from portfolio_mcp.auth import (
    JWKS_CACHE_SECONDS,
    JWKS_REFRESH_SECONDS,
    AuthConfigurationError,
    ClerkSessionError,
    ClerkSettings,
    ClerkUnavailableError,
    ClerkVerifier,
    Principal,
    require_browser,
    require_user,
)
from portfolio_mcp.bot_tokens import BotTokenStore
from portfolio_mcp.database import Database
from portfolio_mcp.fixtures import FixturePortfolioProvider
from portfolio_mcp.schema import BotTokenCallRecord, UserRecord
from portfolio_mcp.users import (
    FIXTURE_ISSUER,
    OwnerBindingError,
    UserStore,
)

ISSUER = "https://clerk.example.test"
DASHBOARD = "https://desk.example.test"
OWNER_SUBJECT = "user_owner"
SETTINGS = ClerkSettings(ISSUER, frozenset({DASHBOARD}), OWNER_SUBJECT)


def _key(kid: str):
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = json.loads(RSAAlgorithm.to_jwk(private.public_key()))
    return private, {**public, "kid": kid, "alg": "RS256", "use": "sig"}


PRIVATE, PUBLIC = _key("k1")
OTHER_PRIVATE, OTHER_PUBLIC = _key("k2")


class Jwks:
    def __init__(self, *keys: dict) -> None:
        self.keys = list(keys)
        self.calls = 0
        self.fail = False

    def __call__(self, url: str) -> dict:
        assert url == f"{ISSUER}/.well-known/jwks.json"
        self.calls += 1
        if self.fail:
            raise OSError("down")
        return {"keys": self.keys}


class Monotonic:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def token(private: Any = PRIVATE, kid="k1", algorithm="RS256", **claims) -> str:
    now = int(time.time())
    payload = {
        "iss": ISSUER,
        "sub": OWNER_SUBJECT,
        "sid": "sess_1",
        "azp": DASHBOARD,
        "iat": now,
        "nbf": now,
        "exp": now + 60,
        **claims,
    }
    payload = {key: value for key, value in payload.items() if value is not None}
    return jwt.encode(payload, private, algorithm=algorithm, headers={"kid": kid})


def verifier(jwks: Jwks | None = None, clock: Monotonic | None = None):
    return ClerkVerifier(SETTINGS, jwks or Jwks(PUBLIC), clock or Monotonic())


def test_settings_are_optional_locally_and_required_when_hosted() -> None:
    assert ClerkSettings.from_environment({}) is None
    assert ClerkSettings.from_environment({"PORTFOLIO_AUTH_MODE": "legacy"}) is None
    for closed in (
        {"VERCEL": "1"},
        {"PORTFOLIO_OWNER_PASSWORD": "correct horse battery"},
        {"PORTFOLIO_SESSION_SECRET": "s" * 32},
        {"PORTFOLIO_OWNER_TOKEN": "owner-test-token"},
    ):
        with pytest.raises(AuthConfigurationError):
            ClerkSettings.from_environment(closed)
    environment = {
        "CLERK_ISSUER": f"{ISSUER}/",
        "CLERK_AUTHORIZED_PARTIES": f"{DASHBOARD}, http://localhost:5173",
        "PORTFOLIO_OWNER_CLERK_SUBJECT": OWNER_SUBJECT,
    }
    settings = ClerkSettings.from_environment(environment)
    assert settings is not None
    assert settings.issuer == ISSUER
    assert settings.authorized_parties == {DASHBOARD, "http://localhost:5173"}
    for change in (
        {"CLERK_ISSUER": "http://clerk.example.test"},
        {"CLERK_ISSUER": "https://[clerk.example.test"},
        {"CLERK_ISSUER": f"{ISSUER}/tenant"},
        {"CLERK_ISSUER": f"{ISSUER}?tenant=1"},
        {"CLERK_ISSUER": f"{ISSUER}#tenant"},
        {"CLERK_ISSUER": "https://user@clerk.example.test"},
        {"CLERK_ISSUER": "https://Clerk.Example.test"},
        {"CLERK_ISSUER": "HTTPS://clerk.example.test"},
        {"CLERK_AUTHORIZED_PARTIES": "https://[desk.example.test"},
        {"CLERK_AUTHORIZED_PARTIES": "https://desk.example.test:99999"},
        {"CLERK_AUTHORIZED_PARTIES": ""},
        {"CLERK_AUTHORIZED_PARTIES": f"{DASHBOARD}/app"},
        {"PORTFOLIO_OWNER_CLERK_SUBJECT": ""},
    ):
        with pytest.raises(AuthConfigurationError):
            ClerkSettings.from_environment({**environment, **change})


def test_verifier_accepts_a_valid_session() -> None:
    claims = verifier().verify(token())
    assert (claims.issuer, claims.subject, claims.session_id) == (
        ISSUER,
        OWNER_SUBJECT,
        "sess_1",
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"iss": "https://other.example.test"},
        {"azp": "https://evil.example.test"},
        {"azp": None},
        {"sid": None},
        {"sub": ""},
        {"exp": -120},
        {"nbf": 120},
        {"iat": 120},
        {"sts": "pending"},
        {"act": {"sub": "user_admin"}},
    ],
)
def test_verifier_rejects_bad_claims(changes) -> None:
    # Time claims are offsets from when the test runs, not when it was collected.
    now = int(time.time())
    claims = {
        key: now + value if key in ("exp", "nbf", "iat") else value
        for key, value in changes.items()
    }
    with pytest.raises(ClerkSessionError):
        verifier().verify(token(**claims))


def test_verifier_rejects_wrong_keys_and_algorithms() -> None:
    check = verifier()
    with pytest.raises(ClerkSessionError):
        check.verify(token(private=OTHER_PRIVATE))
    with pytest.raises(ClerkSessionError):
        check.verify(token(private=OTHER_PRIVATE, kid="k2"))
    with pytest.raises(ClerkSessionError):
        check.verify(token(private="h" * 32, algorithm="HS256"))
    with pytest.raises(ClerkSessionError):
        check.verify("not-a-jwt")


def test_verifier_enforces_a_configured_audience() -> None:
    settings = ClerkSettings(ISSUER, frozenset({DASHBOARD}), OWNER_SUBJECT, "desk")
    check = ClerkVerifier(settings, Jwks(PUBLIC), Monotonic())
    assert check.verify(token(aud="desk")).subject == OWNER_SUBJECT
    with pytest.raises(ClerkSessionError):
        check.verify(token(aud="other"))
    with pytest.raises(ClerkSessionError):
        check.verify(token())


def test_unknown_keys_refresh_at_most_once_per_interval() -> None:
    jwks, clock = Jwks(PUBLIC), Monotonic()
    check = verifier(jwks, clock)
    check.verify(token())
    jwks.keys.append(OTHER_PUBLIC)
    with pytest.raises(ClerkSessionError):
        check.verify(token(private=OTHER_PRIVATE, kid="k2"))
    assert jwks.calls == 1
    clock.now += JWKS_REFRESH_SECONDS
    assert check.verify(token(private=OTHER_PRIVATE, kid="k2")).subject
    assert jwks.calls == 2
    with pytest.raises(ClerkSessionError):
        check.verify(token(private=OTHER_PRIVATE, kid="missing"))
    assert jwks.calls == 2


def test_unreachable_keys_fail_closed_as_unavailable() -> None:
    jwks, clock = Jwks(PUBLIC), Monotonic()
    jwks.fail = True
    with pytest.raises(ClerkUnavailableError):
        verifier(jwks, clock).verify(token())
    jwks.fail = False
    check = verifier(jwks, clock)
    check.verify(token())
    clock.now += JWKS_CACHE_SECONDS
    jwks.fail = True
    with pytest.raises(ClerkUnavailableError):
        check.verify(token())


def make_app(tmp_path, **options):
    return create_app(
        FixturePortfolioProvider(),
        database_url=f"sqlite:///{tmp_path / 'portfolio.db'}",
        **options,
    )


def users(tmp_path) -> UserStore:
    return UserStore(Database(f"sqlite:///{tmp_path / 'portfolio.db'}"))


def clerk_client(tmp_path) -> TestClient:
    app = make_app(tmp_path, clerk=verifier())
    return TestClient(app, base_url="https://testserver")


def recorded_calls(tmp_path) -> int:
    database = Database(f"sqlite:///{tmp_path / 'portfolio.db'}")
    with database.unscoped_sessions() as session:
        return session.query(BotTokenCallRecord).count()


def bearer(value: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {value}"}


def test_owner_binding_is_explicit_and_unique(tmp_path) -> None:
    store = users(tmp_path)
    assert store.legacy_owner() is None
    owner = store.bind_owner(ISSUER, OWNER_SUBJECT)
    assert owner.is_legacy_owner and owner.verified_at is None
    assert store.bind_owner(ISSUER, OWNER_SUBJECT).id == owner.id
    with pytest.raises(OwnerBindingError):
        store.bind_owner(ISSUER, "user_someone_else")
    store.mark_verified(owner.id)
    verified = store.get(owner.id)
    assert verified is not None and verified.verified_at is not None


def test_clerk_session_requires_the_bound_owner(tmp_path) -> None:
    client = clerk_client(tmp_path)
    unbound = client.get("/api/overview", headers=bearer(token()))
    assert unbound.status_code == 503
    assert unbound.json()["error"]["code"] == "owner_binding_missing"

    owner = users(tmp_path).bind_owner(ISSUER, OWNER_SUBJECT)
    assert client.get("/api/overview", headers=bearer(token())).status_code == 200
    session = client.get("/api/auth/session", headers=bearer(token())).json()
    assert session["mode"] == "clerk" and session["user_id"] == owner.id
    bound = users(tmp_path).get(owner.id)
    assert bound is not None and bound.verified_at is not None

    stranger = client.get("/api/overview", headers=bearer(token(sub="user_x")))
    assert stranger.status_code == 403
    assert stranger.json()["error"]["code"] == "not_invited"
    assert stranger.headers["cache-control"] == "private, no-store"


def test_clerk_mode_closes_unauthenticated_local_requests(tmp_path) -> None:
    client = clerk_client(tmp_path)
    response = client.get("/api/overview")
    assert response.status_code == 401
    session = client.get("/api/auth/session").json()
    assert session == {
        "login_required": True,
        "authenticated": False,
        "clerk": True,
    }
    expired = client.get(
        "/api/overview", headers=bearer(token(exp=int(time.time()) - 120))
    )
    assert expired.status_code == 401
    assert expired.json()["error"]["code"] == "invalid_session"


def test_clerk_unavailable_keys_return_503(tmp_path) -> None:
    jwks = Jwks(PUBLIC)
    jwks.fail = True
    app = make_app(tmp_path, clerk=ClerkVerifier(SETTINGS, jwks, Monotonic()))
    response = TestClient(app).get("/api/overview", headers=bearer(token()))
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "auth_unavailable"


def test_retired_owner_credentials_open_nothing(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("PORTFOLIO_OWNER_PASSWORD", "correct horse battery")
    monkeypatch.setenv("PORTFOLIO_OWNER_TOKEN", "owner-test-token")
    client = clerk_client(tmp_path)
    users(tmp_path).bind_owner(ISSUER, OWNER_SUBJECT)

    login = client.post("/api/auth/login", json={"password": "correct horse battery"})
    assert login.status_code == 401
    assert "set-cookie" not in login.headers
    assert (
        client.get("/api/overview", headers=bearer("owner-test-token")).status_code
        == 401
    )
    client.cookies.set("portfolio_owner_session", "9999999999.forged")
    assert client.get("/api/overview").status_code == 401
    session = client.get("/api/auth/session")
    assert session.json()["authenticated"] is False
    assert 'portfolio_owner_session=""' in session.headers["set-cookie"]


def test_local_runs_keep_no_password_routes(tmp_path) -> None:
    client = TestClient(make_app(tmp_path, fixture_identity=True))
    assert client.post("/api/auth/login", json={"password": "x"}).status_code in {
        404,
        405,
    }
    assert client.post("/api/auth/logout").status_code in {404, 405}


def test_signed_in_cross_site_writes_are_refused(tmp_path) -> None:
    client = clerk_client(tmp_path)
    users(tmp_path).bind_owner(ISSUER, OWNER_SUBJECT)
    owner = bearer(token())
    cross = {**owner, "Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"}
    assert client.post("/api/refresh", headers=cross).status_code == 403
    assert client.post("/api/refresh", headers=owner).status_code == 200


def test_unknown_bearer_tokens_are_not_stored_when_sign_in_is_required(
    tmp_path,
) -> None:
    client = clerk_client(tmp_path)
    assert client.get("/api/overview", headers=bearer("guess")).status_code == 401
    assert recorded_calls(tmp_path) == 0


def test_bots_keep_working_beside_clerk(tmp_path) -> None:
    client = clerk_client(tmp_path)
    owner = users(tmp_path).bind_owner(ISSUER, OWNER_SUBJECT)

    database = Database(f"sqlite:///{tmp_path / 'portfolio.db'}")
    _, secret = BotTokenStore(database.for_user(owner.id)).create("scout", "research")
    assert client.get("/api/overview", headers=bearer(secret)).status_code == 200
    assert client.get("/api/overview", headers=bearer(token())).status_code == 200


def test_unknown_jwts_are_not_audited_as_bot_tokens(tmp_path) -> None:
    client = TestClient(make_app(tmp_path))
    response = client.get("/api/overview", headers=bearer(token()))
    assert response.status_code == 401
    assert recorded_calls(tmp_path) == 0


def test_fixture_identity_provisions_the_local_owner(tmp_path) -> None:
    app = make_app(tmp_path, fixture_identity=True)
    make_app(tmp_path, fixture_identity=True)
    owner = users(tmp_path).legacy_owner()
    assert owner is not None and owner.issuer == FIXTURE_ISSUER
    session = TestClient(app).get("/api/auth/session").json()
    assert session["mode"] == "local" and session["user_id"] == owner.id


def test_fixture_identity_is_refused_when_hosted(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("VERCEL", "1")
    with pytest.raises(AuthConfigurationError):
        make_app(tmp_path, fixture_identity=True)


def test_require_user_dependencies(tmp_path) -> None:
    app = make_app(tmp_path)

    @app.get("/api/test/me")
    async def me(user_id: str = Depends(require_user)) -> dict[str, str]:
        return {"user_id": user_id}

    @app.get("/api/test/browser")
    async def browser(principal: Principal = Depends(require_browser)) -> dict:
        return {"kind": principal.kind}

    client = TestClient(app)
    assert client.get("/api/test/me").status_code == 503
    assert client.get("/api/test/browser").json() == {"kind": "local"}
    owner = users(tmp_path).bind_owner(ISSUER, OWNER_SUBJECT)
    assert client.get("/api/test/me").json() == {"user_id": owner.id}
    app.dependency_overrides[require_user] = lambda: "user-b"
    assert client.get("/api/test/me").json() == {"user_id": "user-b"}


def test_bind_owner_command_matches_trimmed_settings(tmp_path, monkeypatch) -> None:
    from portfolio_mcp import users as users_module

    monkeypatch.setenv(
        "PORTFOLIO_DATABASE_URL", f"sqlite:///{tmp_path / 'portfolio.db'}"
    )
    args = ["bind-owner", "--issuer", f" {ISSUER}/ ", "--subject", f"{OWNER_SUBJECT} "]
    assert users_module.main(args) == 0
    owner = users(tmp_path).legacy_owner()
    assert owner is not None
    assert (owner.issuer, owner.subject) == (ISSUER, OWNER_SUBJECT)


def set_enabled(tmp_path, user_id: str, enabled: bool) -> None:
    database = Database(f"sqlite:///{tmp_path / 'portfolio.db'}")
    with database.sessions.begin() as session:
        session.execute(
            update(UserRecord).where(UserRecord.id == user_id).values(enabled=enabled)
        )


def test_a_disabled_owner_is_refused_on_the_next_request(tmp_path) -> None:
    client = clerk_client(tmp_path)
    owner = users(tmp_path).bind_owner(ISSUER, OWNER_SUBJECT)
    assert client.get("/api/overview", headers=bearer(token())).status_code == 200
    set_enabled(tmp_path, owner.id, False)
    refused = client.get("/api/overview", headers=bearer(token()))
    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == "account_disabled"


def test_same_email_under_another_subject_is_not_the_owner(tmp_path) -> None:
    client = clerk_client(tmp_path)
    users(tmp_path).bind_owner(ISSUER, OWNER_SUBJECT)
    email = "owner@example.test"
    owner = client.get("/api/overview", headers=bearer(token(email=email)))
    assert owner.status_code == 200
    alternate = client.get(
        "/api/overview", headers=bearer(token(sub="user_alt", email=email))
    )
    assert alternate.status_code == 403
    assert alternate.json()["error"]["code"] == "not_invited"


def test_repeat_sign_in_keeps_the_first_verification(tmp_path) -> None:
    client = clerk_client(tmp_path)
    owner = users(tmp_path).bind_owner(ISSUER, OWNER_SUBJECT)
    first = client.get("/api/auth/session", headers=bearer(token(sid="sess_1")))
    assert first.json()["user_id"] == owner.id
    verified = users(tmp_path).get(owner.id)
    assert verified is not None and verified.verified_at is not None
    second = client.get("/api/auth/session", headers=bearer(token(sid="sess_2")))
    assert second.json()["user_id"] == owner.id
    again = users(tmp_path).get(owner.id)
    assert again is not None and again.verified_at == verified.verified_at


def test_malformed_or_ambiguous_bearer_is_refused(tmp_path) -> None:
    client = clerk_client(tmp_path)
    users(tmp_path).bind_owner(ISSUER, OWNER_SUBJECT)
    session = client.get("/api/auth/session", headers=bearer(token()))
    assert session.json()["mode"] == "clerk"
    expired = token(exp=int(time.time()) - 120)
    failed = client.get("/api/overview", headers=bearer(expired))
    assert failed.status_code == 401
    assert failed.json()["error"]["code"] == "invalid_session"
    for headers in (
        {"Authorization": "Basic b3duZXI6cGFzcw=="},
        {"Authorization": "Bearer"},
        {"Authorization": f"Bearer {token()} extra"},
        {"Authorization": f"Bearer  {token()}"},
        [("Authorization", f"Bearer {token()}"), ("Authorization", "Bearer x")],
    ):
        refused = client.get("/api/overview", headers=headers)
        assert refused.status_code == 401
        assert refused.json()["error"]["code"] == "invalid_token"


def test_scheduler_browser_and_bot_principals_stay_separate(tmp_path) -> None:
    cron = "c" * 40
    app = make_app(tmp_path, clerk=verifier(), cron_secret=cron)

    @app.get("/api/test/me")
    async def me(user_id: str = Depends(require_user)) -> dict[str, str]:
        return {"user_id": user_id}

    @app.get("/api/test/browser")
    async def browser(principal: Principal = Depends(require_browser)) -> dict:
        return {"kind": principal.kind}

    client = TestClient(app, base_url="https://testserver")
    owner = users(tmp_path).bind_owner(ISSUER, OWNER_SUBJECT)
    database = Database(f"sqlite:///{tmp_path / 'portfolio.db'}").for_user(owner.id)
    _, bot = BotTokenStore(database).create("scout", "research")

    assert client.get("/api/jobs/tick", headers=bearer(cron)).status_code != 401
    for method, path in (("GET", "/api/overview"), ("POST", "/api/jobs/tick")):
        refused = client.request(method, path, headers=bearer(cron))
        assert refused.status_code == 401

    assert client.get("/api/test/browser", headers=bearer(token())).json() == {
        "kind": "clerk"
    }
    assert client.get("/api/test/me", headers=bearer(token())).json() == {
        "user_id": owner.id
    }
    for path in ("/api/test/browser", "/api/auth/session"):
        assert client.get(path, headers=bearer(bot)).status_code == 403
