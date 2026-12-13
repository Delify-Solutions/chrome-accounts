"""chrome_ctl.mailbox -- pull the verification code out of the inbox.

Two drivers:

* ImapMailbox  -- any real mailbox or catch-all domain (IMAP over SSL).
* MailTm       -- disposable api.mail.tm addresses, created on the fly.

Both expose wait_code(); the flow engine only sees that interface, so swapping
provider is one line in the flow file.
"""

import email
import html
import imaplib
import json
import re
import socket
import time
import urllib.request
from email.header import decode_header, make_header

_DEFAULT_CODE = r"(?<!\d)(\d{4,8})(?!\d)"
_DEFAULT_LINK = r"https?://[^\s\"'<>]+"


def _clean_text(raw_bytes):
    msg = email.message_from_bytes(raw_bytes)
    subject = str(make_header(decode_header(msg.get("Subject", "") or "")))
    body = ""
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            if ctype == "text/plain":
                payload = part.get_payload(decode=True) or b""
                body += payload.decode(part.get_content_charset() or "utf-8", "replace")
            elif ctype == "text/html":
                payload = part.get_payload(decode=True) or b""
                body += html.unescape(re.sub(r"<[^>]+>", " ",
                                             payload.decode(part.get_content_charset() or "utf-8", "replace")))
    else:
        payload = msg.get_payload(decode=True) or b""
        text = payload.decode(msg.get_content_charset() or "utf-8", "replace")
        body = html.unescape(re.sub(r"<[^>]+>", " ", text)) if msg.get_content_type() == "text/html" else text
    return subject + "\n" + body


def extract_code(text, pattern=_DEFAULT_CODE):
    if not text:
        return None
    m = re.search(pattern, text)
    return m.group(1) if m else None


def extract_link(text, pattern=_DEFAULT_LINK):
    if not text:
        return None
    m = re.search(pattern, text)
    return m.group(0) if m else None


class MailboxError(RuntimeError):
    pass


class ImapMailbox(object):
    def __init__(self, host, user, password, port=993, folder="INBOX", ssl=True, verbose=False):
        self.host = host
        self.port = port
        self.user = user
        self.password = password
        self.folder = folder
        self.ssl = ssl
        self.verbose = verbose
        self.conn = None
        self._seen_uid = None

    def connect(self):
        cls = imaplib.IMAP4_SSL if self.ssl else imaplib.IMAP4
        self.conn = cls(self.host, self.port)
        self.conn.login(self.user, self.password)
        self.conn.select(self.folder, readonly=True)
        return self

    def close(self):
        try:
            if self.conn:
                self.conn.logout()
        except Exception:
            pass
        self.conn = None

    def _ensure(self):
        if not self.conn:
            self.connect()

    def _search_all(self):
        self._ensure()
        typ, data = self.conn.search(None, "ALL")
        if typ != "OK":
            return []
        return data[0].split()

    def recent_texts(self, limit=10, since_ts=None):
        self._ensure()
        ids = self._search_all()[-limit:]
        out = []
        for uid in reversed(ids):
            typ, data = self.conn.fetch(uid, "(BODY.PEEK[])")
            if typ != "OK" or not data or not isinstance(data[0], tuple):
                continue
            out.append(_clean_text(data[0][1]))
        return out

    def wait_code(self, pattern=_DEFAULT_CODE, timeout=180.0, to_contains=None,
                  from_contains=None, poll=3.0, baseline_count=None):
        self._ensure()
        deadline = time.time() + timeout
        baseline = baseline_count
        if baseline is None:
            baseline = len(self._search_all())
        while time.time() < deadline:
            ids = self._search_all()
            fresh = ids[baseline:] if baseline is not None else ids
            if fresh:
                baseline = len(ids)
                for uid in reversed(fresh[-12:]):
                    typ, data = self.conn.fetch(uid, "(BODY.PEEK[])")
                    if typ != "OK" or not data or not isinstance(data[0], tuple):
                        continue
                    text = _clean_text(data[0][1])
                    if from_contains and from_contains.lower() not in text.lower():
                        continue
                    if to_contains and to_contains.lower() not in text.lower():
                        continue
                    code = extract_code(text, pattern)
                    if code:
                        return code
            time.sleep(poll)
        raise MailboxError("no mail with code within %.0fs for %s" % (timeout, self.user))

    def wait_link(self, pattern=_DEFAULT_LINK, timeout=180.0, contains=None, poll=3.0):
        self._ensure()
        deadline = time.time() + timeout
        baseline = len(self._search_all())
        while time.time() < deadline:
            ids = self._search_all()
            fresh = ids[baseline:]
            if fresh:
                baseline = len(ids)
                for uid in reversed(fresh[-12:]):
                    typ, data = self.conn.fetch(uid, "(BODY.PEEK[])")
                    if typ != "OK" or not data or not isinstance(data[0], tuple):
                        continue
                    text = _clean_text(data[0][1])
                    for link in re.findall(pattern, text):
                        if not contains or contains in link:
                            return link
            time.sleep(poll)
        raise MailboxError("no link within %.0fs for %s" % (timeout, self.user))


