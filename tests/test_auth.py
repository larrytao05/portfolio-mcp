import json
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Depends
from fastapi.testclient import TestClient
from jwt.algorithms import RSAAlgorithm
from sqlalchemy import update

from portfolio_mcp.api import create_app
from portfolio_mcp.auth import (
    AuthConfigurationError,
    Principal,
    create_owner_verification_app,
    require_browser,
    require_user,
)
from portfolio_mcp.bot_tokens import BotTokenStore
from portfolio_mcp.browser_sessions import SESSION_LIFETIME, BrowserSessionStore
from portfolio_mcp.database import Database, at_revision, upgrade_database
from portfolio_mcp.fixtures import FixturePortfolioProvider
from portfolio_mcp.google_sign_in import (
    JWKS_CACHE_SECONDS,
    JWKS_REFRESH_SECONDS,
    GoogleSettings,
    GoogleSignIn,
    GoogleSignInError,
    GoogleUnavailableError,
    SignInAttempt,
)
from portfolio_mcp.schema import BotTokenCallRecord, BrowserSessionRecord, UserRecord
from portfolio_mcp.users import (
    FIXTURE_ISSUER,
    USERS_REVISION,
    OwnerBindingError,
    UserStore,
)
from tests.signed_in import CLIENT_ID, DASHBOARD, ISSUER, OWNER_SUBJECT, SESSION_COOKIE
from tests.signed_in import settings as google_settings

SETTINGS = google_settings()
ATTEMPT = SignInAttempt("state-1", "nonce-1", "verifier-1")
ATTEMPT_COOKIE = "__Host-portfolio_sign_in"
NOW = datetime(2026, 12, 20, 15, 0, tzinfo=UTC)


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
        assert url == SETTINGS.jwks_url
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
        "aud": CLIENT_ID,
        "azp": CLIENT_ID,
        "nonce": ATTEMPT.nonce,
        "iat": now,
        "exp": now + 60,
        **claims,
    }
    payload = {key: value for key, value in payload.items() if value is not None}
    return jwt.encode(payload, private, algorithm=algorithm, headers={"kid": kid})


class TokenEndpoint:
    """Google's token endpoint: trades the code for whatever ID token is queued."""

    def __init__(self) -> None:
        self.id_token: str | None = None
        self.claims: dict[str, Any] = {}
        self.forms: list[dict[str, str]] = []
        self.error: Exception | None = None

    def __call__(self, url: str, form) -> dict:
        assert url == SETTINGS.token_endpoint
        self.forms.append(dict(form))
        if self.error is not None:
            raise self.error
        return {"id_token": self.id_token or token(**self.claims)}


def verifier(jwks: Jwks | None = None, clock: Monotonic | None = None, exchange=None):
    return GoogleSignIn(
        SETTINGS,
        jwks or Jwks(PUBLIC),
        exchange or TokenEndpoint(),
        clock or Monotonic(),
    )


ENVIRONMENT = {
    "GOOGLE_CLIENT_ID": CLIENT_ID,
    "GOOGLE_CLIENT_SECRET": "client-secret",
    "PORTFOLIO_PUBLIC_ORIGIN": f"{DASHBOARD}/",
    "PORTFOLIO_OWNER_GOOGLE_SUBJECT": f" {OWNER_SUBJECT} ",
}


