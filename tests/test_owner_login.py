import pytest
from fastapi.testclient import TestClient

from portfolio_mcp.api import create_app
from portfolio_mcp.fixtures import FixturePortfolioProvider
from portfolio_mcp.owner_login import (
    LOCKOUT_SECONDS,
    MAX_FAILURES,
    SESSION_COOKIE,
    SESSION_SECONDS,
    OwnerLogin,
)

PASSWORD = "correct horse battery"
SECRET = "s" * 32


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


def make_client(tmp_path, owner_login: OwnerLogin | None) -> TestClient:
    app = create_app(
        FixturePortfolioProvider(),
        database_url=f"sqlite:///{tmp_path / 'portfolio.db'}",
        owner_login=owner_login,
    )
    return TestClient(app, base_url="https://testserver")


def owner(clock: Clock | None = None, **changes) -> OwnerLogin:
    values = {"password": PASSWORD, "session_secret": SECRET, **changes}
    return OwnerLogin(clock=clock or Clock(), **values)


def sign_in(client: TestClient) -> None:
    response = client.post("/api/auth/login", json={"password": PASSWORD})
    assert response.status_code == 200


def test_local_runs_without_login_configuration_stay_open(tmp_path) -> None:
    assert OwnerLogin.from_environment({}) is None
    client = make_client(tmp_path, None)

    assert client.get("/api/health").status_code == 200
    assert client.get("/api/auth/session").json() == {
        "login_required": False,
        "authenticated": True,
    }
    assert client.post("/api/auth/login", json={"password": "x"}).status_code == 404


@pytest.mark.parametrize(
    "environment",
    [
        {"VERCEL": "1"},
        {"VERCEL": "1", "PORTFOLIO_OWNER_PASSWORD": PASSWORD},
        {"VERCEL": "1", "PORTFOLIO_SESSION_SECRET": SECRET},
        {
            "VERCEL": "1",
            "PORTFOLIO_OWNER_PASSWORD": "short",
            "PORTFOLIO_SESSION_SECRET": SECRET,
        },
        {
            "VERCEL": "1",
            "PORTFOLIO_OWNER_PASSWORD": PASSWORD,
            "PORTFOLIO_SESSION_SECRET": "short",
        },
        {"PORTFOLIO_OWNER_PASSWORD": PASSWORD},
    ],
)
def test_hosted_app_without_complete_login_configuration_is_closed(
    tmp_path, environment
) -> None:
    client = make_client(tmp_path, OwnerLogin.from_environment(environment))

    for method, path in [
        ("GET", "/api/health"),
        ("GET", "/api/overview"),
        ("GET", "/api/auth/session"),
        ("POST", "/api/refresh"),
        ("GET", "/openapi.json"),
    ]:
        response = client.request(method, path)
        assert response.status_code == 503, path
        assert response.json()["error"]["code"] == "owner_login_not_configured"
    response = client.post("/api/auth/login", json={"password": PASSWORD})
    assert response.status_code == 503
    assert SESSION_COOKIE not in response.cookies


def test_every_route_refuses_callers_without_a_session(tmp_path) -> None:
    client = make_client(tmp_path, owner())
    open_paths = {"/api/auth/session", "/api/auth/login", "/api/auth/logout"}
    checked = 0
    for route in client.app.routes:  # type: ignore[attr-defined]
        path = getattr(route, "path", "")
        if path in open_paths:
            continue
        for method in getattr(route, "methods", None) or {"GET"}:
            response = client.request(
                method,
                path,
                headers={"Authorization": "Bearer not-a-session"},
            )
            assert response.status_code == 401, (method, path)
            if method != "HEAD":
                assert response.json()["error"]["code"] == "owner_login_required"
            checked += 1
    assert checked > 30
    assert client.get("/api/auth/session").json() == {
        "login_required": True,
        "authenticated": False,
    }


def test_owner_signs_in_uses_the_api_and_signs_out(tmp_path) -> None:
    client = make_client(tmp_path, owner(secure_cookie=True))

    response = client.post("/api/auth/login", json={"password": PASSWORD})

    assert response.status_code == 200
    cookie = response.headers["set-cookie"]
    assert "HttpOnly" in cookie
    assert "Secure" in cookie
    assert "SameSite=strict" in cookie
    assert PASSWORD not in cookie
    assert client.get("/api/health").json() == {"status": "ok"}
    assert client.get("/api/auth/session").json()["authenticated"] is True

    assert client.post("/api/auth/logout").status_code == 200
    assert client.get("/api/health").status_code == 401


def test_wrong_password_sets_no_session_and_repeated_failures_lock(tmp_path) -> None:
    clock = Clock()
    client = make_client(tmp_path, owner(clock))

    for _ in range(MAX_FAILURES):
        response = client.post("/api/auth/login", json={"password": "wrong"})
        assert response.status_code == 401
        assert "set-cookie" not in response.headers
    locked = client.post("/api/auth/login", json={"password": PASSWORD})
    assert locked.status_code == 429
    assert client.get("/api/health").status_code == 401

    clock.now += LOCKOUT_SECONDS
    sign_in(client)
    assert client.get("/api/health").status_code == 200


def test_expired_forged_and_stale_sessions_are_refused(tmp_path) -> None:
    clock = Clock()
    login = owner(clock)
    client = make_client(tmp_path, login)
    token = login.issue_session()
    expires, _, signature = token.partition(".")

    def status(value: str) -> int:
        client.cookies.clear()
        client.cookies.set(SESSION_COOKIE, value)
        return client.get("/api/health").status_code

    assert status(token) == 200
    assert status(f"{int(expires) + 1}.{signature}") == 401
    assert status(f"{expires}.{'0' * 64}") == 401
    assert status("garbage") == 401
    assert status(owner(clock, session_secret="t" * 32).issue_session()) == 401
    assert status(owner(clock, password="another long password").issue_session()) == 401
    clock.now += SESSION_SECONDS
    assert status(token) == 401


def test_cross_site_writes_are_refused_even_with_a_session(tmp_path) -> None:
    client = make_client(tmp_path, owner())
    sign_in(client)

    refused = client.post("/api/refresh", headers={"Origin": "https://evil.example"})
    allowed = client.post("/api/refresh", headers={"Origin": "https://testserver"})

    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == "cross_site_request"
    assert allowed.status_code != 403
    browser_cross_site = client.post(
        "/api/refresh",
        headers={"Origin": "https://testserver", "Sec-Fetch-Site": "cross-site"},
    )
    proxied_same_origin = client.post(
        "/api/refresh",
        headers={"Origin": "http://localhost:5173", "Sec-Fetch-Site": "same-origin"},
    )
    assert browser_cross_site.status_code == 403
    assert proxied_same_origin.status_code != 403
