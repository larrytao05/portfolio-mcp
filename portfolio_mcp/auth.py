import hmac
import os
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
import jwt
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from portfolio_mcp.admission import AdmissionPolicy
from portfolio_mcp.bot_tokens import CRON_ROUTE, BotTokenAuthenticator, bot_may_call
from portfolio_mcp.users import UserStore

PrincipalKind = Literal["local", "clerk", "bot", "scheduler"]
BROWSER_KINDS = frozenset({"local", "clerk"})
SESSION_PATH = "/api/auth/session"
RETIRED_SESSION_COOKIE = "portfolio_owner_session"
RETIRED_CREDENTIALS = (
    "PORTFOLIO_OWNER_PASSWORD",
    "PORTFOLIO_SESSION_SECRET",
    "PORTFOLIO_OWNER_TOKEN",
)
JWKS_CACHE_SECONDS = 60 * 60
JWKS_REFRESH_SECONDS = 30
JWKS_TIMEOUT_SECONDS = 5.0
CLOCK_SKEW_SECONDS = 30
_REQUIRED_CLAIMS = ["exp", "iat", "nbf", "iss", "sub", "sid", "azp"]


class AuthConfigurationError(Exception):
    pass


class ClerkSessionError(Exception):
    pass


class ClerkUnavailableError(Exception):
    pass


@dataclass(frozen=True)
class Principal:
    kind: PrincipalKind
    user_id: str | None = None
    session_id: str | None = None
    token_id: str | None = None
    role: str | None = None


@dataclass(frozen=True)
class ClerkClaims:
    issuer: str
    subject: str
    session_id: str


def _origin(value: str) -> str | None:
    try:
        parts = urlsplit(value)
        parts.port
    except ValueError:
        return None
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        return None
    if parts.path not in {"", "/"} or parts.query or parts.fragment:
        return None
    if parts.username or parts.password:
        return None
    return f"{parts.scheme}://{parts.netloc}"


@dataclass(frozen=True)
class ClerkSettings:
    issuer: str
    authorized_parties: frozenset[str]
    owner_subject: str
    audience: str | None = None

    @property
    def jwks_url(self) -> str:
        return f"{self.issuer}/.well-known/jwks.json"

    @classmethod
    def from_environment(
        cls, environment: Mapping[str, str] | None = None
    ) -> "ClerkSettings | None":
        source = os.environ if environment is None else environment
        issuer = (source.get("CLERK_ISSUER") or "").strip().rstrip("/")
        if not issuer and any(source.get(name) for name in RETIRED_CREDENTIALS):
            raise AuthConfigurationError(
                "Owner password and token sign-in are retired; configure Clerk"
            )
        if not issuer and not source.get("VERCEL"):
            return None
        try:
            parts = urlsplit(issuer)
            parts.port
        except ValueError as error:
            raise AuthConfigurationError("CLERK_ISSUER must be an https URL") from error
        if (
            parts.scheme != "https"
            or not parts.hostname
            or parts.username is not None
            or parts.netloc != parts.netloc.lower()
            or issuer != f"https://{parts.netloc}"
        ):
            raise AuthConfigurationError(
                "CLERK_ISSUER must be a lowercase https origin with no path"
            )
        parties = [
            item.strip()
            for item in (source.get("CLERK_AUTHORIZED_PARTIES") or "").split(",")
            if item.strip()
        ]
        origins = {_origin(item) for item in parties}
        if not parties or None in origins:
            raise AuthConfigurationError(
                "CLERK_AUTHORIZED_PARTIES must list the dashboard origins"
            )
        subject = (source.get("PORTFOLIO_OWNER_CLERK_SUBJECT") or "").strip()
        if not subject:
            raise AuthConfigurationError("PORTFOLIO_OWNER_CLERK_SUBJECT is required")
        audience = (source.get("CLERK_AUDIENCE") or "").strip() or None
        return cls(
            issuer,
            frozenset(origin for origin in origins if origin is not None),
            subject,
            audience,
        )


