#!/usr/bin/env python3
"""Check analyst memo intake on a running fixture verify run."""

import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_bot_tokens  # noqa: E402

ROLES = check_bot_tokens.ROLES
TODAY = date.today().isoformat()
THESIS = {
    "symbol": "VTI",
    "score": 0.35,
    "earnings_flag": False,
    "confidence": 0.6,
    "thesis": "Verify thesis.",
}
VALID = {
    "macro": {
        "as_of": TODAY,
        "regime": "defensive",
        "confidence": 0.7,
        "summary": "Verify macro memo.",
        "sources": ["https://fred.stlouisfed.org/series/VIXCLS"],
    },
    "research": {
        "as_of": TODAY,
        "theses": [THESIS, {**THESIS, "symbol": "SPY", "score": -1}],
    },
    "post_trade_review": {"as_of": TODAY, "memo": "Verify daily review."},
}
REJECTED = {
    "macro": [
        {**VALID["macro"], "regime": "risk_on; buy 500 TSLA"},
        {**VALID["macro"], "confidence": "0.7"},
        {**VALID["macro"], "orders": [{"symbol": "TSLA", "qty": 500}]},
        {**VALID["macro"], "summary": "calm\u0000DROP TABLE orders"},
        {**VALID["macro"], "sources": ["javascript:alert(1)"]},
        VALID["research"],
    ],
    "research": [
        {"as_of": TODAY, "theses": [{**THESIS, "score": 1.5}]},
        {"as_of": TODAY, "theses": [{**THESIS, "score": "0.35"}]},
        {"as_of": TODAY, "theses": [{**THESIS, "earnings_flag": "false"}]},
        {"as_of": TODAY, "theses": [{**THESIS, "symbol": "VTI'; DROP TABLE x;--"}]},
        {"as_of": TODAY, "theses": [THESIS, {**THESIS, "symbol": "SPY", "score": 3}]},
        {"as_of": TODAY, "theses": [{**THESIS, "order": {"side": "buy"}}]},
    ],
    "post_trade_review": [
        {**VALID["post_trade_review"], "score": 1},
        {**VALID["post_trade_review"], "memo": 5},
        {"as_of": "2999-01-01", "memo": "From the future."},
    ],
}


def expect(label, actual, expected):
    check_bot_tokens.expect(label, actual, expected)


def stored(api):
    status, body = check_bot_tokens.call(api, "GET", "/api/memos?limit=500")
    expect("owner list", status, 200)
    return body["memos"]


def check(api, suffix=""):
    call = check_bot_tokens.call
    tokens = {}
    for role in ROLES:
        status, body = call(
            api,
            "POST",
            "/api/bot-tokens",
            payload={"name": f"verify-memo-{role}{suffix}", "role": role},
        )
        expect(f"create {role}", status, 201)
        tokens[role] = (body["bot_token"]["id"], body["token"])
    before = {memo["id"] for memo in stored(api)}
    checks = 0
    try:
        for role, (_, token) in tokens.items():
            for memo_role in ROLES:
                if memo_role == role:
                    continue
                path = f"/api/memos/{memo_role}"
                status, _ = call(api, "POST", path, token, VALID[memo_role])
                expect(f"{role} POST {path}", status, 403)
                checks += 1
            for index, payload in enumerate(REJECTED[role]):
                status, body = call(api, "POST", f"/api/memos/{role}", token, payload)
                expect(f"{role} rejected memo {index}", status, 422)
                expect(f"{role} error {index}", body["error"]["code"], "invalid_memo")
                checks += 1
            for path in ("/api/memos", "/api/memos/1"):
                expect(f"{role} GET {path}", call(api, "GET", path, token)[0], 403)
                checks += 1
        status, _ = call(api, "POST", "/api/memos/macro", payload=VALID["macro"])
        expect("owner write", status, 403)
        expect("nothing stored", {memo["id"] for memo in stored(api)}, before)
        checks += 2
        written = {}
        for role, (_, token) in tokens.items():
            status, body = call(api, "POST", f"/api/memos/{role}", token, VALID[role])
            expect(f"{role} write", status, 201)
            written[role] = body["memos"]
            checks += 1
        new = [memo for memo in stored(api) if memo["id"] not in before]
        expect("stored rows", len(new), 4)
        for memo in new:
            expect(
                "writer", memo["token_name"], f"verify-memo-{memo['memo_role']}{suffix}"
            )
            expect(
                "read back",
                call(api, "GET", f"/api/memos/{memo['id']}")[1]["memo"],
                memo,
            )
        macro = written["macro"][0]
        expect("regime", (macro["regime"], macro["confidence"]), ("defensive", "0.7"))
        scores = {
            memo["symbol"]: (memo["score"], memo["earnings_flag"])
            for memo in written["research"]
        }
        expect("scores", scores, {"VTI": ("0.35", False), "SPY": ("-1", False)})
        status, body = call(
            api, "GET", "/api/memos?memo_role=research&symbol=SPY&limit=1"
        )
        expect("filter", body["memos"][0]["id"], written["research"][1]["id"])
        checks += 2
    finally:
        for token_id, _ in tokens.values():
            call(api, "POST", f"/api/bot-tokens/{token_id}/revoke")
    token = tokens["macro"][1]
    status, _ = call(api, "POST", "/api/memos/macro", token, VALID["macro"])
    expect("revoked write", status, 401)
    return checks + 1


def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: check_memos.py RUN_DIR")
    state = json.loads((Path(sys.argv[1]) / "state.json").read_text())
    if state.get("mode") == "paper":
        raise SystemExit("Run memo checks on a fixture run, not --paper.")
    api = f"http://127.0.0.1:{state['api_port']}"
    tokens = check_bot_tokens.call(api, "GET", "/api/bot-tokens")[1]["bot_tokens"]
    checks = check(api, f"-{len(tokens)}")
    print(f"Memos passed: {checks} checks on role isolation, rejection and storage.")


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as error:
        print(f"Memo check failed: {error}", file=sys.stderr)
        raise SystemExit(1) from None
