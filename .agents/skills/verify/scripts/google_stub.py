#!/usr/bin/env python3
"""Loopback stand-in for Google's OpenID Connect endpoints (--google-sign-in runs).

Usage: google_stub.py PORT CLIENT_ID CLIENT_SECRET REDIRECT_URI OWNER_SUBJECT
Serves /authorize (an account chooser), /token and /jwks. It signs ID tokens
with a key made at startup, so nothing it issues is valid anywhere else.
"""

import base64
import hashlib
import html
import json
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

port = int(sys.argv[1])
client_id, client_secret, redirect_uri, owner_subject = sys.argv[2:6]
issuer = f"http://127.0.0.1:{port}"
OTHER_SUBJECT = "200000000000000000002"
ACCOUNTS = {"owner": owner_subject, "other": OTHER_SUBJECT}

key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
jwk = {
    **json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key())),
    "kid": "stub-key",
    "alg": "RS256",
    "use": "sig",
}
codes: dict[str, dict] = {}
lock = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass

    def reply(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def json(self, status: int, body: dict) -> None:
        self.reply(status, json.dumps(body).encode(), "application/json")

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        query = {name: values[0] for name, values in parse_qs(url.query).items()}
        if url.path == "/jwks":
            return self.json(200, {"keys": [jwk]})
        if url.path != "/authorize":
            return self.json(404, {"error": "not_found"})
        if (
            query.get("client_id") != client_id
            or query.get("redirect_uri") != redirect_uri
            or query.get("response_type") != "code"
            or query.get("code_challenge_method") != "S256"
            or not all(query.get(name) for name in ("state", "nonce", "code_challenge"))
        ):
            return self.json(400, {"error": "invalid_request"})
        account = query.get("account")
        if account not in ACCOUNTS:
            links = "".join(
                '<p><a href="/authorize?'
                + html.escape(urlencode({**query, "account": name}))
                + f'">Continue as stub {name} account</a></p>'
                for name in ACCOUNTS
            )
            page = (
                "<!doctype html><title>Stub Google</title>"
                f"<h1>Stub Google sign-in</h1>{links}"
            )
            return self.reply(200, page.encode(), "text/html; charset=utf-8")
        code = secrets.token_urlsafe(24)
        with lock:
            codes[code] = {
                "subject": ACCOUNTS[account],
                "nonce": query["nonce"],
                "challenge": query["code_challenge"],
            }
        target = f"{redirect_uri}?{urlencode({'code': code, 'state': query['state']})}"
        self.send_response(302)
        self.send_header("Location", target)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        form = {
            name: values[0]
            for name, values in parse_qs(self.rfile.read(length).decode()).items()
        }
        if self.path != "/token":
            return self.json(404, {"error": "not_found"})
        with lock:
            grant = codes.pop(form.get("code", ""), None)
        challenge = (
            base64.urlsafe_b64encode(
                hashlib.sha256(form.get("code_verifier", "").encode()).digest()
            )
            .rstrip(b"=")
            .decode()
        )
        if (
            grant is None
            or form.get("grant_type") != "authorization_code"
            or form.get("client_id") != client_id
            or form.get("client_secret") != client_secret
            or form.get("redirect_uri") != redirect_uri
            or challenge != grant["challenge"]
        ):
            return self.json(400, {"error": "invalid_grant"})
        now = int(time.time())
        token = jwt.encode(
            {
                "iss": issuer,
                "aud": client_id,
                "azp": client_id,
                "sub": grant["subject"],
                "nonce": grant["nonce"],
                "iat": now,
                "exp": now + 300,
            },
            key,
            algorithm="RS256",
            headers={"kid": "stub-key"},
        )
        self.json(200, {"id_token": token, "token_type": "Bearer", "expires_in": 300})


ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
