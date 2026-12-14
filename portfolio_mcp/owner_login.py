import hashlib
import hmac
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel

SESSION_COOKIE = "portfolio_owner_session"
SESSION_SECONDS = 12 * 60 * 60
MIN_PASSWORD_LENGTH = 12
MIN_SECRET_LENGTH = 32
MAX_FAILURES = 5
LOCKOUT_SECONDS = 60
OPEN_PATHS = {"/api/auth/session", "/api/auth/login", "/api/auth/logout"}


class LoginRequest(BaseModel):
    password: str


@dataclass
class OwnerLogin:
    password: str | None
    session_secret: str | None
    secure_cookie: bool = True
    clock: Callable[[], float] = time.time
    _failures: int = field(default=0, init=False)
    _locked_until: float = field(default=0.0, init=False)

    @classmethod
    def from_environment(
        cls, environment: Mapping[str, str] | None = None
    ) -> "OwnerLogin | None":
        source = os.environ if environment is None else environment
        password = source.get("PORTFOLIO_OWNER_PASSWORD") or None
        secret = source.get("PORTFOLIO_SESSION_SECRET") or None
        hosted = bool(source.get("VERCEL"))
        if not hosted and password is None and secret is None:
            return None
        return cls(password, secret, secure_cookie=hosted)

    @property
    def configured(self) -> bool:
        return (
            self.password is not None
            and self.session_secret is not None
            and len(self.password) >= MIN_PASSWORD_LENGTH
            and len(self.session_secret) >= MIN_SECRET_LENGTH
        )

    def _signature(self, expires_at: int) -> str:
        assert self.password is not None and self.session_secret is not None
        password_digest = hashlib.sha256(self.password.encode()).hexdigest()
        return hmac.new(
            self.session_secret.encode(),
            f"{expires_at}.{password_digest}".encode(),
            hashlib.sha256,
        ).hexdigest()

    def issue_session(self) -> str:
        expires_at = int(self.clock()) + SESSION_SECONDS
        return f"{expires_at}.{self._signature(expires_at)}"

    def session_is_valid(self, token: str | None) -> bool:
        if not self.configured or not token:
            return False
        expires, _, signature = token.partition(".")
        if not expires.isascii() or not expires.isdigit():
            return False
        expires_at = int(expires)
        if expires_at <= self.clock():
            return False
        return hmac.compare_digest(
            signature.encode(), self._signature(expires_at).encode()
        )

    def request_has_session(self, request: Request) -> bool:
        return self.session_is_valid(request.cookies.get(SESSION_COOKIE))

    def locked_out(self) -> bool:
        return self.clock() < self._locked_until

    def password_matches(self, candidate: str) -> bool:
        assert self.password is not None
        matches = hmac.compare_digest(candidate.encode(), self.password.encode())
        if matches:
            self._failures = 0
            return True
        self._failures += 1
        if self._failures >= MAX_FAILURES:
            self._failures = 0
            self._locked_until = self.clock() + LOCKOUT_SECONDS
        return False


def _error(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message}},
        headers={"Cache-Control": "private, no-store"},
    )


def cross_site(request: Request) -> bool:
    fetch_site = request.headers.get("sec-fetch-site")
    if fetch_site is not None:
        return fetch_site not in {"same-origin", "none"}
    origin = request.headers.get("origin")
    if origin is None:
        return False
    return urlsplit(origin).netloc != request.headers.get("host")


_SESSION_MODES = {
    "local": "local",
    "owner_session": "legacy",
    "owner_token": "legacy",
    "clerk": "clerk",
}


def install_owner_login(
    app: FastAPI,
    owner_login: OwnerLogin | None,
    *,
    clerk_enabled: bool = False,
) -> None:
    @app.get("/api/auth/session")
    async def session(request: Request) -> JSONResponse:
        principal = getattr(request.state, "principal", None)
        mode = _SESSION_MODES.get(getattr(principal, "kind", ""))
        body: dict[str, object] = {
            "login_required": owner_login is not None or clerk_enabled,
            "authenticated": mode is not None,
            "password_login": owner_login is not None,
            "clerk": clerk_enabled,
        }
        if mode is not None:
            body["mode"] = mode
            body["user_id"] = getattr(principal, "user_id", None)
        return JSONResponse(body, headers={"Cache-Control": "private, no-store"})

    @app.post("/api/auth/login")
    async def login(body: LoginRequest) -> Response:
        if owner_login is None:
            return _error(404, "owner_login_disabled", "Owner login is not enabled")
        if owner_login.locked_out():
            return _error(
                429, "owner_login_locked", "Too many attempts; try again shortly"
            )
        if not owner_login.password_matches(body.password):
            return _error(401, "invalid_owner_password", "Incorrect password")
        response = JSONResponse(
            {"authenticated": True}, headers={"Cache-Control": "private, no-store"}
        )
        response.set_cookie(
            SESSION_COOKIE,
            owner_login.issue_session(),
            max_age=SESSION_SECONDS,
            httponly=True,
            secure=owner_login.secure_cookie,
            samesite="strict",
            path="/",
        )
        return response

    @app.post("/api/auth/logout")
    async def logout() -> Response:
        response = JSONResponse(
            {"authenticated": False}, headers={"Cache-Control": "private, no-store"}
        )
        response.delete_cookie(SESSION_COOKIE, path="/")
        return response
