import hmac
import secrets
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from portfolio_mcp.admission import AdmissionPolicy
from portfolio_mcp.bot_tokens import CRON_ROUTE, BotTokenAuthenticator, bot_may_call
from portfolio_mcp.browser_sessions import SESSION_LIFETIME, BrowserSessionStore
from portfolio_mcp.google_sign_in import (
    CALLBACK_PATH,
    GOOGLE_ISSUER,
    AuthConfigurationError,
    GoogleSignIn,
    GoogleSignInError,
    GoogleUnavailableError,
    SignInAttempt,
)
from portfolio_mcp.users import User, UserStore

__all__ = ["AuthConfigurationError"]

PrincipalKind = Literal["local", "google", "bot", "scheduler"]
BROWSER_KINDS = frozenset({"local", "google"})
SESSION_PATH = "/api/auth/session"
START_PATH = "/api/auth/google/start"
LOGOUT_PATH = "/api/auth/logout"
SIGNED_OUT_PATHS = frozenset({SESSION_PATH, START_PATH, CALLBACK_PATH, LOGOUT_PATH})
SESSION_COOKIE = "portfolio_session"
ATTEMPT_COOKIE = "portfolio_sign_in"
ATTEMPT_SECONDS = 10 * 60
RETIRED_SESSION_COOKIE = "portfolio_owner_session"


@dataclass(frozen=True)
class Principal:
    kind: PrincipalKind
    user_id: str | None = None
    session_id: str | None = None
    token_id: str | None = None
    role: str | None = None


@dataclass(frozen=True)
class Refusal:
    status_code: int
    code: str
    message: str


def cookie_name(name: str, secure: bool) -> str:
    return f"__Host-{name}" if secure else name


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


async def _returned_subject(
    google: GoogleSignIn, request: Request, attempt_cookie: str
) -> tuple[str | None, str | None]:
    """The Google account ID this browser's own sign-in proved, or why not."""
    attempt = SignInAttempt.decode(request.cookies.get(attempt_cookie))
    code, state = request.query_params.get("code"), request.query_params.get("state")
    if attempt is None or not state or not code:
        return None, "failed"
    if not secrets.compare_digest(state.encode(), attempt.state.encode()):
        return None, "failed"
    try:
        return await run_in_threadpool(google.subject, code, attempt), None
    except GoogleUnavailableError:
        return None, "unavailable"
    except GoogleSignInError:
        return None, "failed"


def _to_dashboard(outcome: str | None, attempt_cookie: str, secure: bool) -> Response:
    response = RedirectResponse(f"/?sign_in={outcome}" if outcome else "/", 303)
    response.headers["Cache-Control"] = "private, no-store"
    response.delete_cookie(
        attempt_cookie, path="/", secure=secure, httponly=True, samesite="lax"
    )
    return response


def _to_google(google: GoogleSignIn, attempt_cookie: str, secure: bool) -> Response:
    attempt = SignInAttempt.new()
    response = RedirectResponse(google.authorization_url(attempt), status_code=303)
    # Lax, so the cookie comes back when Google returns the browser here.
    response.set_cookie(
        attempt_cookie,
        attempt.encode(),
        max_age=ATTEMPT_SECONDS,
        path="/",
        samesite="lax",
        secure=secure,
        httponly=True,
    )
    return response