def test_settings_are_optional_locally_and_required_when_hosted() -> None:
    assert GoogleSettings.from_environment({}) is None
    assert GoogleSettings.from_environment({"PORTFOLIO_AUTH_MODE": "legacy"}) is None
    for closed in (
        {"VERCEL": "1"},
        {"PORTFOLIO_OWNER_PASSWORD": "correct horse battery"},
        {"PORTFOLIO_SESSION_SECRET": "s" * 32},
        {"PORTFOLIO_OWNER_TOKEN": "owner-test-token"},
        {"CLERK_ISSUER": "https://clerk.example.test", "VERCEL": "1"},
        {"CLERK_ISSUER": "https://clerk.example.test"},
        {"PORTFOLIO_OWNER_CLERK_SUBJECT": "user_owner"},
    ):
        with pytest.raises(AuthConfigurationError):
            GoogleSettings.from_environment(closed)
    settings = GoogleSettings.from_environment({**ENVIRONMENT, "VERCEL": "1"})
    assert settings == SETTINGS
    assert settings is not None and settings.secure
    assert settings.redirect_uri == f"{DASHBOARD}/api/auth/google/callback"
    assert settings.issuer == "https://accounts.google.com"
    for change in (
        {"GOOGLE_CLIENT_ID": ""},
        {"GOOGLE_CLIENT_SECRET": " "},
        {"PORTFOLIO_PUBLIC_ORIGIN": ""},
        {"PORTFOLIO_PUBLIC_ORIGIN": "http://desk.example.test"},
        {"PORTFOLIO_PUBLIC_ORIGIN": "https://[desk.example.test"},
        {"PORTFOLIO_PUBLIC_ORIGIN": "https://desk.example.test:99999"},
        {"PORTFOLIO_PUBLIC_ORIGIN": f"{DASHBOARD}/app"},
        {"PORTFOLIO_PUBLIC_ORIGIN": "https://user@desk.example.test"},
        {"PORTFOLIO_PUBLIC_ORIGIN": "https://Desk.Example.test"},
        {"PORTFOLIO_OWNER_GOOGLE_SUBJECT": ""},
        {"PORTFOLIO_OWNER_GOOGLE_SUBJECT": "larry@example.com"},
    ):
        with pytest.raises(AuthConfigurationError):
            GoogleSettings.from_environment({**ENVIRONMENT, "VERCEL": "1", **change})


def test_plain_http_and_the_stand_in_provider_are_loopback_only() -> None:
    local = {**ENVIRONMENT, "PORTFOLIO_PUBLIC_ORIGIN": "http://localhost:5173"}
    settings = GoogleSettings.from_environment(local)
    assert settings is not None and not settings.secure
    with pytest.raises(AuthConfigurationError):
        GoogleSettings.from_environment({**local, "VERCEL": "1"})

    stub = {**local, "PORTFOLIO_GOOGLE_OIDC_STUB": "http://127.0.0.1:8099"}
    stand_in = GoogleSettings.from_environment(stub)
    assert stand_in is not None
    assert stand_in.token_endpoint == "http://127.0.0.1:8099/token"
    assert stand_in.accepted_issuers == ("http://127.0.0.1:8099",)
    for refused in (
        {**stub, "VERCEL": "1", "PORTFOLIO_PUBLIC_ORIGIN": DASHBOARD},
        {**stub, "PORTFOLIO_GOOGLE_OIDC_STUB": "https://evil.example.test"},
        {**stub, "PORTFOLIO_GOOGLE_OIDC_STUB": "http://127.0.0.1:8099/x"},
    ):
        with pytest.raises(AuthConfigurationError):
            GoogleSettings.from_environment(refused)


def test_authorization_request_carries_state_nonce_and_pkce() -> None:
    url = urlsplit(verifier().authorization_url(ATTEMPT))
    query = {key: values[0] for key, values in parse_qs(url.query).items()}
    assert f"{url.scheme}://{url.netloc}{url.path}" == SETTINGS.authorization_endpoint
    assert query["client_id"] == CLIENT_ID
    assert query["redirect_uri"] == SETTINGS.redirect_uri
    assert (query["response_type"], query["scope"]) == ("code", "openid")
    assert (query["state"], query["nonce"]) == (ATTEMPT.state, ATTEMPT.nonce)
    assert query["code_challenge_method"] == "S256"
    assert ATTEMPT.code_verifier not in url.query
    assert "client-secret" not in url.query


