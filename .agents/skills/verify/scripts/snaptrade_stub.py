#!/usr/bin/env python3
"""Loopback stand-in for SnapTrade's API (--snaptrade-setup runs).

Usage: snaptrade_stub.py PORT
Accepts only the fictional client ID below and reports no brokerage logins, so
nothing here touches SnapTrade or a real brokerage.
"""

import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

CLIENT_ID = "VERIFY-FICTIONAL-CLIENT"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_GET(self):
        url = urlsplit(self.path)
        known = parse_qs(url.query).get("clientId") == [CLIENT_ID]
        if not known or not self.headers.get("Signature"):
            return self.reply(401, {"detail": "Unknown client"})
        if url.path == "/authorizations":
            return self.reply(200, [])
        self.reply(404, {"detail": "Not part of the stub"})

    def reply(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