def install_auth(
    app: FastAPI,
    *,
    users: UserStore,
    bot_tokens: BotTokenAuthenticator,
    sessions: BrowserSessionStore,
    cron_secret: str | None = None,
    google: GoogleSignIn | None = None,
    admission: AdmissionPolicy | None = None,
) -> None:
    policy = admission or AdmissionPolicy.from_environment()
    sign_in_required = google is not None
    secure = google is not None and google.settings.secure
    session_cookie = cookie_name(SESSION_COOKIE, secure)
    attempt_cookie = cookie_name(ATTEMPT_COOKIE, secure)

    def owner_id() -> str | None:
        owner = users.legacy_owner()
        return owner.id if owner is not None and owner.enabled else None

    async def proceed(request: Request, call_next, principal: Principal | None):  # type: ignore[no-untyped-def]
        if principal is not None and principal.kind != "scheduler":
            if not policy.configured:
                return _error(503, "admission_not_configured", "Sign-in is closed")
        request.state.principal = principal
        return await call_next(request)

    def refusal(user: User | None, subject: str) -> Refusal | None:
        """Why this Google account may not use the desk right now, if it may not."""
        assert google is not None
        owner_subject = google.settings.owner_subject
        if not policy.configured:
            return Refusal(503, "admission_not_configured", "Sign-in is closed")
        if user is None and subject == owner_subject:
            return Refusal(
                503, "owner_binding_missing", "The owner account is not bound yet"
            )
        if user is not None and not user.enabled:
            return Refusal(403, "account_disabled", "This account is disabled")
        if user is not None and user.is_legacy_owner and subject != owner_subject:
            return Refusal(403, "not_invited", "This account has not been invited")
        if user is None and policy.mode == "owner_only":
            return Refusal(403, "not_invited", "This account has not been invited")
        if not policy.admits(user):
            return Refusal(403, "awaiting_access", "Awaiting access")
        return None

    def session_user(token: str) -> tuple[Principal | None, Refusal | None]:
        # Every request rechecks the account, so disabling it ends its sessions.
        found = sessions.find(token)
        user = users.get(found.user_id) if found is not None else None
        if found is None or user is None or user.issuer != GOOGLE_ISSUER:
            return None, Refusal(401, "invalid_session", "Sign in again")
        refused = refusal(user, user.subject)
        if refused is not None:
            return None, refused
        return Principal("google", user_id=user.id, session_id=found.id), None

    async def browser_session(request: Request, call_next):  # type: ignore[no-untyped-def]
        token = request.cookies.get(session_cookie)
        signed_out = request.url.path in SIGNED_OUT_PATHS
        if not token:
            if signed_out:
                return await proceed(request, call_next, None)
            return _error(401, "sign_in_required", "Sign in to continue")
        principal, refused = await run_in_threadpool(session_user, token)
        if principal is None and signed_out:
            return await proceed(request, call_next, None)
        if refused is not None:
            return _error(refused.status_code, refused.code, refused.message)
        return await proceed(request, call_next, principal)

    async def bot_call(request: Request, call_next, credential: str):  # type: ignore[no-untyped-def]
        method, path = request.method, request.url.path
        route, path_params = _matched_route(app, request)
        token = bot_tokens.find(credential)
        if token is None or token.revoked_at is not None:
            outcome = "unknown_token" if token is None else "revoked_token"
            if token is not None or not sign_in_required:
                bot_tokens.record_call(token, method, path, route, outcome, 401)
            return _error(401, "invalid_token", "The token is invalid or revoked")
        if not policy.configured:
            bot_tokens.record_call(token, method, path, route, "denied", 503)
            return _error(503, "admission_not_configured", "Sign-in is closed")
        owner = users.get(token.user_id) if token.user_id else None
        if not policy.admits(owner):
            bot_tokens.record_call(token, method, path, route, "disabled_user", 403)
            return _error(403, "account_disabled", "The bot's owner is not admitted")
        if not bot_may_call(token.role, method, route, path_params):
            bot_tokens.record_call(token, method, path, route, "denied", 403)
            return _error(
                403, "bot_token_forbidden", "Bot tokens cannot call this endpoint"
            )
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
            return await bot_call(request, call_next, credential)
        if sign_in_required:
            return await browser_session(request, call_next)
        return await proceed(request, call_next, Principal("local", user_id=owner_id()))

    @app.middleware("http")
    async def authenticate(request: Request, call_next):  # type: ignore[no-untyped-def]
        response = await dispatch(request, call_next)
        response.headers.setdefault("Cache-Control", "private, no-store")
        return response

    def set_cookie(response: Response, name: str, value: str, **options) -> None:  # type: ignore[no-untyped-def]
        response.set_cookie(name, value, secure=secure, httponly=True, **options)

    def clear_cookie(response: Response, name: str, samesite: str) -> None:
        response.delete_cookie(
            name,
            path="/",
            secure=secure,
            httponly=True,
            samesite=samesite,  # type: ignore[arg-type]
        )

    def back_to_dashboard(outcome: str | None = None) -> Response:
        return _to_dashboard(outcome, attempt_cookie, secure)

    def register_sign_in(google: GoogleSignIn) -> None:
        @app.get(START_PATH)
        async def start_sign_in() -> Response:
            return _to_google(google, attempt_cookie, secure)

        @app.get(CALLBACK_PATH)
        async def finish_sign_in(request: Request) -> Response:
            subject, failure = await _returned_subject(google, request, attempt_cookie)
            if subject is None:
                return back_to_dashboard(failure)
            user = users.find(GOOGLE_ISSUER, subject)
            owner = subject == google.settings.owner_subject
            if user is None and not owner and policy.creates_on_first_session:
                user = await run_in_threadpool(users.admit_open, GOOGLE_ISSUER, subject)
            refused = refusal(user, subject)
            if refused is not None:
                return back_to_dashboard(refused.code)
            assert user is not None
            if user.verified_at is None:
                users.mark_verified(user.id)
            previous = request.cookies.get(session_cookie)
            if previous:
                sessions.revoke(previous)
            response = back_to_dashboard()
            set_cookie(
                response,
                session_cookie,
                sessions.create(user.id),
                max_age=int(SESSION_LIFETIME.total_seconds()),
                path="/",
                samesite="strict",
            )
            return response

        @app.post(LOGOUT_PATH)
        async def sign_out(request: Request) -> Response:
            token = request.cookies.get(session_cookie)
            if token:
                sessions.revoke(token)
            response = Response(status_code=204)
            clear_cookie(response, session_cookie, "strict")
            return response

    @app.get(SESSION_PATH)
    async def session(request: Request) -> JSONResponse:
        principal = current_principal(request)
        authenticated = principal is not None and principal.kind in BROWSER_KINDS
        body: dict[str, object] = {
            "login_required": sign_in_required,
            "authenticated": authenticated,
            "provider": "google" if google is not None else None,
        }
        if principal is not None and authenticated:
            body["mode"] = principal.kind
            body["user_id"] = principal.user_id
        response = JSONResponse(body, headers={"Cache-Control": "private, no-store"})
        if RETIRED_SESSION_COOKIE in request.cookies:
            response.delete_cookie(RETIRED_SESSION_COOKIE, path="/")
        return response

    if google is not None:
        register_sign_in(google)

    app.state.sign_in_required = sign_in_required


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


