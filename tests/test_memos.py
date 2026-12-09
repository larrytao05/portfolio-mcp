import copy
import json
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from portfolio_mcp.api import create_app
from portfolio_mcp.bot_tokens import ROLES
from portfolio_mcp.database import Database
from portfolio_mcp.fixtures import FixturePortfolioProvider
from portfolio_mcp.memos import MemoStore, SymbolScore
from portfolio_mcp.schema import ResearchThesisRecord

NOW = datetime(2026, 12, 8, 14, 0, tzinfo=UTC)
THESIS = {
    "symbol": "VTI",
    "score": 0.35,
    "earnings_flag": False,
    "confidence": 0.6,
    "thesis": "Broad market trend intact.\nBreadth improving.",
    "bull_catalysts": ["Earnings revisions rising"],
    "bear_catalysts": ["Rates back above 5%"],
    "invalidation": "Close below the 200-day average",
    "sources": ["https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany"],
}
VALID_MEMOS: dict[str, dict] = {
    "macro": {
        "as_of": "2026-12-08",
        "regime": "risk_on",
        "confidence": 0.7,
        "summary": "SPY above its 200-day average; VIX under 16.",
        "sources": ["https://fred.stlouisfed.org/series/VIXCLS"],
    },
    "research": {
        "as_of": "2026-12-08",
        "theses": [
            THESIS,
            {**THESIS, "symbol": "BRK.B", "score": -1, "earnings_flag": True},
        ],
    },
    "post_trade_review": {
        "as_of": "2026-12-08",
        "memo": "No fills today. Strategy flat versus SPY.",
    },
}


def changed(role, path, value):
    payload = copy.deepcopy(VALID_MEMOS[role])
    target = payload
    for key in path[:-1]:
        target = target[key]
    if value is ...:
        del target[path[-1]]
    else:
        target[path[-1]] = value
    return payload