def test_code_exchange_returns_the_verified_account_id() -> None:
    exchange = TokenEndpoint()
    assert verifier(exchange=exchange).subject("code-1", ATTEMPT) == OWNER_SUBJECT
    assert exchange.forms == [
        {
            "grant_type": "authorization_code",
            "code": "code-1",
            "client_id": CLIENT_ID,
            "client_secret": "client-secret",
            "redirect_uri": SETTINGS.redirect_uri,
            "code_verifier": ATTEMPT.code_verifier,
        }
    ]
    legacy_issuer = token(iss="accounts.google.com")
    assert verifier().verify(legacy_issuer, ATTEMPT.nonce) == OWNER_SUBJECT


def test_code_exchange_failures_are_refused_or_unavailable() -> None:
    exchange = TokenEndpoint()
    exchange.error = GoogleSignInError("refused")
    with pytest.raises(GoogleSignInError):
        verifier(exchange=exchange).subject("code-1", ATTEMPT)
    exchange.error = OSError("down")
    with pytest.raises(GoogleUnavailableError):
        verifier(exchange=exchange).subject("code-1", ATTEMPT)
    with pytest.raises(GoogleSignInError):
        verifier(exchange=lambda url, form: {}).subject("code-1", ATTEMPT)


@pytest.mark.parametrize(
    "changes",
    [
        {"iss": "https://other.example.test"},
        {"aud": "other.apps.googleusercontent.com"},
        {"aud": [CLIENT_ID, "other.apps.googleusercontent.com"]},
        {"aud": None},
        {"azp": "other.apps.googleusercontent.com"},
        {"nonce": "someone-elses-attempt"},
        {"nonce": None},
        {"sub": ""},
        {"sub": None},
        {"exp": -120},
        {"iat": 120},
    ],
)
def test_verifier_rejects_bad_claims(changes) -> None:
    # Time claims are offsets from when the test runs, not when it was collected.
    now = int(time.time())
    claims = {
        key: now + value if key in ("exp", "iat") else value
        for key, value in changes.items()
    }
    with pytest.raises(GoogleSignInError):
        verifier().verify(token(**claims), ATTEMPT.nonce)


def test_verifier_rejects_wrong_keys_and_algorithms() -> None:
    check = verifier()
    with pytest.raises(GoogleSignInError):
        check.verify(token(private=OTHER_PRIVATE), ATTEMPT.nonce)
    with pytest.raises(GoogleSignInError):
        check.verify(token(private=OTHER_PRIVATE, kid="k2"), ATTEMPT.nonce)
    with pytest.raises(GoogleSignInError):
        check.verify(token(private="h" * 32, algorithm="HS256"), ATTEMPT.nonce)
    with pytest.raises(GoogleSignInError):
        check.verify("not-a-jwt", ATTEMPT.nonce)


def test_unknown_keys_refresh_at_most_once_per_interval() -> None:
    jwks, clock = Jwks(PUBLIC), Monotonic()
    check = verifier(jwks, clock)
    check.verify(token(), ATTEMPT.nonce)
    jwks.keys.append(OTHER_PUBLIC)
    with pytest.raises(GoogleSignInError):
        check.verify(token(private=OTHER_PRIVATE, kid="k2"), ATTEMPT.nonce)
    assert jwks.calls == 1
    clock.now += JWKS_REFRESH_SECONDS
    assert check.verify(token(private=OTHER_PRIVATE, kid="k2"), ATTEMPT.nonce)
    assert jwks.calls == 2
    with pytest.raises(GoogleSignInError):
        check.verify(token(private=OTHER_PRIVATE, kid="missing"), ATTEMPT.nonce)
    assert jwks.calls == 2


def test_unreachable_keys_fail_closed_as_unavailable() -> None:
    jwks, clock = Jwks(PUBLIC), Monotonic()
    jwks.fail = True
    with pytest.raises(GoogleUnavailableError):
        verifier(jwks, clock).verify(token(), ATTEMPT.nonce)
    jwks.fail = False
    check = verifier(jwks, clock)
    check.verify(token(), ATTEMPT.nonce)
    clock.now += JWKS_CACHE_SECONDS
    jwks.fail = True
    with pytest.raises(GoogleUnavailableError):
        check.verify(token(), ATTEMPT.nonce)


