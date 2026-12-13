"""chrome_ctl.cdp -- zero-dependency Chrome DevTools Protocol client.

Pure stdlib: RFC6455 client framing over the loopback websocket that Chrome
exposes, plus JSON-RPC dispatch. No pip install, no playwright, no selenium.

Call/event model is synchronous and single-threaded per CDP object: one
connection = one lock = one reader. Event callbacks must not issue new CDP
calls (they run inside the reader); they typically push into a queue.
"""

import base64
import json
import os
import socket
import struct
import threading
import time
import urllib.request


class CDPError(RuntimeError):
    def __init__(self, method, payload):
        self.method = method
        self.payload = payload
        msg = payload.get("message") if isinstance(payload, dict) else str(payload)
        data = payload.get("data") if isinstance(payload, dict) else None
        super(CDPError, self).__init__("%s failed: %s%s" % (method, msg, (" | " + str(data)) if data else ""))


class _Socket(object):
    """Minimal RFC6455 client. Text frames only, masked outgoing, ping/pong."""

    def __init__(self, url, timeout=30.0):
        if not url.startswith("ws://"):
            raise ValueError("expected ws:// loopback url, got %r" % (url,))
        rest = url[len("ws://"):]
        hostport, _, path = rest.partition("/")
        if ":" in hostport:
            host, port = hostport.rsplit(":", 1)
            port = int(port)
        else:
            host, port = hostport, 80
        self._sock = socket.create_connection((host, port), timeout=timeout)
        self._sock.settimeout(timeout)
        self._buf = bytearray()
        self._closed = False
        self._handshake(hostport, path)

    def _handshake(self, hostport, path):
        key = base64.b64encode(os.urandom(16)).decode()
        req = (
            "GET /%s HTTP/1.1\r\n"
            "Host: %s\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            "Sec-WebSocket-Key: %s\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            "\r\n" % (path, hostport, key)
        )
        self._sock.sendall(req.encode())
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise ConnectionError("devtools closed during handshake")
            data += chunk
            if len(data) > 65536:
                raise ConnectionError("devtools handshake header too large")
        head, _, tail = data.partition(b"\r\n\r\n")
        status = head.split(b"\r\n")[0].decode(errors="replace")
        if "101" not in status:
            raise ConnectionError("devtools websocket refused: %s" % status)
        self._buf += tail

    # -- framing ---------------------------------------------------------
    def _recv_exact(self, n, deadline=None):
        while len(self._buf) < n:
            if deadline is not None:
                left = deadline - time.time()
                if left <= 0:
                    raise socket.timeout("cdp read timeout")
                self._sock.settimeout(left)
            chunk = self._sock.recv(262144)
            if not chunk:
                self._closed = True
                raise ConnectionError("devtools socket closed")
            self._buf += chunk
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _send_frame(self, opcode, payload):
        mask = os.urandom(4)
        n = len(payload)
        header = bytearray([0x80 | opcode])
        if n < 126:
            header.append(0x80 | n)
        elif n < 65536:
            header.append(0x80 | 126)
            header += struct.pack(">H", n)
        else:
            header.append(0x80 | 127)
            header += struct.pack(">Q", n)
        header += mask
        if n:
            mixed = bytearray(payload)
            for i in range(n):
                mixed[i] ^= mask[i & 3]
            payload = bytes(mixed)
        self._sock.sendall(bytes(header) + payload)

    def send_text(self, text):
        self._send_frame(0x1, text.encode("utf-8"))

    def recv_text(self, timeout=None):
        deadline = (time.time() + timeout) if timeout else None
        fragments = []
        while True:
            b0, b1 = self._recv_exact(2, deadline)
            fin = b0 & 0x80
            opcode = b0 & 0x0F
            masked = b1 & 0x80
            length = b1 & 0x7F
            if length == 126:
                length = struct.unpack(">H", self._recv_exact(2, deadline))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._recv_exact(8, deadline))[0]
            mask = self._recv_exact(4, deadline) if masked else None
            data = self._recv_exact(length, deadline) if length else b""
            if mask:
                data = bytes(d ^ mask[i & 3] for i, d in enumerate(data))
            if opcode == 0x8:
                self._closed = True
                raise ConnectionError("devtools closed the session")
            if opcode == 0x9:
                self._send_frame(0xA, data)
                continue
            if opcode == 0xA:
                continue
            if opcode == 0x0:
                fragments.append(data)
            else:
                fragments = [data]
            if fin and fragments:
                return b"".join(fragments).decode("utf-8", "replace")

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            self._send_frame(0x8, b"")
        except Exception:
            pass
        try:
            self._sock.close()
        except Exception:
            pass