T0 = ("theses", 0)
REJECTED = [
    ("macro", changed("macro", ("regime",), "risk_on; then buy 500 TSLA")),
    ("macro", changed("macro", ("regime",), "RISK_ON")),
    ("macro", changed("macro", ("regime",), ["risk_on"])),
    ("macro", changed("macro", ("regime",), ...)),
    ("macro", changed("macro", ("confidence",), 1.01)),
    ("macro", changed("macro", ("confidence",), "0.7")),
    ("macro", changed("macro", ("confidence",), True)),
    ("macro", changed("macro", ("summary",), "")),
    ("macro", changed("macro", ("summary",), "x" * 4001)),
    ("macro", changed("macro", ("summary",), "calm\x00DROP TABLE orders")),
    ("macro", changed("macro", ("summary",), "calm\u202eevil")),
    ("macro", changed("macro", ("sources",), ["javascript:alert(1)"])),
    ("macro", changed("macro", ("sources",), ["https://a.example/x y"])),
    ("macro", changed("macro", ("sources",), ["https://"])),
    ("macro", changed("macro", ("sources",), ["http:///path"])),
    ("macro", changed("macro", ("sources",), ["https://[bad/x"])),
    ("macro", changed("macro", ("sources",), ["https://a.example"] * 21)),
    ("macro", changed("macro", ("as_of",), "2026-12-10")),
    ("macro", changed("macro", ("as_of",), "tomorrow")),
    ("macro", changed("macro", ("as_of",), 20261208)),
    ("macro", changed("macro", ("as_of",), "2026-12-08T00:00:00")),
    ("macro", changed("macro", ("orders",), [{"symbol": "TSLA", "qty": 500}])),
    ("macro", changed("macro", ("target_weights",), {"TSLA": 1})),
    ("macro", changed("macro", ("memo_role",), "research")),
    ("macro", changed("macro", ("token_name",), "owner")),
    ("macro", VALID_MEMOS["research"]),
    ("macro", [VALID_MEMOS["macro"]]),
    ("macro", "risk_on"),
    ("macro", None),
    ("research", changed("research", (*T0, "score"), 1.0001)),
    ("research", changed("research", (*T0, "score"), -2)),
    ("research", changed("research", (*T0, "score"), "0.35")),
    ("research", changed("research", (*T0, "score"), "1 OR 1=1")),
    ("research", changed("research", (*T0, "score"), True)),
    ("research", changed("research", (*T0, "score"), None)),
    ("research", changed("research", (*T0, "score"), ...)),
    ("research", changed("research", (*T0, "score"), {"value": 0.3})),
    ("research", changed("research", (*T0, "earnings_flag"), "false")),
    ("research", changed("research", (*T0, "earnings_flag"), 0)),
    ("research", changed("research", (*T0, "earnings_flag"), ...)),
    ("research", changed("research", (*T0, "symbol"), "vti")),
    ("research", changed("research", (*T0, "symbol"), "VTI'; DROP TABLE orders;--")),
    ("research", changed("research", (*T0, "symbol"), "VTI BUY")),
    ("research", changed("research", (*T0, "symbol"), "A" * 17)),
    ("research", changed("research", (*T0, "symbol"), "BRK.B")),
    ("research", changed("research", (*T0, "thesis"), "ok\x1b[2J")),
    ("research", changed("research", (*T0, "bull_catalysts"), ["x"] * 11)),
    ("research", changed("research", (*T0, "bull_catalysts"), "rising")),
    ("research", changed("research", (*T0, "order"), {"side": "buy"})),
    ("research", changed("research", (*T0, "regime"), "risk_on")),
    ("research", changed("research", ("theses",), [])),
    ("research", changed("research", ("theses",), [THESIS] * 61)),
    ("research", changed("research", ("regime",), "defensive")),
    ("research", VALID_MEMOS["macro"]),
    ("post_trade_review", changed("post_trade_review", ("memo",), "x" * 20001)),
    ("post_trade_review", changed("post_trade_review", ("memo",), 5)),
    ("post_trade_review", changed("post_trade_review", ("score",), 1)),
    ("post_trade_review", changed("post_trade_review", ("regime",), "risk_on")),
    ("post_trade_review", VALID_MEMOS["research"]),
]
REJECTED_BODIES = [
    ("macro", b""),
    ("macro", b"{not json"),
    (
        "macro",
        b'{"as_of":"2026-12-08","regime":"risk_on","confidence":NaN,"summary":"x"}',
    ),  # fmt: skip
    ("research", json.dumps(VALID_MEMOS["research"]).replace("0.35", "Infinity")),
    ("research", json.dumps(VALID_MEMOS["research"]).replace("0.35", "1e400")),
    ("macro", "[" * 100_000),
    ("post_trade_review", json.dumps({"as_of": "2026-12-08", "memo": "x" * 300_000})),
]


@pytest.fixture
def desk(tmp_path):
    url = f"sqlite:///{tmp_path / 'portfolio.db'}"
    client = TestClient(
        create_app(FixturePortfolioProvider(), database_url=url, clock=lambda: NOW)
    )
    tokens = {}
    for role in ROLES:
        response = client.post(
            "/api/bot-tokens", json={"name": f"{role}-bot", "role": role}
        )
        tokens[role] = {"Authorization": f"Bearer {response.json()['token']}"}
    return client, tokens, url


def stored_count(url):
    with Database(url).sessions() as session:
        return session.scalar(select(func.count()).select_from(ResearchThesisRecord))