class MailTm(object):
    BASE = "https://api.mail.tm"

    def __init__(self, address=None, password=None, verbose=False):
        self.address = address
        self.password = password
        self.verbose = verbose
        self.token = None
        self.account_id = None

    @staticmethod
    def _req(path, method="GET", body=None, token=None, timeout=25):
        url = MailTm.BASE + path
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        req.add_header("Accept", "application/json")
        if token:
            req.add_header("Authorization", "Bearer %s" % token)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
        return json.loads(raw) if raw.strip() else {}

    def domains(self):
        res = self._req("/domains?page=1")
        members = res.get("hydra:member", res if isinstance(res, list) else [])
        return [d["domain"] for d in members if d.get("isActive", True)]

    def create(self, address=None, password=None):
        import random
        import string
        domains = self.domains()
        if not domains:
            raise MailboxError("mail.tm returned no active domains")
        local = "".join(random.choice(string.ascii_lowercase + string.digits) for _ in range(11))
        self.address = address or ("%s@%s" % (local, domains[0]))
        self.password = password or ("".join(random.choice(string.ascii_letters + string.digits)
                                             for _ in range(16)))
        acc = self._req("/accounts", "POST", {"address": self.address, "password": self.password})
        self.account_id = acc.get("id")
        self.login()
        return self

    def login(self):
        res = self._req("/token", "POST", {"address": self.address, "password": self.password})
        self.token = res["token"]
        return self

    def messages(self):
        if not self.token:
            self.login()
        res = self._req("/messages?page=1", token=self.token)
        return res.get("hydra:member", [])

    def message_text(self, msg_id):
        if not self.token:
            self.login()
        msg = self._req("/messages/%s" % msg_id, token=self.token)
        body = []
        for part in msg.get("html", []) + msg.get("text", []):
            body.append(re.sub(r"<[^>]+>", " ", part))
        body.append(msg.get("subject", ""))
        return html.unescape("\n".join(body))

    def wait_code(self, pattern=_DEFAULT_CODE, timeout=180.0, poll=3.0, contains=None):
        deadline = time.time() + timeout
        while time.time() < deadline:
            for m in self.messages():
                text = self.message_text(m["id"])
                if contains and contains.lower() not in text.lower():
                    continue
                code = extract_code(text, pattern)
                if code:
                    return code
            time.sleep(poll)
        raise MailboxError("no mail.tm code within %.0fs for %s" % (timeout, self.address))

    def wait_link(self, pattern=_DEFAULT_LINK, timeout=180.0, contains=None, poll=3.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            for m in self.messages():
                text = self.message_text(m["id"])
                for link in re.findall(pattern, text):
                    if not contains or contains in link:
                        return link
            time.sleep(poll)
        raise MailboxError("no mail.tm link within %.0fs" % timeout)


def from_flow(spec):
    """Build a mailbox from a flow/target config block."""
    if not spec:
        return None
    kind = spec.get("type", "imap")
    if kind == "mailtm":
        box = MailTm(address=spec.get("address"), password=spec.get("password"))
        if spec.get("address") and spec.get("password"):
            box.login()
        else:
            box.create(address=spec.get("address"), password=spec.get("password"))
        return box
    if kind == "imap":
        return ImapMailbox(
            host=spec["host"], user=spec["user"], password=spec["password"],
            port=int(spec.get("port", 993)), folder=spec.get("folder", "INBOX"),
            ssl=bool(spec.get("ssl", True)))
    raise MailboxError("unknown mailbox type: %s" % kind)
