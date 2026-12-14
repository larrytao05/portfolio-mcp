#!/usr/bin/env python3
"""Check bot-token scopes, revocation and auditing on a running fixture verify run."""

import json
import sys
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROLES = ("macro", "research", "post_trade_review")
READS = {
    "/api/overview": set(ROLES),
    "/api/instruments/search?q=VTI": set(ROLES),
    "/api/accounts": {"research", "post_trade_review"},
    "/api/activity": {"research", "post_trade_review"},
    "/api/orders": {"post_trade_review"},
    "/api/order-audit": {"post_trade_review"},
}
REJECTED = (
    ("POST", "/api/order-drafts"),
    ("POST", "/api/orders/example/cancel"),
    ("PUT", "/api/trading/settings"),
    ("GET", "/api/trading/settings"),
    ("GET", "/api/connections"),
    ("POST", "/api/refresh"),
    ("POST", "/api/bot-tokens"),
    ("GET", "/api/bot-token-calls"),
    ("POST", "/api/mandates"),
    ("GET", "/api/mandates"),
    ("PUT", "/api/mandates/example"),
    ("POST", "/api/mandates/example/runs"),
    ("GET", "/api/risk/limits"),
    ("PUT", "/api/risk/limits"),
)


def call(api, method, path, token=None, payload=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(payload).encode() if payload is not None else None
    request = Request(f"{api}{path}", data=data, headers=headers, method=method)
    try:
        with urlopen(request, timeout=15) as response:
            return response.status, json.loads(response.read() or b"null")
    except HTTPError as error:
        return error.code, json.loads(error.read() or b"null")


def expect(label, actual, expected):
    if actual != expected:
        raise RuntimeError(f"{label}: expected {expected}, got {actual}")


def check(api, suffix=""):
    tokens = {}
    for role in ROLES:
        status, body = call(
            api,
            "POST",
            "/api/bot-tokens",
            payload={"name": f"verify-{role}{suffix}", "role": role},
        )
        expect(f"create {role}", status, 201)
        tokens[role] = (body["bot_token"]["id"], body["token"])
    checks = 0
    for role, (_, token) in tokens.items():
        for path, allowed in READS.items():
            status, _ = call(api, "GET", path, token)
            expect(f"{role} GET {path}", status, 200 if role in allowed else 403)
            checks += 1
        for method, path in REJECTED:
            status, _ = call(api, method, path, token, {})
            expect(f"{role} {method} {path}", status, 403)
            checks += 1
    token_id, token = tokens["macro"]
    expect("revoke", call(api, "POST", f"/api/bot-tokens/{token_id}/revoke")[0], 200)
    expect("revoked token", call(api, "GET", "/api/overview", token)[0], 401)
    expect("unknown token", call(api, "GET", "/api/overview", "pmcp_unknown")[0], 401)
    checks += 2
    status, body = call(api, "GET", f"/api/bot-token-calls?limit={checks}")
    expect("audit", status, 200)
    # An unknown token has no owner, so its call is not in anyone's audit.
    expect("audited calls", len(body["calls"]), checks - 1)
    outcomes = {entry["outcome"] for entry in body["calls"]}
    expect(
        "audit outcomes",
        outcomes,
        {"allowed", "denied", "revoked_token"},
    )
    if any(secret in json.dumps(body) for _, secret in tokens.values()):
        raise RuntimeError("audit log contains a token value")
    for role, (token_id, _) in tokens.items():
        if role != "macro":
            call(api, "POST", f"/api/bot-tokens/{token_id}/revoke")
    return checks


def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: check_bot_tokens.py RUN_DIR")
    state = json.loads((Path(sys.argv[1]) / "state.json").read_text())
    if state.get("mode") == "paper":
        raise SystemExit("Run bot-token checks on a fixture run, not --paper.")
    api = f"http://127.0.0.1:{state['api_port']}"
    suffix = f"-{len(call(api, 'GET', '/api/bot-tokens')[1]['bot_tokens'])}"
    checks = check(api, suffix)
    print(f"Bot tokens passed: {checks} calls scoped, rejected, revoked and audited.")


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as error:
        print(f"Bot token check failed: {error}", file=sys.stderr)
        raise SystemExit(1) from None