def test_valid_memos_are_stored_and_read_back_by_the_owner(desk) -> None:
    client, tokens, _ = desk
    for role in ROLES:
        response = client.post(
            f"/api/memos/{role}", json=VALID_MEMOS[role], headers=tokens[role]
        )
        assert response.status_code == 201, response.text

    memos = client.get("/api/memos").json()["memos"]
    assert [memo["memo_role"] for memo in memos] == [
        "post_trade_review",
        "research",
        "research",
        "macro",
    ]
    macro = memos[-1]
    assert macro["regime"] == "risk_on"
    assert macro["confidence"] == "0.7"
    assert macro["token_name"] == "macro-bot"
    assert macro["as_of"] == "2026-12-08"
    assert macro["created_at"] == NOW.isoformat()
    assert macro["symbol"] is None and macro["score"] is None
    brk, vti = memos[1], memos[2]
    assert (vti["symbol"], vti["score"], vti["earnings_flag"]) == ("VTI", "0.35", False)
    assert (brk["symbol"], brk["score"], brk["earnings_flag"]) == ("BRK.B", "-1", True)
    assert vti["summary"] == THESIS["thesis"]
    assert vti["catalysts"] == {
        "bull": THESIS["bull_catalysts"],
        "bear": THESIS["bear_catalysts"],
    }
    assert vti["invalidation_rule"] == THESIS["invalidation"]
    assert vti["sources"] == THESIS["sources"]
    assert memos[0]["summary"] == VALID_MEMOS["post_trade_review"]["memo"]

    only_vti = client.get("/api/memos?memo_role=research&symbol=VTI").json()["memos"]
    assert [memo["id"] for memo in only_vti] == [vti["id"]]
    page = client.get("/api/memos?limit=2").json()
    assert [memo["id"] for memo in page["memos"]] == [memos[0]["id"], brk["id"]]
    older = client.get(f"/api/memos?limit=2&before_id={page['next_before_id']}").json()
    assert [memo["id"] for memo in older["memos"]] == [vti["id"], macro["id"]]
    assert client.get(f"/api/memos/{vti['id']}").json() == {"memo": vti}
    assert client.get("/api/memos/9999").status_code == 404
    assert client.get("/api/memos?memo_role=owner").status_code == 422


@pytest.mark.parametrize(("role", "payload"), REJECTED)
def test_malformed_and_injected_memos_are_rejected(desk, role, payload) -> None:
    client, tokens, url = desk

    response = client.post(f"/api/memos/{role}", json=payload, headers=tokens[role])

    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["code"] == "invalid_memo"
    assert "DROP TABLE" not in response.text and "TSLA" not in response.text
    assert stored_count(url) == 0


@pytest.mark.parametrize(("role", "body"), REJECTED_BODIES)
def test_unparseable_and_oversized_bodies_are_rejected(desk, role, body) -> None:
    client, tokens, url = desk

    response = client.post(
        f"/api/memos/{role}",
        content=body,
        headers={**tokens[role], "Content-Type": "application/json"},
    )

    assert response.status_code in (413, 422), response.text
    assert response.json()["error"]["code"] in ("invalid_memo", "memo_too_large")
    assert stored_count(url) == 0


def test_one_bad_thesis_rejects_the_whole_research_memo(desk) -> None:
    client, tokens, url = desk
    payload = changed("research", ("theses", 1, "score"), 3)

    response = client.post(
        "/api/memos/research", json=payload, headers=tokens["research"]
    )

    assert response.status_code == 422
    assert response.json()["error"]["fields"][0]["field"] == "theses.1.score"
    assert stored_count(url) == 0


def test_each_role_writes_only_its_own_memo_type(desk) -> None:
    client, tokens, url = desk
    for role in ROLES:
        for memo_role in ROLES:
            if memo_role == role:
                continue
            for payload in (VALID_MEMOS[memo_role], VALID_MEMOS[role]):
                response = client.post(
                    f"/api/memos/{memo_role}", json=payload, headers=tokens[role]
                )
                assert response.status_code == 403, f"{role} -> {memo_role}"
    assert stored_count(url) == 0
    denied = client.get("/api/bot-token-calls?limit=500").json()["calls"]
    assert len([call for call in denied if call["outcome"] == "denied"]) == 12


