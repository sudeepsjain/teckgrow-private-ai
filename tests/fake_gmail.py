"""A stand-in for Google's sign-in and the Gmail API, for tests: same paths and reply shapes,
made-up mail. It also answers paths a Gmail source must never use (send, delete, modify), so
the tests can show they're never reached. Every request is logged."""
from __future__ import annotations

import base64
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

SCOPE = "https://www.googleapis.com/auth/gmail.readonly"


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


class FakeGoogle:
    def __init__(self, cas_pdf: bytes):
        self.log: list[tuple[str, str, dict]] = []
        self.revoked: list[str] = []
        self.refresh_ok = True
        self.attachments = {"a-cas": cas_pdf, "a-note": b"not a statement", "a-phish": cas_pdf}
        # newest first, as Gmail lists them
        self.messages = {
            "m-phish": {"from": "CAMS <statements@camsonline.com.evil.example>", "subject": "Consolidated Account Statement",
                        "date": 1767225600000, "parts": [("cas_2026-12.pdf", "a-phish")]},
            "m-cams": {"from": "CAMS Mailback <donotreply@camsonline.com>", "subject": "Consolidated Account Statement - Nov 2026",
                       "date": 1764547200000, "parts": [("cas_2026-11.pdf", "a-cas"), ("readme.txt", "a-note")]},
        }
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

            def do_POST(self):
                u = urlparse(self.path)
                form = parse_qs(self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode())
                f = {k: v[0] for k, v in form.items()}
                fake.log.append(("POST", u.path, f))
                if u.path == "/token":
                    if f.get("grant_type") == "authorization_code":
                        if f.get("code") != "good-code" or not f.get("code_verifier"):
                            return self._out(400, {"error": "invalid_grant"})
                        return self._out(200, {"access_token": "at-1", "refresh_token": "rt-1", "expires_in": 3599,
                                               "scope": SCOPE, "token_type": "Bearer"})
                    if f.get("grant_type") == "refresh_token":
                        if not fake.refresh_ok:
                            return self._out(400, {"error": "invalid_grant", "error_description": "Token has been expired or revoked."})
                        return self._out(200, {"access_token": "at-2", "expires_in": 3599, "scope": SCOPE})
                if u.path == "/revoke":
                    fake.revoked.append(f.get("token", ""))
                    return self._out(200, {})
                return self._out(200, {"sent": True})            # send, modify, delete: must never be reached

            def do_GET(self):
                u = urlparse(self.path)
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                fake.log.append(("GET", u.path, q))
                if not (self.headers.get("Authorization") or "").startswith("Bearer at-"):
                    return self._out(401, {"error": {"message": "unauthenticated"}})
                base = "/gmail/v1/users/me"
                if u.path == base + "/profile":
                    return self._out(200, {"emailAddress": "test.user@example.com"})
                if u.path == base + "/messages":
                    ids = list(fake.messages)[: int(q.get("maxResults") or 100)]
                    return self._out(200, {"messages": [{"id": i, "threadId": i} for i in ids]})
                if m := re.fullmatch(base + r"/messages/([\w-]+)/attachments/([\w-]+)", u.path):
                    return self._out(200, {"data": b64(fake.attachments[m.group(2)]), "size": len(fake.attachments[m.group(2)])})
                if m := re.fullmatch(base + r"/messages/([\w-]+)", u.path):
                    msg = fake.messages[m.group(1)]
                    parts = [{"mimeType": "text/plain", "filename": "", "body": {"size": 10, "data": b64(b"Dear investor")}}]
                    parts += [{"mimeType": "application/octet-stream", "filename": n,
                               "body": {"attachmentId": aid, "size": len(fake.attachments[aid])}} for n, aid in msg["parts"]]
                    return self._out(200, {"id": m.group(1), "internalDate": str(msg["date"]), "payload": {
                        "mimeType": "multipart/mixed", "headers": [{"name": "From", "value": msg["from"]},
                                                                   {"name": "Subject", "value": msg["subject"]}],
                        "parts": parts}})
                return self._out(404, {"error": {"message": "not found"}})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.base = f"http://127.0.0.1:{self.httpd.server_port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()