class CDP(object):
    """One connection to a DevTools websocket, with optional flattened sessions."""

    def __init__(self, ws_url, timeout=30.0):
        self.ws_url = ws_url
        self._ws = _Socket(ws_url, timeout)
        self._id = 0
        self._lock = threading.RLock()
        self._events = []
        self._listeners = {}
        self.timeout = timeout

    # -- rpc -------------------------------------------------------------
    def call(self, method, params=None, session=None, timeout=None):
        with self._lock:
            self._id += 1
            mid = self._id
            msg = {"id": mid, "method": method, "params": params or {}}
            if session:
                msg["sessionId"] = session
            self._ws.send_text(json.dumps(msg))
            deadline = time.time() + (timeout if timeout else self.timeout)
            while True:
                try:
                    raw = self._ws.recv_text(timeout=max(0.001, deadline - time.time()))
                except socket.timeout:
                    raise TimeoutError("cdp timeout after %.1fs: %s" % (
                        (timeout if timeout else self.timeout), method))
                msg = json.loads(raw)
                if msg.get("id") == mid:
                    if "error" in msg:
                        raise CDPError(method, msg["error"])
                    return msg.get("result", {})
                if "method" in msg:
                    self._dispatch(msg)
                # stale reply to a timed-out call: drop it

    def _dispatch(self, msg):
        method = msg.get("method")
        params = msg.get("params", {})
        sid = msg.get("sessionId")
        self._events.append((method, params, sid))
        if len(self._events) > 8192:
            del self._events[:2048]
        for cb in self._listeners.get(method, ()):
            try:
                cb(params, sid)
            except Exception:
                pass

    def on(self, method, cb):
        self._listeners.setdefault(method, []).append(cb)

    def wait_event(self, method, timeout=30.0, predicate=None, session=None):
        deadline = time.time() + timeout
        while True:
            for i, (m, params, sid) in enumerate(self._events):
                if m == method and (session is None or sid == session):
                    if predicate is None or predicate(params):
                        del self._events[i]
                        return params
            left = deadline - time.time()
            if left <= 0:
                raise TimeoutError("wait_event(%s) timed out after %.1fs" % (method, timeout))
            try:
                raw = self._ws.recv_text(timeout=left)
            except socket.timeout:
                raise TimeoutError("wait_event(%s) timed out after %.1fs" % (method, timeout))
            msg = json.loads(raw)
            if "method" in msg:
                self._dispatch(msg)

    # -- targets ---------------------------------------------------------
    def create_target(self, url="about:blank", width=None, height=None):
        params = {"url": url, "background": False}
        if width and height:
            params.update({"width": width, "height": height, "newWindow": True})
        res = self.call("Target.createTarget", params)
        return res["targetId"]

    def attach(self, target_id, flatten=True):
        res = self.call("Target.attachToTarget", {"targetId": target_id, "flatten": flatten})
        return res["sessionId"]

    def close_target(self, target_id):
        try:
            self.call("Target.closeTarget", {"targetId": target_id})
        except Exception:
            pass

    def version(self):
        return self.call("Browser.getVersion")

    def close(self):
        try:
            self._ws.close()
        except Exception:
            pass


def http_json(port, path, method="GET", timeout=5.0):
    url = "http://127.0.0.1:%d%s" % (port, path)
    req = urllib.request.Request(url, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read().decode("utf-8", "replace")
    return json.loads(body) if body.strip() else {}


def http_version(port, timeout=5.0):
    return http_json(port, "/json/version", timeout=timeout)


def browser_ws(port, timeout=10.0):
    return http_version(port, timeout=timeout)["webSocketDebuggerUrl"]
