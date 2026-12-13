#!/usr/bin/env python3
"""demo_site.py -- throwaway signup site for testing the flow engine.

    python3 demo_site.py [port]

GET  /signup  -> form (#email #password #agree #submit)
POST /signup  -> 302 /done?email=...
GET  /done    -> "Welcome <email>"
"""

import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote

FORM = """<!doctype html>
<html><head><meta charset="utf-8"><title>Demo Signup</title>
<style>body{font:15px -apple-system,sans-serif;padding:60px;max-width:520px}
label{display:block;margin:18px 0 6px}input[type=text],input[type=password]{width:100%;padding:9px}
button{margin-top:22px;padding:10px 22px}</style></head>
<body>
  <h1>Create account</h1>
  <form id="signup" method="post" action="/signup">
    <label for="email">Email</label>
    <input id="email" name="email" type="text" autocomplete="off">
    <label for="password">Password</label>
    <input id="password" name="password" type="password">
    <label><input id="agree" name="agree" type="checkbox"> I accept the terms</label>
    <button id="submit" type="submit">Sign up</button>
  </form>
  <p id="err"></p>
</body></html>"""


PORTAL = """<!doctype html>
<html><head><meta charset="utf-8"><title>Demo Portal</title>
<style>body{font:15px -apple-system,sans-serif;padding:60px}</style></head>
<body>
  <h1>Partner portal</h1>
  <label for="note">Your reference</label>
  <input id="note" name="note" type="text">
  <p><a id="go" href="http://127.0.0.1:8731/signup">Continue to signup</a></p>
</body></html>"""


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, code, body, headers=None):
        data = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    mode = "signup"

    def do_GET(self):
        if self.mode == "portal":
            self._send(200, PORTAL)
            return
        if self.path.startswith("/signup"):
            self._send(200, FORM)
        elif self.path.startswith("/done"):
            query = parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
            email = quote((query.get("email") or ["?"])[0])
            self._send(200, "<html><body><h1 id='hdr'>Welcome %s</h1>"
                            "<p>account created</p></body></html>" % email)
        else:
            self._send(200, FORM)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0") or 0)
        body = self.rfile.read(length).decode()
        form = parse_qs(body)
        email = (form.get("email") or [""])[0]
        password = (form.get("password") or [""])[0]
        if not email or "@" not in email or len(password) < 8:
            self._send(400, "<html><body><p id='err'>invalid input</p></body></html>")
            return
        if self.path.startswith("/signup"):
            self.send_response(302)
            self.send_header("Location", "/done?email=%s" % quote(email))
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            self._send(200, json.dumps({"ok": True}))

    def log_message(self, *args):
        pass


def serve(port=8731, mode="signup"):
    Handler.mode = mode
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    return httpd


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8731
    mode = sys.argv[2] if len(sys.argv) > 2 else "signup"
    srv = serve(port, mode)
    print("demo %s: http://127.0.0.1:%d/%s" % (mode, port, "signup" if mode == "signup" else "portal"))
    srv.serve_forever()