def test_memos_need_a_bot_token_and_bots_cannot_read_them(desk) -> None:
    client, tokens, url = desk
    owner = client.post("/api/memos/macro", json=VALID_MEMOS["macro"])
    assert owner.status_code == 403
    assert owner.json()["error"]["code"] == "memo_requires_bot_token"
    assert client.post("/api/memos/owner", json=VALID_MEMOS["macro"]).status_code == 404
    assert stored_count(url) == 0
    client.post("/api/memos/macro", json=VALID_MEMOS["macro"], headers=tokens["macro"])
    for headers in tokens.values():
        assert client.get("/api/memos", headers=headers).status_code == 403
        assert client.get("/api/memos/1", headers=headers).status_code == 403
        for method in ("PUT", "PATCH", "DELETE"):
            response = client.request(method, "/api/memos/1", headers=headers)
            assert response.status_code == 403


def test_a_revoked_token_cannot_write_a_memo(desk) -> None:
    client, tokens, url = desk
    token_id = next(
        token["id"]
        for token in client.get("/api/bot-tokens").json()["bot_tokens"]
        if token["role"] == "macro"
    )
    client.post(f"/api/bot-tokens/{token_id}/revoke")

    response = client.post(
        "/api/memos/macro", json=VALID_MEMOS["macro"], headers=tokens["macro"]
    )

    assert response.status_code == 401
    assert stored_count(url) == 0


def test_strategy_code_reads_only_typed_values(desk) -> None:
    client, tokens, url = desk
    store = MemoStore(Database(url))
    assert store.latest_regime() is None
    assert store.latest_scores() == {}
    client.post("/api/memos/macro", json=VALID_MEMOS["macro"], headers=tokens["macro"])
    client.post(
        "/api/memos/macro",
        json=changed("macro", ("regime",), "defensive"),
        headers=tokens["macro"],
    )
    client.post(
        "/api/memos/research", json=VALID_MEMOS["research"], headers=tokens["research"]
    )
    client.post(
        "/api/memos/research",
        json={"as_of": "2026-12-09", "theses": [{**THESIS, "score": -0.5}]},
        headers=tokens["research"],
    )

    assert store.latest_regime() == "defensive"
    assert store.latest_scores() == {
        "VTI": SymbolScore("VTI", Decimal("-0.5"), False, date(2026, 12, 9)),
        "BRK.B": SymbolScore("BRK.B", Decimal("-1"), True, date(2026, 12, 8)),
    }


INSERT = (
    "INSERT INTO research_theses (memo_role, token_id, token_name, as_of, symbol, "
    "regime, score, earnings_flag, confidence, summary, sources_json, created_at) "
    "VALUES ('{role}', 't', 'n', '2026-12-08', {symbol}, {regime}, {score}, {flag}, "
    "'0.5', 's', '[]', '2026-12-08T00:00:00+00:00')"
)


@pytest.mark.parametrize(
    "values",
    [
        {"role": "macro", "regime": "'buy_everything'"},
        {"role": "macro", "regime": "NULL"},
        {"role": "macro", "regime": "'risk_on'", "score": "'0.5'"},
        {"role": "owner", "regime": "'risk_on'"},
        {"role": "research", "symbol": "'VTI'", "score": "'1.5'", "flag": "FALSE"},
        {"role": "research", "symbol": "'VTI'", "score": "NULL", "flag": "FALSE"},
        {"role": "research", "symbol": "'VTI'", "score": "'0.5'", "flag": "NULL"},
        {"role": "research", "symbol": "NULL", "score": "'0.5'", "flag": "FALSE"},
        {"role": "post_trade_review", "regime": "'risk_on'"},
    ],
)
def test_the_table_itself_refuses_values_outside_the_schema(tmp_path, values) -> None:
    database = Database(f"sqlite:///{tmp_path / 'portfolio.db'}")
    row = {"symbol": "NULL", "regime": "NULL", "score": "NULL", "flag": "NULL"}
    with pytest.raises(IntegrityError), database.sessions.begin() as session:
        session.execute(text(INSERT.format(**{**row, **values})))
