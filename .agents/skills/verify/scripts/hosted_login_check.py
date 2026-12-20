#!/usr/bin/env python3
"""Prove a hosted deployment is closed without a Google sign-in session.

Usage: hosted_login_check.py https://deployment.example
Read-only and anonymous: signing in is checked in the browser.
"""

import json
import sys
import urllib.error
import urllib.request

CLOSED_PATHS = [
    "/api/health",
    "/api/overview",
    "/api/accounts",
    "/api/connections",
    "/api/orders",
    "/api/trading/status",
]
# Not routed to the API on Vercel; must never serve the schema anonymously.
SCHEMA_PATHS = ["/openapi.json", "/docs", "/api/openapi.json", "/api/docs"]


def call(opener, base, path, body=None, headers=None):
    request = urllib.request.Request(
        base + path,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json", **(headers or {})},
        method="GET" if body is None else "POST",
    )
    try:
        with opener.open(request, timeout=60) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode()


def main() -> int:
    base = sys.argv[1].rstrip("/")
    failures: list[str] = []

    def check(label: str, passed: bool) -> None:
        print(f"{'PASS' if passed else 'FAIL'}  {label}")
        if not passed:
            failures.append(label)

    anonymous = urllib.request.build_opener()
    status, body = call(anonymous, base, "/")
    check("dashboard shell loads", status == 200 and '<div id="root">' in body)
    status, body = call(anonymous, base, "/api/auth/session")
    session = json.loads(body) if status == 200 else {}
    check(
        "session reports login required and signed out",
        session.get("login_required") is True
        and session.get("authenticated") is False
        and session.get("provider") == "google",
    )
    for path in CLOSED_PATHS:
        status, _ = call(anonymous, base, path)
        check(f"anonymous {path} is 401", status == 401)
    for path in SCHEMA_PATHS:
        status, body = call(anonymous, base, path)
        check(
            f"anonymous {path} does not serve the API schema",
            status in {401, 404} and "openapi" not in body.lower(),
        )
    status, _ = call(
        anonymous, base, "/api/health", headers={"Authorization": "Bearer guess"}
    )
    check("bearer guess is 401", status == 401)
    if failures:
        # An open deployment would run the refresh; stop before any write.
        print("BLOCKED  anonymous write (deployment is not closed)")
        return 1
    status, _ = call(anonymous, base, "/api/refresh", body={})
    check("anonymous write is 401", status == 401)
    status, _ = call(anonymous, base, "/api/auth/login", {"password": "guess"})
    check("retired password login opens nothing", status in {401, 404, 405})
    status, _ = call(
        anonymous,
        base,
        "/api/health",
        headers={"Cookie": "portfolio_owner_session=9999999999.forged"},
    )
    check("retired owner cookie is 401", status == 401)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