def make_app(tmp_path, **options):
    return create_app(
        FixturePortfolioProvider(),
        database_url=f"sqlite:///{tmp_path / 'portfolio.db'}",
        **options,
    )


def users(tmp_path) -> UserStore:
    return UserStore(Database(f"sqlite:///{tmp_path / 'portfolio.db'}"))


def desk(tmp_path, exchange: TokenEndpoint | None = None, **options):
    """A desk that requires sign-in, with the token endpoint it will ask."""
    exchange = exchange or TokenEndpoint()
    app = make_app(tmp_path, google=verifier(exchange=exchange), **options)
    client = TestClient(app, base_url=DASHBOARD, follow_redirects=False)
    return client, exchange


def start(client: TestClient) -> tuple[str, str]:
    """Begin sign-in; return the state and nonce sent to Google."""
    response = client.get("/api/auth/google/start")
    assert response.status_code == 303
    query = parse_qs(urlsplit(response.headers["location"]).query)
    return query["state"][0], query["nonce"][0]


def sign_in(client: TestClient, exchange: TokenEndpoint, **claims) -> str | None:
    """The whole flow; returns why the desk refused, or None when signed in."""
    state, nonce = start(client)
    exchange.claims = {"nonce": nonce, **claims}
    response = client.get(
        "/api/auth/google/callback", params={"code": "code-1", "state": state}
    )
    assert response.status_code == 303
    assert response.headers["cache-control"] == "private, no-store"
    location = urlsplit(response.headers["location"])
    assert location.path == "/" and not location.netloc
    outcome = parse_qs(location.query).get("sign_in")
    return outcome[0] if outcome else None


def session_rows(tmp_path) -> list[BrowserSessionRecord]:
    database = Database(f"sqlite:///{tmp_path / 'portfolio.db'}")
    with database.unscoped_sessions() as session:
        return list(session.query(BrowserSessionRecord))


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


def test_sign_in_requires_the_bound_owner(tmp_path) -> None:
    client, exchange = desk(tmp_path)
    assert sign_in(client, exchange) == "owner_binding_missing"
    assert client.get("/api/overview").status_code == 401
    assert session_rows(tmp_path) == []

    owner = users(tmp_path).bind_owner(ISSUER, OWNER_SUBJECT)
    assert sign_in(client, exchange) is None
    assert client.get("/api/overview").status_code == 200
    session = client.get("/api/auth/session").json()
    assert session == {
        "login_required": True,
        "authenticated": True,
        "provider": "google",
        "mode": "google",
        "user_id": owner.id,
    }
    bound = users(tmp_path).get(owner.id)
    assert bound is not None and bound.verified_at is not None


def test_any_other_google_account_is_turned_away(tmp_path) -> None:
    client, exchange = desk(tmp_path)
    users(tmp_path).bind_owner(ISSUER, OWNER_SUBJECT)
    email = "owner@example.test"
    stranger = sign_in(
        client, exchange, sub="999999999999999999999", email=email, email_verified=True
    )
    assert stranger == "not_invited"
    assert session_rows(tmp_path) == []
    response = client.get("/api/overview")
    assert response.status_code == 401
    assert response.headers["cache-control"] == "private, no-store"
    assert users(tmp_path).find(ISSUER, "999999999999999999999") is None


def test_session_cookie_is_opaque_and_locked_down(tmp_path) -> None:
    client, exchange = desk(tmp_path)
    owner = users(tmp_path).bind_owner(ISSUER, OWNER_SUBJECT)
    state, nonce = start(client)
    exchange.claims = {"nonce": nonce}
    response = client.get(
        "/api/auth/google/callback", params={"code": "code-1", "state": state}
    )
    cookies = response.headers.get_list("set-cookie")
    issued = next(c for c in cookies if c.startswith(f"{SESSION_COOKIE}="))
    lowered = issued.lower()
    for attribute in ("httponly", "secure", "samesite=strict", "path=/"):
        assert attribute in lowered
    assert "domain=" not in lowered
    assert f"max-age={int(SESSION_LIFETIME.total_seconds())}" in lowered
    cleared = next(c for c in cookies if c.startswith(f"{ATTEMPT_COOKIE}="))
    assert f'{ATTEMPT_COOKIE}=""' in cleared

    value = client.cookies[SESSION_COOKIE]
    (row,) = session_rows(tmp_path)
    assert row.user_id == owner.id
    assert value not in (row.id, row.token_hash) and len(row.token_hash) == 64
    assert owner.id not in value and OWNER_SUBJECT not in value


