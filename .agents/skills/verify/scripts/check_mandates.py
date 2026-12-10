#!/usr/bin/env python3
"""Check risk limits and mandates on a running fixture verify run."""

import json
import sys
from pathlib import Path

from check_bot_tokens import call, expect

TERMS = {
    "allowed_symbols": ["VTI"],
    "max_position_weight": "0.5",
    "max_daily_notional_usd": "1000",
    "max_daily_orders": 2,
    "max_daily_loss_pct": "3",
    "max_drawdown_pct": "10",
    "market_hours_only": False,
    "enabled": True,
}
RUN = {"run_id": "verify-run", "target_weights": {"VTI": "0.5"}}


def error_code(body):
    return (body or {}).get("error", {}).get("code")


def bot_checks(api, mandate_id, suffix):
    status, body = call(
        api,
        "POST",
        "/api/bot-tokens",
        payload={"name": f"verify-mandates{suffix}", "role": "research"},
    )
    expect("create bot token", status, 201)
    token = body["token"]
    routes = (
        ("GET", "/api/mandates"),
        ("POST", "/api/mandates"),
        ("GET", f"/api/mandates/{mandate_id}"),
        ("PUT", f"/api/mandates/{mandate_id}"),
        ("POST", f"/api/mandates/{mandate_id}/runs"),
        ("GET", "/api/risk/limits"),
        ("PUT", "/api/risk/limits"),
    )
    for method, path in routes:
        expect(f"bot {method} {path}", call(api, method, path, token, {})[0], 403)
    call(api, "POST", f"/api/bot-tokens/{body['bot_token']['id']}/revoke")
    return len(routes)


def check(api, history):
    expect("refresh", call(api, "POST", "/api/refresh", payload={})[0], 200)
    accounts = call(api, "GET", "/api/accounts")[1]["accounts"]
    account_id = accounts[0]["id"]
    existing = call(api, "GET", "/api/mandates")[1]["mandates"]
    suffix = f"-{len(existing)}"
    payload = {"strategy_id": f"verify{suffix}", "account_id": account_id, **TERMS}

    for change in ({"max_position_weight": "1.5"}, {"allowed_symbols": []}):
        status, _ = call(api, "POST", "/api/mandates", payload={**payload, **change})
        expect(f"invalid mandate {change}", status, 422)
    status, body = call(api, "POST", "/api/mandates", payload=payload)
    expect("create mandate", status, 200)
    mandate = body["mandate"]
    expect("mandate environment", mandate["environment"], "fixture")
    expect("duplicate", call(api, "POST", "/api/mandates", payload=payload)[0], 409)
    path = f"/api/mandates/{mandate['id']}"
    status, body = call(api, "PUT", path, payload={**TERMS, "version": 99})
    expect(
        "stale mandate update", (status, error_code(body)), (409, "mandate_conflict")
    )
    status, body = call(
        api, "PUT", path, payload={**TERMS, "max_daily_orders": 1, "version": 1}
    )
    expect("mandate update", (status, body["mandate"]["version"]), (200, 2))

    before = call(api, "GET", "/api/orders")[1]["orders"]
    status, body = call(api, "POST", f"{path}/runs", payload=RUN)
    expect("run", status, 200)
    orders = body["run"]["orders"]
    if not history:
        # No earlier day's value: the daily loss limit cannot be judged.
        expect("first-day run", body["run"]["breaker"], "risk_state_unavailable")
        expect("first-day orders", orders, [])
    elif not orders or any(order["state"] is not None for order in orders):
        raise RuntimeError(f"blocked safeguards did not stop the run: {body['run']}")
    expect("orders unchanged", call(api, "GET", "/api/orders")[1]["orders"], before)

    limits = call(api, "GET", "/api/risk/limits")[1]["limits"]
    update = {
        "max_position_weight": "0.25",
        "max_daily_loss_pct": "2",
        "max_drawdown_pct": "8",
        "version": limits["version"],
    }
    status, body = call(api, "PUT", "/api/risk/limits", payload=update)
    expect(
        "risk limits", (status, body["limits"]["max_position_weight"]), (200, "0.25")
    )
    expect("stale limits", call(api, "PUT", "/api/risk/limits", payload=update)[0], 409)
    status, body = call(
        api, "PUT", "/api/risk/limits", payload={**update, "max_drawdown_pct": "101"}
    )
    expect("invalid limits", status, 422)
    status, body = call(
        api, "PUT", path, payload={**TERMS, "enabled": False, "version": 2}
    )
    expect("disable mandate", (status, body["mandate"]["enabled"]), (200, False))
    status, body = call(api, "POST", f"{path}/runs", payload=RUN)
    expect("disabled run", error_code(body), "mandate_disabled")
    codes = [o["code"] for o in orders] if history else ["risk_state_unavailable"]
    return 13 + bot_checks(api, mandate["id"], suffix), codes


def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: check_mandates.py RUN_DIR")
    state = json.loads((Path(sys.argv[1]) / "state.json").read_text())
    if state.get("mode") != "fixture":
        raise SystemExit("Run mandate checks on a fixture run, not --paper.")
    history = bool(state.get("history_seeded"))
    checks, codes = check(f"http://127.0.0.1:{state['api_port']}", history)
    print(f"Mandates passed: {checks} checks; blocked run refused with {codes}.")
    if not history:
        print("Guard refusal of planned orders not exercised: use start --history.")


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as error:
        print(f"Mandate check failed: {error}", file=sys.stderr)
        raise SystemExit(1) from None
