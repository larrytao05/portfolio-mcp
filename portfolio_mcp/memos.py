import json
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)
from sqlalchemy import select

from portfolio_mcp.bot_tokens import ROLES, BotRole, BotToken
from portfolio_mcp.schema import ResearchThesisRecord
from portfolio_mcp.tenancy import ScopedDatabase

Regime = Literal["risk_on", "neutral", "defensive"]
MAX_BODY_BYTES = 256_000
_BLOCKED_CATEGORIES = {"Cc", "Cf", "Co", "Cs", "Cn"}


def _plain_text(value: str) -> str:
    for char in value:
        if char in "\n\t":
            continue
        if unicodedata.category(char) in _BLOCKED_CATEGORIES:
            raise ValueError("Text must not contain control or format characters")
    if not value.strip():
        raise ValueError("Text must not be blank")
    return value


def _source_url(value: str) -> str:
    _plain_text(value)
    if not value.startswith(("https://", "http://")) or any(
        char.isspace() for char in value
    ):
        raise ValueError("Sources must be http(s) URLs")
    try:
        host = urlsplit(value).hostname
    except ValueError:
        host = None
    if not host:
        raise ValueError("Sources must be http(s) URLs")
    return value


ShortText = Annotated[
    str, Field(min_length=1, max_length=500), AfterValidator(_plain_text)
]
Summary = Annotated[
    str, Field(min_length=1, max_length=4000), AfterValidator(_plain_text)
]
LongText = Annotated[
    str, Field(min_length=1, max_length=20000), AfterValidator(_plain_text)
]
Source = Annotated[str, Field(max_length=500), AfterValidator(_source_url)]
Sources = Annotated[list[Source], Field(max_length=20)]
Confidence = Annotated[float, Field(ge=0, le=1)]
Score = Annotated[float, Field(ge=-1, le=1)]
Symbol = Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9]{0,9}([.-][A-Z0-9]{1,5})?$")]