def test_sign_in_attempt_cookie_survives_the_return_from_google(tmp_path) -> None:
    client, _ = desk(tmp_path)
    response = client.get("/api/auth/google/start")
    (cookie,) = response.headers.get_list("set-cookie")
    lowered = cookie.lower()
    assert cookie.startswith(f"{ATTEMPT_COOKIE}=")
    for attribute in ("httponly", "secure", "samesite=lax", "max-age=600"):
        assert attribute in lowered
    assert response.headers["cache-control"] == "private, no-store"


def test_callback_requires_this_browsers_own_attempt(tmp_path) -> None:
    client, exchange = desk(tmp_path)
    users(tmp_path).bind_owner(ISSUER, OWNER_SUBJECT)

    def callback(http: TestClient, **params) -> str:
        response = http.get("/api/auth/google/callback", params=params)
        assert response.status_code == 303
        return response.headers["location"]

    state, nonce = start(client)
    exchange.claims = {"nonce": nonce}
    other = TestClient(client.app, base_url=DASHBOARD, follow_redirects=False)
    assert callback(other, code="code-1", state=state) == "/?sign_in=failed"
    assert callback(client, code="code-1", state="forged") == "/?sign_in=failed"
    assert exchange.forms == []
    assert callback(client, code="code-1") == "/?sign_in=failed"
    assert callback(client, error="access_denied", state=state) == "/?sign_in=failed"

    # A token minted for another attempt does not fit this one.
    state, _ = start(client)
    exchange.claims = {"nonce": nonce}
    assert callback(client, code="code-1", state=state) == "/?sign_in=failed"
    assert session_rows(tmp_path) == []
    assert client.get("/api/overview").status_code == 401

    # The attempt is single use: its cookie is gone after one callback.
    assert callback(client, code="code-1", state=state) == "/?sign_in=failed"


def test_bad_tokens_and_google_outages_never_open_a_session(tmp_path) -> None:
    client, exchange = desk(tmp_path)
    users(tmp_path).bind_owner(ISSUER, OWNER_SUBJECT)
    assert sign_in(client, exchange, aud="other.apps.googleusercontent.com") == "failed"
    assert sign_in(client, exchange, iss="https://evil.example.test") == "failed"
    assert sign_in(client, exchange, exp=int(time.time()) - 120) == "failed"
    state, nonce = start(client)
    exchange.id_token = token(private=OTHER_PRIVATE, nonce=nonce)
    response = client.get(
        "/api/auth/google/callback", params={"code": "code-1", "state": state}
    )
    assert response.headers["location"] == "/?sign_in=failed"
    exchange.id_token = None
    exchange.error = OSError("down")
    assert sign_in(client, exchange) == "unavailable"
    assert session_rows(tmp_path) == []


def test_sign_in_closes_unauthenticated_requests(tmp_path) -> None:
    client, _ = desk(tmp_path)
    response = client.get("/api/overview")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "sign_in_required"
    session = client.get("/api/auth/session").json()
    assert session == {
        "login_required": True,
        "authenticated": False,
        "provider": "google",
    }
    client.cookies.set(SESSION_COOKIE, "guessed")
    forged = client.get("/api/overview")
    assert forged.status_code == 401
    assert forged.json()["error"]["code"] == "invalid_session"
    assert client.get("/api/auth/session").json()["authenticated"] is False


