"""A stand-in for the Kite Connect API, for tests: same paths, headers and reply shapes, made-up
holdings. It also answers /orders/regular, so the tests can show a connector never reaches it."""
from __future__ import annotations

import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

KEY, SECRET = "testkey", "test-secret-only"
HOLDINGS = [
    {"tradingsymbol": "INFY", "exchange": "NSE", "isin": "INE009A01021", "quantity": 1000, "t1_quantity": 200,
     "average_price": 1420.5, "last_price": 1900.0},
    {"tradingsymbol": "GOLDBEES", "exchange": "NSE", "isin": "INF204KB17I5", "quantity": 1500, "t1_quantity": 0,
     "average_price": 52.0, "last_price": 60.0},
    {"tradingsymbol": "ZERO", "exchange": "NSE", "isin": "INE000000000", "quantity": 0, "t1_quantity": 0,
     "average_price": 1, "last_price": 1},
]
MF = [{"folio": "91234567/89", "fund": "Example Liquid Fund - Direct Plan", "tradingsymbol": "INF000LIQ001",
       "average_price": 3000.0, "last_price": 3100.0, "last_price_date": "2026-12-22", "quantity": 100.5}]


class FakeKiteAPI:
    def __init__(self):
        self.log: list[tuple[str, str]] = []
        self.expired = False
        self.tokens = 0
        self.token = ""
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _out(self, code, obj):
                b = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def _form(self):
                n = int(self.headers.get("Content-Length") or 0)
                return {k: v[0] for k, v in parse_qs(self.rfile.read(n).decode()).items()}

            def do_POST(self):
                u = urlparse(self.path)
                fake.log.append(("POST", u.path))
                if u.path == "/session/token":
                    f = self._form()
                    want = hashlib.sha256((KEY + f.get("request_token", "") + SECRET).encode()).hexdigest()
                    if f.get("api_key") != KEY or f.get("checksum") != want:
                        return self._out(403, {"status": "error", "error_type": "TokenException", "message": "Invalid checksum"})
                    fake.tokens += 1
                    fake.token, fake.expired = f"kat-{fake.tokens}", False
                    return self._out(200, {"status": "success", "data": {"access_token": fake.token, "user_id": "AB1234"}})
                return self._out(200, {"status": "success", "data": {"order_id": "1"}})      # must never be reached

            def do_DELETE(self):
                fake.log.append(("DELETE", urlparse(self.path).path))
                return self._out(200, {"status": "success", "data": True})

            def do_GET(self):
                u = urlparse(self.path)
                fake.log.append(("GET", u.path))
                if self.headers.get("X-Kite-Version") != "3" or self.headers.get("Authorization") != f"token {KEY}:{fake.token}" or fake.expired:
                    return self._out(403, {"status": "error", "error_type": "TokenException", "message": "Incorrect api_key or access_token."})
                data = {"/portfolio/holdings": HOLDINGS, "/mf/holdings": MF,
                        "/user/margins": {"equity": {"enabled": True, "net": 25000.5}, "commodity": {"enabled": False, "net": 0}}}.get(u.path)
                if data is None:
                    return self._out(404, {"status": "error", "message": "not found"})
                return self._out(200, {"status": "success", "data": data})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.base = f"http://127.0.0.1:{self.httpd.server_port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()