def fetch_jwks(url: str) -> Mapping[str, Any]:
    response = httpx.get(url, timeout=JWKS_TIMEOUT_SECONDS, follow_redirects=False)
    response.raise_for_status()
    return response.json()


def _signing_keys(document: Mapping[str, Any]) -> dict[str, jwt.PyJWK]:
    keys: dict[str, jwt.PyJWK] = {}
    entries = document.get("keys") if isinstance(document, Mapping) else None
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict):
            continue
        kid = entry.get("kid")
        if entry.get("kty") != "RSA" or not isinstance(kid, str) or not kid:
            continue
        if entry.get("use", "sig") != "sig" or entry.get("alg", "RS256") != "RS256":
            continue
        try:
            keys[kid] = jwt.PyJWK(entry, algorithm="RS256")
        except jwt.PyJWTError:
            continue
    return keys


class ClerkVerifier:
    def __init__(
        self,
        settings: ClerkSettings,
        fetch: Callable[[str], Mapping[str, Any]] = fetch_jwks,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.settings = settings
        self._fetch = fetch
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self._keys: dict[str, jwt.PyJWK] = {}
        self._fetched_at: float | None = None
        self._attempted_at: float | None = None

    def _key(self, kid: str) -> jwt.PyJWK | None:
        with self._lock:
            now = self._monotonic()
            fresh = (
                self._fetched_at is not None
                and now - self._fetched_at < JWKS_CACHE_SECONDS
            )
            if fresh and kid in self._keys:
                return self._keys[kid]
            if (
                self._attempted_at is not None
                and now - self._attempted_at < JWKS_REFRESH_SECONDS
            ):
                if not fresh:
                    raise ClerkUnavailableError("Signing keys are unavailable")
                return None
            self._attempted_at = now
            try:
                keys = _signing_keys(self._fetch(self.settings.jwks_url))
            except Exception as error:
                if fresh:
                    return None
                raise ClerkUnavailableError("Signing keys are unavailable") from error
            self._keys, self._fetched_at = keys, now
            return keys.get(kid)

    def verify(self, token: str) -> ClerkClaims:
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as error:
            raise ClerkSessionError("Malformed session token") from error
        kid = header.get("kid")
        if header.get("alg") != "RS256" or not isinstance(kid, str) or not kid:
            raise ClerkSessionError("Unsupported session token")
        key = self._key(kid)
        if key is None:
            raise ClerkSessionError("Unknown signing key")
        settings = self.settings
        try:
            claims = jwt.decode(
                token,
                key.key,
                algorithms=["RS256"],
                issuer=settings.issuer,
                audience=settings.audience,
                leeway=CLOCK_SKEW_SECONDS,
                options={
                    "require": _REQUIRED_CLAIMS,
                    "verify_aud": settings.audience is not None,
                },
            )
        except jwt.PyJWTError as error:
            raise ClerkSessionError("Invalid session token") from error
        subject, session_id = claims.get("sub"), claims.get("sid")
        if not isinstance(subject, str) or not subject:
            raise ClerkSessionError("Invalid session subject")
        if not isinstance(session_id, str) or not session_id:
            raise ClerkSessionError("Invalid session id")
        if claims.get("azp") not in settings.authorized_parties:
            raise ClerkSessionError("Unauthorized party")
        if claims.get("sts", "active") != "active" or "act" in claims:
            raise ClerkSessionError("Session is not active")
        return ClerkClaims(settings.issuer, subject, session_id)


def _error(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message}},
        headers={"Cache-Control": "private, no-store"},
    )


def _matched_route(app: FastAPI, request: Request) -> tuple[str | None, dict]:
    from starlette.routing import Match

    for route in app.router.routes:
        match, child_scope = route.matches(request.scope)
        if match == Match.FULL:
            return getattr(route, "path", None), child_scope.get("path_params", {})
    return None, {}


def _same_secret(candidate: str, secret: str | None) -> bool:
    return bool(secret) and hmac.compare_digest(
        candidate.encode(), (secret or "").encode()
    )