def test_signing_out_revokes_the_session_server_side(tmp_path) -> None:
    client, exchange = desk(tmp_path)
    users(tmp_path).bind_owner(ISSUER, OWNER_SUBJECT)
    assert sign_in(client, exchange) is None
    stolen = client.cookies[SESSION_COOKIE]

    response = client.post("/api/auth/logout")
    assert response.status_code == 204
    assert f'{SESSION_COOKIE}=""' in response.headers["set-cookie"]
    assert client.get("/api/overview").status_code == 401
    (row,) = session_rows(tmp_path)
    assert row.revoked_at is not None

    replay = TestClient(client.app, base_url=DASHBOARD)
    replay.cookies.set(SESSION_COOKIE, stolen)
    assert replay.get("/api/overview").status_code == 401
    assert replay.post("/api/auth/logout").status_code == 204


def test_signing_in_again_replaces_the_previous_session(tmp_path) -> None:
    client, exchange = desk(tmp_path)
    owner = users(tmp_path).bind_owner(ISSUER, OWNER_SUBJECT)
    assert sign_in(client, exchange) is None
    first = client.cookies[SESSION_COOKIE]
    verified = users(tmp_path).get(owner.id)
    assert verified is not None and verified.verified_at is not None
    assert sign_in(client, exchange) is None
    assert client.cookies[SESSION_COOKIE] != first
    again = users(tmp_path).get(owner.id)
    assert again is not None and again.verified_at == verified.verified_at

    replay = TestClient(client.app, base_url=DASHBOARD)
    replay.cookies.set(SESSION_COOKIE, first)
    assert replay.get("/api/overview").status_code == 401
    assert client.get("/api/overview").status_code == 200


def test_sessions_expire(tmp_path) -> None:
    now = {"at": NOW}
    client, exchange = desk(tmp_path, clock=lambda: now["at"])
    users(tmp_path).bind_owner(ISSUER, OWNER_SUBJECT)
    assert sign_in(client, exchange) is None
    now["at"] = NOW + SESSION_LIFETIME - timedelta(seconds=1)
    assert client.get("/api/auth/session").json()["authenticated"] is True
    now["at"] = NOW + SESSION_LIFETIME
    expired = client.get("/api/overview")
    assert expired.status_code == 401
    assert expired.json()["error"]["code"] == "invalid_session"
    assert client.get("/api/auth/session").json()["authenticated"] is False


def test_session_store_keeps_only_hashes_and_drops_expired_rows(tmp_path) -> None:
    now = {"at": NOW}
    database = Database(
        f"sqlite:///{tmp_path / 'portfolio.db'}", clock=lambda: now["at"]
    )
    owner = UserStore(database).bind_owner(ISSUER, OWNER_SUBJECT)
    store = BrowserSessionStore(database)
    first, second = store.create(owner.id), store.create(owner.id)
    assert first != second
    found = store.find(first)
    assert found is not None and found.user_id == owner.id
    assert store.find("") is None and store.find(first.upper()) is None
    store.revoke_user(owner.id)
    assert store.find(first) is None and store.find(second) is None
    now["at"] = NOW + SESSION_LIFETIME
    store.create(owner.id)
    assert len(session_rows(tmp_path)) == 1


