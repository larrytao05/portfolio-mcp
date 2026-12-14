#!/usr/bin/env python3
"""Loopback proxy for --simulated-clerk runs.

Routes `Bearer sim:<user>:<session>` to that user's isolated fixture API,
strips the token, logs every call, and can delay one user's responses.
"""

import http.client
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

OPEN_PATHS = {"/api/health", "/api/auth/session", "/api/auth/login", "/api/auth/logout"}
HOP = {"connection", "keep-alive", "transfer-encoding", "host", "authorization"}

port, log_path = int(sys.argv[1]), Path(sys.argv[2])
backends = {"sim_user_a": int(sys.argv[3]), "sim_user_b": int(sys.argv[4])}
delays: list[dict] = []
lock = threading.Lock()


def take_delay(user: str, path: str) -> dict:
    with lock:
        for rule in delays:
            if rule["user"] == user and path.startswith(rule["path_prefix"]):
                rule["count"] -= 1
                if rule["count"] <= 0:
                    delays.remove(rule)
                return rule
    return {}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args) -> None:
        pass

    def reply(self, status: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def record(self, **entry) -> None:
        entry = {"t": round(time.time(), 3), **entry}
        with lock, log_path.open("a") as log:
            log.write(json.dumps(entry) + "\n")

    def handle_any(self) -> None:
        path = self.path.split("?", 1)[0]
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if path == "/__sim/delay" and self.command == "POST":
            rule = json.loads(body)
            rule.setdefault("count", 1)
            with lock:
                delays.append(rule)
            self.record(control="delay", **rule)
            return self.reply(200, {"ok": True})
        header = self.headers.get("Authorization", "")
        user, session = "none", None
        if header.startswith("Bearer sim:"):
            _, user, session = header.removeprefix("Bearer ").split(":", 2)
        if user == "none" and header:
            user = "invalid"
        if user not in backends and not (user == "none" and path in OPEN_PATHS):
            code = "invalid_session" if user == "invalid" else "owner_login_required"
            self.record(user=user, method=self.command, path=self.path, status=401)
            return self.reply(401, {"error": {"code": code, "message": "Sign in"}})
        backend = backends.get(user, backends["sim_user_a"])
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP}
        connection = http.client.HTTPConnection("127.0.0.1", backend, timeout=120)
        connection.request(self.command, self.path, body or None, headers)
        response = connection.getresponse()
        data = response.read()
        rule = take_delay(user, path)
        delay = float(rule.get("seconds", 0))
        time.sleep(delay)
        if "error" in rule:
            status = int(rule.get("status", 401))
            self.record(
                user=user,
                session=session,
                method=self.command,
                path=self.path,
                status=status,
                delayed=delay,
                injected=rule["error"],
            )
            error = {"code": rule["error"], "message": "Injected"}
            return self.reply(status, {"error": error})
        self.record(
            user=user,
            session=session,
            method=self.command,
            path=self.path,
            status=response.status,
            delayed=delay,
        )
        self.send_response(response.status)
        for key, value in response.getheaders():
            if key.lower() not in HOP | {"content-length"}:
                self.send_header(key, value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = handle_any


ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