def cross_site(request: Request) -> bool:
    fetch_site = request.headers.get("sec-fetch-site")
    if fetch_site is not None:
        return fetch_site not in {"same-origin", "none"}
    origin = request.headers.get("origin")
    if origin is None:
        return False
    return urlsplit(origin).netloc != request.headers.get("host")


def _looks_like_jwt(credential: str) -> bool:
    return credential.count(".") == 2 and credential.startswith("ey")


def install_auth(
    app: FastAPI,
    *,
    users: UserStore,
    bot_tokens: BotTokenAuthenticator,
    cron_secret: str | None = None,
    clerk: ClerkVerifier | None = None,
    admission: AdmissionPolicy | None = None,
) -> None:
    policy = admission or AdmissionPolicy.from_environment()
    sign_in_required = clerk is not None

    def owner_id() -> str | None:
        owner = users.legacy_owner()
        return owner.id if owner is not None and owner.enabled else None

    async def proceed(request: Request, call_next, principal: Principal | None):  # type: ignore[no-untyped-def]
        if principal is not None and principal.kind != "scheduler":
            if not policy.configured:
                return _error(503, "admission_not_configured", "Sign-in is closed")
        request.state.principal = principal
        return await call_next(request)

    async def clerk_session(request: Request, call_next, credential: str):  # type: ignore[no-untyped-def]
        assert clerk is not None
        try:
            claims = await run_in_threadpool(clerk.verify, credential)
        except ClerkUnavailableError:
            return _error(503, "auth_unavailable", "Sign-in is temporarily unavailable")
        except ClerkSessionError:
            return _error(401, "invalid_session", "Sign in again")
        if not policy.configured:
            return _error(503, "admission_not_configured", "Sign-in is closed")
        user = users.find(claims.issuer, claims.subject)
        if user is None and claims.subject == clerk.settings.owner_subject:
            return _error(
                503, "owner_binding_missing", "The owner account is not bound yet"
            )
        if user is None and policy.creates_on_first_session:
            user = await run_in_threadpool(
                users.admit_open, claims.issuer, claims.subject
            )
        if user is not None and not user.enabled:
            return _error(403, "account_disabled", "This account is disabled")
        if (
            user is not None
            and user.is_legacy_owner
            and claims.subject != clerk.settings.owner_subject
        ):
            return _error(403, "not_invited", "This account has not been invited")
        if user is None and policy.mode == "owner_only":
            return _error(403, "not_invited", "This account has not been invited")
        if not policy.admits(user):
            return _error(403, "awaiting_access", "Awaiting access")
        assert user is not None
        if user.verified_at is None:
            users.mark_verified(user.id)
        principal = Principal("clerk", user_id=user.id, session_id=claims.session_id)
        return await proceed(request, call_next, principal)

    async def bot_call(request: Request, call_next, credential: str):  # type: ignore[no-untyped-def]
        method, path = request.method, request.url.path
        route, path_params = _matched_route(app, request)
        token = bot_tokens.find(credential)
        if token is None or token.revoked_at is not None:
            outcome = "unknown_token" if token is None else "revoked_token"
            audit = not sign_in_required and not _looks_like_jwt(credential)
            if token is not None or audit:
                bot_tokens.record_call(token, method, path, route, outcome, 401)
            return _error(401, "invalid_token", "The token is invalid or revoked")
        owner = users.get(token.user_id) if token.user_id else None
        if owner is None or not owner.enabled:
            bot_tokens.record_call(token, method, path, route, "disabled_user", 403)
            return _error(403, "not_invited", "This account is not enabled")
        if not bot_may_call(token.role, method, route, path_params):
            bot_tokens.record_call(token, method, path, route, "denied", 403)
            return _error(
                403, "bot_token_forbidden", "Bot tokens cannot call this endpoint"
            )
        if not policy.configured:
            bot_tokens.record_call(token, method, path, route, "denied", 503)
            return _error(503, "admission_not_configured", "Sign-in is closed")
        owner = users.get(token.user_id) if token.user_id else None
        if not policy.admits(owner):
            bot_tokens.record_call(token, method, path, route, "denied", 403)
            return _error(403, "account_disabled", "The bot's owner is not admitted")
        request.state.bot_token = token
        principal = Principal(
            "bot", user_id=token.user_id, token_id=token.id, role=token.role
        )
        status_code = 500
        try:
            response = await proceed(request, call_next, principal)
            status_code = response.status_code
        finally:
            bot_tokens.record_call(token, method, path, route, "allowed", status_code)
        return response

    async def dispatch(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.principal = None
        if request.method == "OPTIONS":
            return await call_next(request)
        if (
            sign_in_required
            and request.method not in {"GET", "HEAD"}
            and cross_site(request)
        ):
            return _error(403, "cross_site_request", "Cross-site request refused")
        headers = request.headers.getlist("authorization")
        if len(headers) > 1:
            return _error(401, "invalid_token", "Send one Authorization header")
        if headers:
            scheme, _, credential = headers[0].partition(" ")
            if (
                scheme.lower() != "bearer"
                or not credential
                or any(character.isspace() for character in credential)
            ):
                return _error(401, "invalid_token", "The token is invalid or revoked")
            # The scheduler's secret opens the tick route only; it takes no input.
            if (request.method, request.url.path) == (
                "GET",
                CRON_ROUTE,
            ) and _same_secret(credential, cron_secret):
                return await proceed(request, call_next, Principal("scheduler"))
            if clerk is not None and _looks_like_jwt(credential):
                return await clerk_session(request, call_next, credential)
            return await bot_call(request, call_next, credential)
        if sign_in_required:
            if request.url.path == SESSION_PATH:
                return await proceed(request, call_next, None)
            return _error(401, "sign_in_required", "Sign in to continue")
        return await proceed(request, call_next, Principal("local", user_id=owner_id()))

    @app.middleware("http")
    async def authenticate(request: Request, call_next):  # type: ignore[no-untyped-def]
        response = await dispatch(request, call_next)
        response.headers.setdefault("Cache-Control", "private, no-store")
        return response

    @app.get(SESSION_PATH)
    async def session(request: Request) -> JSONResponse:
        principal = current_principal(request)
        authenticated = principal is not None and principal.kind in BROWSER_KINDS
        body: dict[str, object] = {
            "login_required": sign_in_required,
            "authenticated": authenticated,
            "clerk": clerk is not None,
        }
        if principal is not None and authenticated:
            body["mode"] = principal.kind
            body["user_id"] = principal.user_id
        response = JSONResponse(body, headers={"Cache-Control": "private, no-store"})
        if RETIRED_SESSION_COOKIE in request.cookies:
            response.delete_cookie(RETIRED_SESSION_COOKIE, path="/")
        return response

    app.state.sign_in_required = sign_in_required
    app.state.clerk_enabled = clerk is not None


def current_principal(request: Request) -> Principal | None:
    return getattr(request.state, "principal", None)


def require_user(request: Request) -> str:
    principal = current_principal(request)
    if principal is None:
        raise HTTPException(status_code=401, detail="Sign in required")
    if principal.kind == "scheduler":
        raise HTTPException(status_code=403, detail="No user context")
    if principal.user_id is None:
        raise HTTPException(status_code=503, detail="The owner account is not bound")
    return principal.user_id


def require_browser(request: Request) -> Principal:
    principal = current_principal(request)
    if principal is None:
        raise HTTPException(status_code=401, detail="Sign in required")
    if principal.kind not in BROWSER_KINDS:
        raise HTTPException(status_code=403, detail="Browser sign-in required")
    return principal


def create_unavailable_app(code: str, message: str) -> FastAPI:
    app = FastAPI(title="Portfolio Dashboard API")

    @app.middleware("http")
    async def unavailable(request: Request, call_next):  # type: ignore[no-untyped-def]
        return _error(503, code, message)

    return app
