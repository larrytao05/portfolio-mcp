"""Sign in with Google (OpenID Connect, authorization code flow with PKCE)."""

import base64
import hashlib
import os
import re
import secrets
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx
import jwt

GOOGLE_ISSUER = "https://accounts.google.com"
CALLBACK_PATH = "/api/auth/google/callback"
RETIRED_CREDENTIALS = (
    "PORTFOLIO_OWNER_PASSWORD",
    "PORTFOLIO_SESSION_SECRET",
    "PORTFOLIO_OWNER_TOKEN",
    "CLERK_ISSUER",
    "PORTFOLIO_OWNER_CLERK_SUBJECT",
)
JWKS_CACHE_SECONDS = 60 * 60
JWKS_REFRESH_SECONDS = 30
HTTP_TIMEOUT_SECONDS = 5.0
CLOCK_SKEW_SECONDS = 30
_REQUIRED_CLAIMS = ["exp", "iat", "iss", "sub", "aud"]
_SUBJECT = re.compile(r"[A-Za-z0-9._-]{1,255}")
_LOOPBACK = frozenset({"localhost", "127.0.0.1"})


class AuthConfigurationError(Exception):
    pass


class GoogleSignInError(Exception):
    pass


class GoogleUnavailableError(Exception):
    pass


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
class GoogleSettings:
    client_id: str
    client_secret: str
    public_origin: str
    # Only this Google account ID may hold the owner's desk.
    owner_subject: str
    issuer: str = GOOGLE_ISSUER
    authorization_endpoint: str = "https://accounts.google.com/o/oauth2/v2/auth"
    token_endpoint: str = "https://oauth2.googleapis.com/token"
    jwks_url: str = "https://www.googleapis.com/oauth2/v3/certs"

    @property
    def redirect_uri(self) -> str:
        return f"{self.public_origin}{CALLBACK_PATH}"

    @property
    def secure(self) -> bool:
        return self.public_origin.startswith("https://")

    @property
    def accepted_issuers(self) -> tuple[str, ...]:
        if self.issuer == GOOGLE_ISSUER:
            return (GOOGLE_ISSUER, "accounts.google.com")
        return (self.issuer,)

    @classmethod
    def from_environment(
        cls, environment: Mapping[str, str] | None = None
    ) -> "GoogleSettings | None":
        source = os.environ if environment is None else environment
        hosted = bool(source.get("VERCEL"))
        client_id = (source.get("GOOGLE_CLIENT_ID") or "").strip()
        if not client_id and any(source.get(name) for name in RETIRED_CREDENTIALS):
            raise AuthConfigurationError(
                "Password, token and Clerk sign-in are retired; configure Google"
            )
        if not client_id and not hosted:
            return None
        client_secret = (source.get("GOOGLE_CLIENT_SECRET") or "").strip()
        if not client_id or not client_secret:
            raise AuthConfigurationError(
                "GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET are required"
            )
        origin = _origin((source.get("PORTFOLIO_PUBLIC_ORIGIN") or "").strip())
        if origin is None or origin != origin.lower():
            raise AuthConfigurationError(
                "PORTFOLIO_PUBLIC_ORIGIN must be the dashboard's origin"
            )
        loopback = urlsplit(origin).hostname in _LOOPBACK and not hosted
        if not origin.startswith("https://") and not loopback:
            raise AuthConfigurationError("PORTFOLIO_PUBLIC_ORIGIN must use https")
        subject = (source.get("PORTFOLIO_OWNER_GOOGLE_SUBJECT") or "").strip()
        if not _SUBJECT.fullmatch(subject):
            raise AuthConfigurationError(
                "PORTFOLIO_OWNER_GOOGLE_SUBJECT must be a Google account ID"
            )
        settings = cls(client_id, client_secret, origin, subject)
        stub = (source.get("PORTFOLIO_GOOGLE_OIDC_STUB") or "").strip().rstrip("/")
        if not stub:
            return settings
        # A stand-in provider for isolated verification, never for a deployment.
        stub_host = urlsplit(stub).hostname
        if hosted or stub_host not in _LOOPBACK or _origin(stub) != stub:
            raise AuthConfigurationError(
                "PORTFOLIO_GOOGLE_OIDC_STUB is only for loopback verification"
            )
        return cls(
            client_id,
            client_secret,
            origin,
            subject,
            issuer=stub,
            authorization_endpoint=f"{stub}/authorize",
            token_endpoint=f"{stub}/token",
            jwks_url=f"{stub}/jwks",
        )


def fetch_jwks(url: str) -> Mapping[str, Any]:
    response = httpx.get(url, timeout=HTTP_TIMEOUT_SECONDS, follow_redirects=False)
    response.raise_for_status()
    return response.json()