def create_owner_verification_app(users: UserStore, google: GoogleSignIn) -> FastAPI:
    """Sign-in only, for a database waiting at the users revision.

    The ownership upgrade assigns existing desk data to an owner whose Google
    sign-in was seen. This records that sign-in and serves nothing else.
    """
    app = FastAPI(title="Portfolio Dashboard API")
    secure = google.settings.secure
    attempt_cookie = cookie_name(ATTEMPT_COOKIE, secure)
    open_paths = {SESSION_PATH, START_PATH, CALLBACK_PATH}

    @app.middleware("http")
    async def sign_in_only(request: Request, call_next):  # type: ignore[no-untyped-def]
        if request.method != "GET" or request.url.path not in open_paths:
            return _error(
                503,
                "schema_not_ready",
                "The database schema is not at the expected version",
            )
        response = await call_next(request)
        response.headers.setdefault("Cache-Control", "private, no-store")
        return response

    @app.get(SESSION_PATH)
    async def session() -> dict[str, object]:
        return {"login_required": True, "authenticated": False, "provider": "google"}

    @app.get(START_PATH)
    async def start_sign_in() -> Response:
        return _to_google(google, attempt_cookie, secure)

    def outcome(subject: str) -> str:
        if subject != google.settings.owner_subject:
            return "not_invited"
        owner = users.legacy_owner()
        if owner is None:
            return "owner_binding_missing"
        if (owner.issuer, owner.subject) != (GOOGLE_ISSUER, subject):
            return "not_invited"
        if not owner.enabled:
            return "account_disabled"
        users.mark_verified(owner.id)
        return "owner_verified"

    @app.get(CALLBACK_PATH)
    async def finish_sign_in(request: Request) -> Response:
        subject, failure = await _returned_subject(google, request, attempt_cookie)
        if subject is not None:
            failure = await run_in_threadpool(outcome, subject)
        return _to_dashboard(failure, attempt_cookie, secure)

    return app
