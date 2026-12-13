"""chrome_ctl.proxy -- local forwarder that injects Proxy-Authorization.

Chrome cannot embed proxy credentials in --proxy-server and will pop a dialog
instead. This listens on loopback, speaks a plain credential-free HTTP proxy
to Chrome, and forwards each connection to the real upstream with
Proxy-Authorization added. One forwarder per profile, so licence/bandwidth is
accounted per browser.
"""

import base64
import select
import socket
import socketserver
import threading
from urllib.parse import unquote, urlsplit


def parse_proxy(url):
    """http://user:pass@host:port -> dict(scheme, host, port, auth_header or None)."""
    if "://" not in url:
        url = "http://" + url
    parts = urlsplit(url)
    scheme = parts.scheme or "http"
    host = parts.hostname
    port = parts.port or (1080 if scheme.startswith("socks") else 8080)
    auth = None
    if parts.username:
        user = unquote(parts.username)
        pwd = unquote(parts.password or "")
        token = base64.b64encode(("%s:%s" % (user, pwd)).encode()).decode()
        auth = "Basic %s" % token
    return {"scheme": scheme, "host": host, "port": port, "auth_header": auth, "raw": url}


def chrome_proxy_arg(url):
    """Return the --proxy-server value Chrome should get for this upstream."""
    info = parse_proxy(url)
    if info["scheme"].startswith("socks"):
        if info["auth_header"]:
            raise ValueError("socks5 proxies with credentials need an http endpoint; "
                             "Chrome cannot pass socks credentials")
        return "socks5://%s:%d" % (info["host"], info["port"])
    return None  # http(s) upstreams always go through the local forwarder


class _Handler(socketserver.BaseRequestHandler):
    upstream = None
    auth_header = None
    timeout = 45.0

    def handle(self):
        client = self.request
        client.settimeout(self.timeout)
        try:
            head = self._read_head(client)
            if not head:
                return
            first = head.split(b"\r\n", 1)[0]
            try:
                method, target, _version = first.decode("latin-1").split(" ", 2)
            except ValueError:
                return

            if method.upper() == "CONNECT":
                self._do_connect(client, target)
            else:
                self._do_plain(client, head, first)
        except Exception:
            pass
        finally:
            try:
                client.close()
            except Exception:
                pass

    @staticmethod
    def _read_head(sock):
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                return None
            buf += chunk
            if len(buf) > 65536:
                return None
        return buf

    def _connect_upstream(self):
        sock = socket.create_connection((self.upstream["host"], self.upstream["port"]),
                                        timeout=self.timeout)
        sock.settimeout(self.timeout)
        return sock

    def _do_connect(self, client, target):
        up = self._connect_upstream()
        try:
            lines = ["CONNECT %s HTTP/1.1" % target,
                     "Host: %s" % target,
                     "Proxy-Connection: keep-alive"]
            if self.auth_header:
                lines.append("Proxy-Authorization: %s" % self.auth_header)
            up.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())

            head = b""
            while b"\r\n\r\n" not in head:
                chunk = up.recv(4096)
                if not chunk:
                    client.sendall(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
                    return
                head += chunk
            status = head.split(b"\r\n", 1)[0]
            code = status.split(b" ")[1][:3] if b" " in status else b"502"
            if code != b"200":
                client.sendall(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
                return
            client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            self._pump(client, up)
        finally:
            try:
                up.close()
            except Exception:
                pass

    def _do_plain(self, client, head, first_line):
        up = self._connect_upstream()
        try:
            headers = head.split(b"\r\n")
            out = [headers[0]]
            for line in headers[1:]:
                if not line:
                    continue
                low = line.lower()
                if low.startswith(b"proxy-authorization:") or low.startswith(b"proxy-connection:"):
                    continue
                out.append(line)
            if self.auth_header:
                out.append(("Proxy-Authorization: %s" % self.auth_header).encode())
            out.append(b"Connection: keep-alive")
            up.sendall(b"\r\n".join(out) + b"\r\n\r\n")
            self._pump(client, up)
        finally:
            try:
                up.close()
            except Exception:
                pass

    @staticmethod
    def _pump(a, b):
        socks = [a, b]
        while True:
            try:
                ready, _, errored = select.select(socks, [], socks, 60)
            except (OSError, ValueError):
                return
            if errored or not ready:
                return
            for s in ready:
                try:
                    data = s.recv(65536)
                except OSError:
                    return
                if not data:
                    return
                other = b if s is a else a
                try:
                    other.sendall(data)
                except OSError:
                    return


class AuthProxy(object):
    """Local no-auth HTTP proxy that relays to an authenticated upstream."""

    def __init__(self, proxy_url, verbose=False):
        self.info = parse_proxy(proxy_url)
        if not self.info["auth_header"]:
            raise ValueError("upstream has no credentials; pass it straight to Chrome")
        self.verbose = verbose
        self._server = None
        self._thread = None
        self.host = "127.0.0.1"
        self.port = 0

    def start(self):
        handler = type("BoundHandler", (_Handler,), {
            "upstream": self.info,
            "auth_header": self.info["auth_header"],
        })
        self._server = socketserver.ThreadingTCPServer((self.host, 0), handler)
        self._server.daemon_threads = True
        self._server.allow_reuse_address = True
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever,
                                        kwargs={"poll_interval": 0.2}, daemon=True)
        self._thread.start()
        return self

    @property
    def address(self):
        return "%s:%d" % (self.host, self.port)

    def stop(self):
        if self._server:
            try:
                self._server.shutdown()
                self._server.server_close()
            except Exception:
                pass
        self._server = None

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()
        return False
