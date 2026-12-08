#!/usr/bin/env python3
"""Prove a hosted deployment is closed without the owner login.

Usage: hosted_login_check.py https://deployment.example
Reads the owner password from PORTFOLIO_OWNER_PASSWORD when present; never prints
it. Read-only: it signs in, reads health and connections, and signs out. The
password is only sent over HTTPS (or to a loopback address).
"""

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from http.cookiejar import CookieJar

CLOSED_PATHS = [
    "/api/health",
    "/api/overview",
    "/api/accounts",
    "/api/connections",
    "/api/orders",
    "/api/trading/status",
]
LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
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
    check(
        "session reports login required and signed out",
        status == 200
        and json.loads(body) == {"login_required": True, "authenticated": False},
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
        print("BLOCKED  anonymous write and owner sign-in (deployment is not closed)")
        return 1
    status, _ = call(anonymous, base, "/api/refresh", body={})
    check("anonymous write is 401", status == 401)
    status, body = call(anonymous, base, "/api/auth/login", {"password": "wrong"})
    check("wrong password is 401", status == 401)

    password = os.environ.get("PORTFOLIO_OWNER_PASSWORD")
    if not password:
        print("BLOCKED  owner sign-in (PORTFOLIO_OWNER_PASSWORD not provided)")
        return 1 if failures else 2
    target = urllib.parse.urlsplit(base)
    if target.scheme != "https" and target.hostname not in LOOPBACK_HOSTS:
        print("BLOCKED  owner sign-in (refusing to send the password without TLS)")
        return 1
    jar = CookieJar()
    owner = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    status, _ = call(owner, base, "/api/auth/login", {"password": password})
    cookie = next(iter(jar), None)
    check("owner signs in", status == 200 and cookie is not None)
    check(
        "session cookie is Secure and HttpOnly",
        cookie is not None
        and cookie.secure
        and cookie.has_nonstandard_attr("HttpOnly"),
    )
    status, body = call(owner, base, "/api/health")
    check("signed-in health is ok", status == 200 and '"ok"' in body)
    status, body = call(owner, base, "/api/connections")
    check("signed-in connections read works (database up)", status == 200)
    status, _ = call(
        owner,
        base,
        "/api/auth/logout",
        body={},
        headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},
    )
    check("cross-site write is 403", status == 403)
    call(owner, base, "/api/auth/logout", body={})
    status, _ = call(owner, base, "/api/health")
    check("signed-out health is 401", status == 401)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