def test_retired_owner_credentials_open_nothing(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("PORTFOLIO_OWNER_PASSWORD", "correct horse battery")
    monkeypatch.setenv("PORTFOLIO_OWNER_TOKEN", "owner-test-token")
    client, _ = desk(tmp_path)
    users(tmp_path).bind_owner(ISSUER, OWNER_SUBJECT)

    login = client.post("/api/auth/login", json={"password": "correct horse battery"})
    assert login.status_code == 401
    assert "set-cookie" not in login.headers
    assert (
        client.get("/api/overview", headers=bearer("owner-test-token")).status_code
        == 401
    )
    assert client.get("/api/overview", headers=bearer(token())).status_code == 401
    client.cookies.set("portfolio_owner_session", "9999999999.forged")
    assert client.get("/api/overview").status_code == 401
    session = client.get("/api/auth/session")
    assert session.json()["authenticated"] is False
    assert 'portfolio_owner_session=""' in session.headers["set-cookie"]


def test_local_runs_keep_no_sign_in_routes(tmp_path) -> None:
    client = TestClient(make_app(tmp_path, fixture_identity=True))
    assert client.post("/api/auth/login", json={"password": "x"}).status_code in {
        404,
        405,
    }
    assert client.post("/api/auth/logout").status_code in {404, 405}
    assert client.get("/api/auth/google/start").status_code == 404
    assert client.get("/api/auth/google/callback").status_code == 404
    session = client.get("/api/auth/session").json()
    assert (session["login_required"], session["provider"]) == (False, None)


def test_signed_in_cross_site_writes_are_refused(tmp_path) -> None:
    client, exchange = desk(tmp_path)
    users(tmp_path).bind_owner(ISSUER, OWNER_SUBJECT)
    assert sign_in(client, exchange) is None
    cross = {"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"}
    assert client.post("/api/refresh", headers=cross).status_code == 403
    foreign = client.post("/api/refresh", headers={"Origin": "https://evil.example"})
    assert foreign.status_code == 403
    assert client.post("/api/auth/logout", headers=cross).status_code == 403
    assert client.get("/api/overview").status_code == 200
    same = {"Origin": DASHBOARD, "Sec-Fetch-Site": "same-origin"}
    assert client.post("/api/refresh", headers=same).status_code == 200


def test_unknown_bearer_tokens_are_not_stored_when_sign_in_is_required(
    tmp_path,
) -> None:
    client, _ = desk(tmp_path)
    assert client.get("/api/overview", headers=bearer("guess")).status_code == 401
    assert recorded_calls(tmp_path) == 0


def test_bots_keep_working_beside_google_sign_in(tmp_path) -> None:
    client, exchange = desk(tmp_path)
    owner = users(tmp_path).bind_owner(ISSUER, OWNER_SUBJECT)

    database = Database(f"sqlite:///{tmp_path / 'portfolio.db'}")
    _, secret = BotTokenStore(database.for_user(owner.id)).create("scout", "research")
    assert client.get("/api/overview", headers=bearer(secret)).status_code == 200
    assert sign_in(client, exchange) is None
    assert client.get("/api/overview").status_code == 200
    # A session cookie is not a bot token, and a bot token is not a session.
    session = client.cookies[SESSION_COOKIE]
    client.cookies.clear()
    assert client.get("/api/overview", headers=bearer(session)).status_code == 401
    client.cookies.set(SESSION_COOKIE, secret)
    assert client.get("/api/overview").status_code == 401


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
    client, exchange = desk(tmp_path)
    owner = users(tmp_path).bind_owner(ISSUER, OWNER_SUBJECT)
    assert sign_in(client, exchange) is None
    assert client.get("/api/overview").status_code == 200
    set_enabled(tmp_path, owner.id, False)
    refused = client.get("/api/overview")
    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == "account_disabled"
    assert client.get("/api/auth/session").json()["authenticated"] is False
    assert sign_in(client, exchange) == "account_disabled"


def test_malformed_or_ambiguous_bearer_is_refused(tmp_path) -> None:
    client, _ = desk(tmp_path)
    users(tmp_path).bind_owner(ISSUER, OWNER_SUBJECT)
    for headers in (
        {"Authorization": "Basic b3duZXI6cGFzcw=="},
        {"Authorization": "Bearer"},
        {"Authorization": "Bearer token extra"},
        {"Authorization": "Bearer  token"},
        [("Authorization", "Bearer token"), ("Authorization", "Bearer x")],
    ):
        refused = client.get("/api/overview", headers=headers)
        assert refused.status_code == 401
        assert refused.json()["error"]["code"] == "invalid_token"


def test_scheduler_browser_and_bot_principals_stay_separate(tmp_path) -> None:
    cron = "c" * 40
    exchange = TokenEndpoint()
    app = make_app(tmp_path, google=verifier(exchange=exchange), cron_secret=cron)

    @app.get("/api/test/me")
    async def me(user_id: str = Depends(require_user)) -> dict[str, str]:
        return {"user_id": user_id}

    @app.get("/api/test/browser")
    async def browser(principal: Principal = Depends(require_browser)) -> dict:
        return {"kind": principal.kind}

    client = TestClient(app, base_url=DASHBOARD, follow_redirects=False)
    owner = users(tmp_path).bind_owner(ISSUER, OWNER_SUBJECT)
    database = Database(f"sqlite:///{tmp_path / 'portfolio.db'}").for_user(owner.id)
    _, bot = BotTokenStore(database).create("scout", "research")

    assert client.get("/api/jobs/tick", headers=bearer(cron)).status_code != 401
    for method, path in (("GET", "/api/overview"), ("POST", "/api/jobs/tick")):
        refused = client.request(method, path, headers=bearer(cron))
        assert refused.status_code == 401

    assert sign_in(client, exchange) is None
    assert client.get("/api/test/browser").json() == {"kind": "google"}
    assert client.get("/api/test/me").json() == {"user_id": owner.id}
    # An Authorization header always decides; the cookie never upgrades a bot.
    for path in ("/api/test/browser", "/api/auth/session"):
        assert client.get(path, headers=bearer(bot)).status_code == 403


def waiting_desk(tmp_path):
    """A database held at the users revision, as before the ownership upgrade."""
    url = f"sqlite:///{tmp_path / 'waiting.db'}"
    upgrade_database(url, USERS_REVISION)
    assert at_revision(url, USERS_REVISION)
    store = UserStore(Database(url, auto_upgrade=False, require_head=False))
    exchange = TokenEndpoint()
    app = create_owner_verification_app(store, verifier(exchange=exchange))
    return TestClient(app, base_url=DASHBOARD, follow_redirects=False), exchange, store


def test_owner_is_verified_before_the_ownership_upgrade(tmp_path) -> None:
    client, exchange, store = waiting_desk(tmp_path)
    assert client.get("/api/auth/session").json() == {
        "login_required": True,
        "authenticated": False,
        "provider": "google",
    }
    assert sign_in(client, exchange) == "owner_binding_missing"
    assert store.legacy_owner() is None

    owner = store.bind_owner(ISSUER, OWNER_SUBJECT)
    assert sign_in(client, exchange, sub="999999999999999999999") == "not_invited"
    pending = store.legacy_owner()
    assert pending is not None and pending.verified_at is None

    assert sign_in(client, exchange) == "owner_verified"
    verified = store.legacy_owner()
    assert verified is not None and verified.id == owner.id
    assert verified.verified_at is not None
    assert not any("session" in name for name in client.cookies)


def test_waiting_desk_serves_nothing_but_sign_in(tmp_path) -> None:
    client, exchange, store = waiting_desk(tmp_path)
    store.bind_owner(ISSUER, OWNER_SUBJECT)
    assert sign_in(client, exchange) == "owner_verified"
    for method, path, headers in (
        ("GET", "/api/overview", {}),
        ("GET", "/api/jobs/tick", bearer("cron-secret")),
        ("POST", "/api/auth/logout", {}),
        ("POST", "/api/auth/google/callback", {}),
    ):
        response = client.request(method, path, headers=headers)
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "schema_not_ready"
        assert response.headers["cache-control"] == "private, no-store"


def test_waiting_desk_does_not_verify_a_mismatched_or_disabled_owner(tmp_path) -> None:
    client, exchange, store = waiting_desk(tmp_path)
    owner = store.bind_owner(ISSUER, OWNER_SUBJECT)
    store.set_enabled(owner.id, False)
    assert sign_in(client, exchange) == "account_disabled"
    state, _ = start(client)
    exchange.claims = {"nonce": "another-attempt"}
    refused = client.get(
        "/api/auth/google/callback", params={"code": "code-1", "state": state}
    )
    assert refused.headers["location"] == "/?sign_in=failed"
    pending = store.legacy_owner()
    assert pending is not None and pending.verified_at is None