def exchange_code(url: str, form: Mapping[str, str]) -> Mapping[str, Any]:
    response = httpx.post(
        url, data=dict(form), timeout=HTTP_TIMEOUT_SECONDS, follow_redirects=False
    )
    if 400 <= response.status_code < 500:
        raise GoogleSignInError("The sign-in code was refused")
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


@dataclass(frozen=True)
class SignInAttempt:
    state: str
    nonce: str
    code_verifier: str

    @classmethod
    def new(cls) -> "SignInAttempt":
        return cls(
            secrets.token_urlsafe(32),
            secrets.token_urlsafe(32),
            secrets.token_urlsafe(48),
        )

    @classmethod
    def decode(cls, value: str | None) -> "SignInAttempt | None":
        parts = (value or "").split(".")
        if len(parts) != 3 or not all(parts):
            return None
        return cls(*parts)

    def encode(self) -> str:
        return f"{self.state}.{self.nonce}.{self.code_verifier}"


class GoogleSignIn:
    def __init__(
        self,
        settings: GoogleSettings,
        fetch: Callable[[str], Mapping[str, Any]] = fetch_jwks,
        exchange: Callable[[str, Mapping[str, str]], Mapping[str, Any]] = exchange_code,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.settings = settings
        self._fetch = fetch
        self._exchange = exchange
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self._keys: dict[str, jwt.PyJWK] = {}
        self._fetched_at: float | None = None
        self._attempted_at: float | None = None

    def authorization_url(self, attempt: SignInAttempt) -> str:
        challenge = base64.urlsafe_b64encode(
            hashlib.sha256(attempt.code_verifier.encode()).digest()
        ).rstrip(b"=")
        query = {
            "response_type": "code",
            "client_id": self.settings.client_id,
            "redirect_uri": self.settings.redirect_uri,
            "scope": "openid",
            "state": attempt.state,
            "nonce": attempt.nonce,
            "code_challenge": challenge.decode(),
            "code_challenge_method": "S256",
            "prompt": "select_account",
        }
        return f"{self.settings.authorization_endpoint}?{urlencode(query)}"

    def subject(self, code: str, attempt: SignInAttempt) -> str:
        """The Google account ID that just signed in, from a verified ID token."""
        settings = self.settings
        try:
            body = self._exchange(
                settings.token_endpoint,
                {
                    "grant_type": "authorization_code",
                    "code": code,
                    "client_id": settings.client_id,
                    "client_secret": settings.client_secret,
                    "redirect_uri": settings.redirect_uri,
                    "code_verifier": attempt.code_verifier,
                },
            )
        except GoogleSignInError:
            raise
        except Exception as error:
            raise GoogleUnavailableError("Google sign-in is unavailable") from error
        token = body.get("id_token") if isinstance(body, Mapping) else None
        if not isinstance(token, str) or not token:
            raise GoogleSignInError("Google returned no ID token")
        return self.verify(token, attempt.nonce)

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
                    raise GoogleUnavailableError("Signing keys are unavailable")
                return None
            self._attempted_at = now
            try:
                keys = _signing_keys(self._fetch(self.settings.jwks_url))
            except Exception as error:
                if fresh:
                    return None
                raise GoogleUnavailableError("Signing keys are unavailable") from error
            self._keys, self._fetched_at = keys, now
            return keys.get(kid)

    def verify(self, token: str, nonce: str) -> str:
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as error:
            raise GoogleSignInError("Malformed ID token") from error
        kid = header.get("kid")
        if header.get("alg") != "RS256" or not isinstance(kid, str) or not kid:
            raise GoogleSignInError("Unsupported ID token")
        key = self._key(kid)
        if key is None:
            raise GoogleSignInError("Unknown signing key")
        settings = self.settings
        try:
            claims = jwt.decode(
                token,
                key.key,
                algorithms=["RS256"],
                issuer=list(settings.accepted_issuers),
                audience=settings.client_id,
                leeway=CLOCK_SKEW_SECONDS,
                options={"require": _REQUIRED_CLAIMS},
            )
        except jwt.PyJWTError as error:
            raise GoogleSignInError("Invalid ID token") from error
        if isinstance(claims.get("aud"), list):
            raise GoogleSignInError("Ambiguous audience")
        if claims.get("azp", settings.client_id) != settings.client_id:
            raise GoogleSignInError("Unauthorized party")
        token_nonce = claims.get("nonce")
        if not isinstance(token_nonce, str) or not secrets.compare_digest(
            token_nonce.encode(), nonce.encode()
        ):
            raise GoogleSignInError("Sign-in attempt mismatch")
        subject = claims.get("sub")
        if not isinstance(subject, str) or not _SUBJECT.fullmatch(subject):
            raise GoogleSignInError("Invalid account ID")
        return subject