class _Memo(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class _DatedMemo(_Memo):
    as_of: Annotated[date, Field(strict=False)]

    @model_validator(mode="before")
    @classmethod
    def _as_of_is_an_iso_date(cls, data: Any) -> Any:
        if isinstance(data, dict):
            as_of = data.get("as_of")
            if not isinstance(as_of, str) or len(as_of) != 10:
                raise ValueError("as_of must be a YYYY-MM-DD date")
        return data


class MacroMemo(_DatedMemo):
    regime: Regime
    confidence: Confidence
    summary: Summary
    sources: Sources = []


class Thesis(_Memo):
    symbol: Symbol
    score: Score
    earnings_flag: bool
    confidence: Confidence
    thesis: Summary
    bull_catalysts: Annotated[list[ShortText], Field(max_length=10)] = []
    bear_catalysts: Annotated[list[ShortText], Field(max_length=10)] = []
    invalidation: ShortText | None = None
    sources: Sources = []


class ResearchMemo(_DatedMemo):
    theses: Annotated[list[Thesis], Field(min_length=1, max_length=60)]

    @model_validator(mode="after")
    def _one_thesis_per_symbol(self) -> "ResearchMemo":
        symbols = [thesis.symbol for thesis in self.theses]
        if len(set(symbols)) != len(symbols):
            raise ValueError("Each symbol may appear once per memo")
        return self


class PostTradeReviewMemo(_DatedMemo):
    memo: LongText
    sources: Sources = []


MEMO_MODELS: dict[str, type[_DatedMemo]] = {
    "macro": MacroMemo,
    "research": ResearchMemo,
    "post_trade_review": PostTradeReviewMemo,
}


class MemoError(Exception):
    def __init__(self, errors: list[dict[str, str]]) -> None:
        super().__init__("Memo failed schema validation")
        self.errors = errors


@dataclass(frozen=True)
class SymbolScore:
    symbol: str
    score: Decimal
    earnings_flag: bool
    as_of: date


def _decimal(value: float) -> Decimal:
    return Decimal(str(int(value) if value.is_integer() else value))


def _to_dict(record: ResearchThesisRecord) -> dict[str, object]:
    return {
        "id": record.id,
        "memo_role": record.memo_role,
        "token_id": record.token_id,
        "token_name": record.token_name,
        "as_of": record.as_of.isoformat(),
        "symbol": record.symbol,
        "regime": record.regime,
        "score": str(record.score) if record.score is not None else None,
        "earnings_flag": record.earnings_flag,
        "confidence": (
            str(record.confidence) if record.confidence is not None else None
        ),
        "summary": record.summary,
        "catalysts": (
            json.loads(record.catalysts_json) if record.catalysts_json else None
        ),
        "invalidation_rule": record.invalidation_rule,
        "sources": json.loads(record.sources_json),
        "created_at": record.created_at.isoformat(),
    }


class MemoStore:
    def __init__(self, database: ScopedDatabase) -> None:
        self._db = database

    def parse(self, memo_role: str, payload: object) -> _DatedMemo:
        try:
            memo = MEMO_MODELS[memo_role].model_validate(payload)
        except ValidationError as error:
            raise MemoError(
                [
                    {
                        "field": ".".join(str(part) for part in item["loc"]),
                        "message": item["msg"],
                    }
                    for item in error.errors(include_input=False, include_url=False)
                ]
            ) from None
        if memo.as_of > self._db.now().date() + timedelta(days=1):
            raise MemoError(
                [{"field": "as_of", "message": "as_of must not be in the future"}]
            )
        return memo

    def write(
        self, token: BotToken, memo_role: str, payload: object
    ) -> list[dict[str, object]]:
        if token.role != memo_role:
            raise PermissionError("A bot may write only its own memo type")
        memo = self.parse(memo_role, payload)
        base = {
            "memo_role": memo_role,
            "token_id": token.id,
            "token_name": token.name,
            "as_of": memo.as_of,
            "created_at": self._db.now(),
        }
        if isinstance(memo, MacroMemo):
            records = [
                ResearchThesisRecord(
                    **base,
                    regime=memo.regime,
                    confidence=_decimal(memo.confidence),
                    summary=memo.summary,
                    sources_json=json.dumps(memo.sources),
                )
            ]
        elif isinstance(memo, ResearchMemo):
            records = [
                ResearchThesisRecord(
                    **base,
                    symbol=thesis.symbol,
                    score=_decimal(thesis.score),
                    earnings_flag=thesis.earnings_flag,
                    confidence=_decimal(thesis.confidence),
                    summary=thesis.thesis,
                    catalysts_json=json.dumps(
                        {"bull": thesis.bull_catalysts, "bear": thesis.bear_catalysts}
                    ),
                    invalidation_rule=thesis.invalidation,
                    sources_json=json.dumps(thesis.sources),
                )
                for thesis in memo.theses
            ]
        else:
            assert isinstance(memo, PostTradeReviewMemo)
            records = [
                ResearchThesisRecord(
                    **base, summary=memo.memo, sources_json=json.dumps(memo.sources)
                )
            ]
        with self._db.sessions.begin() as session:
            session.add_all(records)
            session.flush()
            return [_to_dict(record) for record in records]

    def list(
        self,
        memo_role: str | None = None,
        symbol: str | None = None,
        limit: int = 100,
        before_id: int | None = None,
    ) -> list[dict[str, object]]:
        query = select(ResearchThesisRecord)
        if memo_role is not None:
            query = query.where(ResearchThesisRecord.memo_role == memo_role)
        if symbol is not None:
            query = query.where(ResearchThesisRecord.symbol == symbol)
        if before_id is not None:
            query = query.where(ResearchThesisRecord.id < before_id)
        with self._db.sessions() as session:
            records = session.scalars(
                query.order_by(ResearchThesisRecord.id.desc()).limit(limit)
            )
            return [_to_dict(record) for record in records]

    def get(self, memo_id: int) -> dict[str, object] | None:
        with self._db.sessions() as session:
            record = session.get(ResearchThesisRecord, memo_id)
            return _to_dict(record) if record is not None else None

    # Strategy code reads only these typed values, never memo text.
    def latest_regime(self) -> Regime | None:
        with self._db.sessions() as session:
            regime = session.scalar(
                select(ResearchThesisRecord.regime)
                .where(ResearchThesisRecord.memo_role == "macro")
                .order_by(ResearchThesisRecord.id.desc())
                .limit(1)
            )
        if regime is None:
            return None
        if regime not in ("risk_on", "neutral", "defensive"):
            raise ValueError("Stored regime is not a known value")
        return regime

    def latest_scores(self) -> dict[str, SymbolScore]:
        scores: dict[str, SymbolScore] = {}
        with self._db.sessions() as session:
            records = session.scalars(
                select(ResearchThesisRecord)
                .where(ResearchThesisRecord.memo_role == "research")
                .order_by(ResearchThesisRecord.id.desc())
            )
            for record in records:
                if record.symbol is None or record.symbol in scores:
                    continue
                score, flag = record.score, record.earnings_flag
                if score is None or flag is None or not -1 <= score <= 1:
                    raise ValueError("Stored research score is not valid")
                scores[record.symbol] = SymbolScore(
                    record.symbol, score, flag, record.as_of
                )
        return scores


def _error(status_code: int, code: str, message: str, **extra: object) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message, **extra}},
    )


def register_memo_routes(app: FastAPI, store: Callable[[], MemoStore]) -> None:
    @app.post("/api/memos/{memo_role}", status_code=201)
    async def write_memo(memo_role: str, request: Request):
        if memo_role not in ROLES:
            raise HTTPException(status_code=404, detail="Unknown memo type")
        token = getattr(request.state, "bot_token", None)
        if not isinstance(token, BotToken) or token.role != memo_role:
            return _error(
                403,
                "memo_requires_bot_token",
                "Memos are written with the bot token for that memo type",
            )
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > MAX_BODY_BYTES:
                return _error(413, "memo_too_large", "The memo is too large")
        try:
            payload = json.loads(body, parse_constant=_reject_constant)
        except (ValueError, RecursionError):
            return _error(422, "invalid_memo", "The memo is not valid JSON")
        try:
            memos = store().write(token, memo_role, payload)
        except MemoError as error:
            return _error(422, "invalid_memo", str(error), fields=error.errors)
        return {"memos": memos}

    @app.get("/api/memos")
    async def list_memos(
        memo_role: BotRole | None = None,
        symbol: str | None = Query(default=None, max_length=16),
        limit: int = Query(default=100, ge=1, le=500),
        before_id: int | None = Query(default=None, ge=1),
    ) -> dict[str, object]:
        memos = store().list(memo_role, symbol, limit, before_id)
        next_before_id = memos[-1]["id"] if len(memos) == limit else None
        return {"memos": memos, "next_before_id": next_before_id}

    @app.get("/api/memos/{memo_id}")
    async def get_memo(memo_id: int) -> dict[str, object]:
        memo = store().get(memo_id)
        if memo is None:
            raise HTTPException(status_code=404, detail="Memo not found")
        return {"memo": memo}


def _reject_constant(name: str) -> float:
    raise ValueError(f"{name} is not a valid number")
