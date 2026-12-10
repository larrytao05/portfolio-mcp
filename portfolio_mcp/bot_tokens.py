import argparse
import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from starlette.routing import Match

from portfolio_mcp.database import Database
from portfolio_mcp.schema import BotTokenCallRecord, BotTokenRecord

BotRole = Literal["macro", "research", "post_trade_review"]
ROLES: tuple[str, ...] = ("macro", "research", "post_trade_review")
TOKEN_PREFIX = "pmcp_"
MEMO_ROUTE = "/api/memos/{memo_role}"
CRON_ROUTE = "/api/jobs/tick"

ROLE_SCOPES: dict[str, frozenset[str]] = {
    "macro": frozenset({"market:read", "portfolio:read", "memo:write"}),
    "research": frozenset(
        {"market:read", "portfolio:read", "holdings:read", "memo:write"}
    ),
    "post_trade_review": frozenset(
        {
            "market:read",
            "portfolio:read",
            "holdings:read",
            "orders:read",
            "memo:write",
        }
    ),
}

# Bot tokens are default-deny: a route missing here is rejected for every role.
ROUTE_SCOPES: dict[tuple[str, str], str | None] = {
    ("GET", "/api/health"): None,
    ("GET", "/api/instruments/search"): "market:read",
    ("GET", "/api/instruments/{instrument_id}/quote"): "market:read",
    ("GET", "/api/instruments/{instrument_id}/intraday"): "market:read",
    ("GET", "/api/overview"): "portfolio:read",
    ("GET", "/api/overview/history"): "portfolio:read",
    ("GET", "/api/refreshes/latest"): "portfolio:read",
    ("GET", "/api/trading/status"): "holdings:read",
    ("GET", "/api/accounts"): "holdings:read",
    ("GET", "/api/accounts/{account_id}"): "holdings:read",
    ("GET", "/api/accounts/{account_id}/positions"): "holdings:read",
    ("GET", "/api/accounts/{account_id}/daily-values"): "holdings:read",
    ("GET", "/api/activity"): "holdings:read",
    ("GET", "/api/orders"): "orders:read",
    ("GET", "/api/orders/{order_id}"): "orders:read",
    ("GET", "/api/order-audit"): "orders:read",
    ("POST", MEMO_ROUTE): "memo:write",
}


class BotTokenError(Exception):
    pass


@dataclass(frozen=True)
class BotToken:
    id: str
    name: str
    role: str
    created_at: datetime
    revoked_at: datetime | None

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "role": self.role,
            "scopes": sorted(ROLE_SCOPES[self.role]),
            "created_at": self.created_at.isoformat(),
            "revoked_at": self.revoked_at.isoformat() if self.revoked_at else None,
        }


def bot_may_call(
    role: str, method: str, route: str | None, path_params: dict[str, object]
) -> bool:
    if route is None or (method, route) not in ROUTE_SCOPES:
        return False
    scope = ROUTE_SCOPES[(method, route)]
    if scope is not None and scope not in ROLE_SCOPES.get(role, frozenset()):
        return False
    return route != MEMO_ROUTE or path_params.get("memo_role") == role


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _stored(record: BotTokenRecord) -> BotToken:
    return BotToken(
        record.id, record.name, record.role, record.created_at, record.revoked_at
    )


class BotTokenStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    def create(self, name: str, role: str) -> tuple[BotToken, str]:
        if role not in ROLES:
            raise BotTokenError(f"Role must be one of: {', '.join(ROLES)}")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", name):
            raise BotTokenError("Name must be 1-64 letters, digits, '.', '_' or '-'")
        token = TOKEN_PREFIX + secrets.token_urlsafe(32)
        try:
            with self._db.sessions.begin() as session:
                record = BotTokenRecord(
                    id=secrets.token_hex(8),
                    name=name,
                    role=role,
                    token_hash=_hash(token),
                    created_at=self._db.now(),
                    revoked_at=None,
                )
                session.add(record)
                session.flush()
                return _stored(record), token
        except IntegrityError:
            raise BotTokenError(
                f"Bot '{name}' already has an active token; revoke it first"
            ) from None

    def all(self) -> list[BotToken]:
        with self._db.sessions() as session:
            records = session.scalars(
                select(BotTokenRecord).order_by(
                    BotTokenRecord.created_at, BotTokenRecord.id
                )
            )
            return [_stored(record) for record in records]

    def revoke(self, token_id: str) -> BotToken | None:
        with self._db.sessions.begin() as session:
            session.execute(
                update(BotTokenRecord)
                .where(
                    BotTokenRecord.id == token_id, BotTokenRecord.revoked_at.is_(None)
                )
                .values(revoked_at=self._db.now())
            )
            record = session.get(BotTokenRecord, token_id)
            return _stored(record) if record is not None else None

    def find(self, token: str) -> BotToken | None:
        with self._db.sessions() as session:
            record = session.scalar(
                select(BotTokenRecord).where(BotTokenRecord.token_hash == _hash(token))
            )
            return _stored(record) if record is not None else None

    def record_call(
        self,
        token: BotToken | None,
        method: str,
        path: str,
        route: str | None,
        outcome: str,
        status_code: int,
    ) -> None:
        with self._db.sessions.begin() as session:
            session.add(
                BotTokenCallRecord(
                    token_id=token.id if token else None,
                    token_name=token.name if token else None,
                    role=token.role if token else None,
                    method=method[:16],
                    path=path[:512],
                    route=route,
                    outcome=outcome,
                    status_code=status_code,
                    occurred_at=self._db.now(),
                )
            )

    def calls(
        self, limit: int = 100, before_id: int | None = None
    ) -> list[dict[str, object]]:
        query = select(BotTokenCallRecord)
        if before_id is not None:
            query = query.where(BotTokenCallRecord.id < before_id)
        with self._db.sessions() as session:
            records = session.scalars(
                query.order_by(BotTokenCallRecord.id.desc()).limit(limit)
            )
            return [
                {
                    "id": record.id,
                    "token_id": record.token_id,
                    "token_name": record.token_name,
                    "role": record.role,
                    "method": record.method,
                    "path": record.path,
                    "route": record.route,
                    "outcome": record.outcome,
                    "status_code": record.status_code,
                    "occurred_at": record.occurred_at.isoformat(),
                }
                for record in records
            ]


class CreateBotTokenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=64)
    role: BotRole


def _matched_route(app: FastAPI, request: Request) -> tuple[str | None, dict]:
    for route in app.router.routes:
        match, child_scope = route.matches(request.scope)
        if match is Match.FULL:
            return getattr(route, "path", None), child_scope.get("path_params", {})
    return None, {}


def _rejection(status_code: int, code: str, message: str) -> JSONResponse:
    headers = {"WWW-Authenticate": "Bearer"} if status_code == 401 else None
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message}},
        headers=headers,
    )


def install_bot_token_auth(
    app: FastAPI,
    store: BotTokenStore,
    owner_token: str | None,
    owner_login_enforced: bool = False,
    audit_unknown_tokens: bool = True,
    cron_secret: str | None = None,
) -> None:
    @app.middleware("http")
    async def authenticate(request: Request, call_next):
        if request.method == "OPTIONS":
            return await call_next(request)
        scheme, _, credential = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not credential.strip():
            if owner_login_enforced:
                # The owner-login middleware already required a session.
                return await call_next(request)
            if owner_token and request.url.path != "/api/health":
                return _rejection(401, "unauthenticated", "A bearer token is required")
            return await call_next(request)
        credential = credential.strip()
        if owner_token and hmac.compare_digest(
            credential.encode(), owner_token.encode()
        ):
            return await call_next(request)

        method, path = request.method, request.url.path
        # The scheduler's secret opens the tick route only; it takes no input.
        if (
            cron_secret
            and (method, path) == ("GET", CRON_ROUTE)
            and hmac.compare_digest(credential.encode(), cron_secret.encode())
        ):
            return await call_next(request)
        route, path_params = _matched_route(app, request)
        token = store.find(credential)
        if token is None or token.revoked_at is not None:
            outcome = "unknown_token" if token is None else "revoked_token"
            if token is not None or audit_unknown_tokens:
                store.record_call(token, method, path, route, outcome, 401)
            return _rejection(401, "invalid_token", "The token is invalid or revoked")
        if not bot_may_call(token.role, method, route, path_params):
            store.record_call(token, method, path, route, "denied", 403)
            return _rejection(
                403, "bot_token_forbidden", "Bot tokens cannot call this endpoint"
            )
        request.state.bot_token = token
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
        finally:
            store.record_call(token, method, path, route, "allowed", status_code)
        return response


def register_bot_token_routes(app: FastAPI, store: BotTokenStore) -> None:
    @app.get("/api/bot-tokens")
    async def list_bot_tokens() -> dict[str, object]:
        return {"bot_tokens": [token.to_dict() for token in store.all()]}

    @app.post("/api/bot-tokens", status_code=201)
    async def create_bot_token(body: CreateBotTokenRequest) -> dict[str, object]:
        try:
            created, token = store.create(body.name, body.role)
        except BotTokenError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return {"bot_token": created.to_dict(), "token": token}

    @app.post("/api/bot-tokens/{token_id}/revoke")
    async def revoke_bot_token(token_id: str) -> dict[str, object]:
        revoked = store.revoke(token_id)
        if revoked is None:
            raise HTTPException(status_code=404, detail="Bot token not found")
        return {"bot_token": revoked.to_dict()}

    @app.get("/api/bot-token-calls")
    async def list_bot_token_calls(
        limit: int = Query(default=100, ge=1, le=500),
        before_id: int | None = Query(default=None, ge=1),
    ) -> dict[str, object]:
        calls = store.calls(limit, before_id)
        next_before_id = calls[-1]["id"] if len(calls) == limit else None
        return {"calls": calls, "next_before_id": next_before_id}


def main(argv: list[str] | None = None) -> int:
    from portfolio_mcp.bootstrap import create_database_url

    parser = argparse.ArgumentParser(prog="python -m portfolio_mcp.bot_tokens")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create")
    create.add_argument("--name", required=True)
    create.add_argument("--role", required=True, choices=ROLES)
    commands.add_parser("list")
    commands.add_parser("revoke").add_argument("token_id")
    args = parser.parse_args(argv)
    store = BotTokenStore(Database(create_database_url()))
    if args.command == "create":
        try:
            created, token = store.create(args.name, args.role)
        except BotTokenError as error:
            parser.exit(1, f"{error}\n")
        print(f"id: {created.id}\nrole: {created.role}\ntoken (shown once): {token}")
    elif args.command == "list":
        for item in store.all():
            state = "revoked" if item.revoked_at else "active"
            print(f"{item.id}\t{item.name}\t{item.role}\t{state}")
    else:
        if store.revoke(args.token_id) is None:
            parser.exit(1, "Bot token not found\n")
        print(f"revoked {args.token_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
