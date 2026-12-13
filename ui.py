#!/usr/bin/env python3
"""ui.py -- local control panel for chrome_accounts. No terminal needed.

    python3 ui.py            # http://127.0.0.1:8788
    python3 ui.py --port 9000 --no-open

Panels: accounts/proxies, record a session by hand, scan a page for fields,
run a batch, read results with their check columns. All state lives in the
files the CLI uses (accounts.txt, proxies.txt, flows/*.json, out/results.csv),
so the UI and the CLI are two doors into the same room.
"""

import argparse
import csv
import json
import os
import sys
import threading
import time
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from chrome_ctl import assist        # noqa: E402
from chrome_ctl import flow as flow_mod      # noqa: E402
from chrome_ctl import inspect as inspect_mod  # noqa: E402
from chrome_ctl import launcher      # noqa: E402
from chrome_ctl import proxy as proxy_mod    # noqa: E402
from chrome_ctl import runner as runner_mod   # noqa: E402
from chrome_ctl import stealth       # noqa: E402

ROOT = os.path.dirname(os.path.abspath(__file__))


def _data_dir():
    """Where accounts/flows/results live.

    Source tree: next to the code. PyInstaller build: the unpacked temp dir is
    disposable, so data goes to the OS app-data folder. .app bundle: the bundle
    is usually writable, otherwise app-data. CHROME_ACCOUNTS_DATA wins over all.
    """
    forced = os.environ.get("CHROME_ACCOUNTS_DATA")
    if forced:
        os.makedirs(forced, exist_ok=True)
        return forced
    if getattr(sys, "frozen", False):
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~/.local/share")
        target = os.path.join(base, "ChromeAccounts")
        os.makedirs(target, exist_ok=True)
        return target
    if os.access(ROOT, os.W_OK):
        return ROOT
    fallback = os.path.expanduser("~/Library/Application Support/ChromeAccounts")
    os.makedirs(fallback, exist_ok=True)
    return fallback


DATA = _data_dir()
ACCOUNTS = os.path.join(DATA, "accounts.txt")
PROXIES = os.path.join(DATA, "proxies.txt")
FLOWS = os.path.join(DATA, "flows")
OUT = os.path.join(DATA, "out")
RESULTS = os.path.join(OUT, "results.csv")
FIELDS = ["flow", "email", "password", "status", "note", "profile", "proxy", "ts", "elapsed", "checks"]


def ensure_dirs():
    for d in (FLOWS, OUT, os.path.join(OUT, "profiles"), os.path.join(OUT, "shots"),
              os.path.join(OUT, "fail")):
        os.makedirs(d, exist_ok=True)
    for path in (ACCOUNTS, PROXIES):
        if not os.path.exists(path):
            with open(path, "a", encoding="utf-8"):
                pass


def resolve_proxy(proxy_url):
    """-> (chrome --proxy-server value, cleanup callable)"""
    if not proxy_url:
        return None, (lambda: None)
    info = proxy_mod.parse_proxy(proxy_url)
    if info["scheme"].startswith("socks"):
        return proxy_mod.chrome_proxy_arg(proxy_url), (lambda: None)
    if not info["auth_header"]:
        return "http://%s:%d" % (info["host"], info["port"]), (lambda: None)
    fwd = proxy_mod.AuthProxy(proxy_url).start()
    return "http://%s" % fwd.address, fwd.stop


def append_result(row):
    ensure_dirs()
    new = not os.path.exists(RESULTS)
    with open(RESULTS, "a", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=FIELDS)
        if new:
            writer.writeheader()
        writer.writerow({k: row.get(k, "") for k in FIELDS})
        fh.flush()


def read_results(limit=60):
    if not os.path.exists(RESULTS):
        return []
    with open(RESULTS, "r", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    return rows[-limit:]


class Controller(object):
    def __init__(self):
        self.lock = threading.RLock()
        self.mode = "idle"
        self.phase = ""
        self.account = ""
        self.index = 0
        self.total = 0
        self.counts = {"ok": 0, "skip": 0, "fail": 0}
        self.log_lines = deque(maxlen=400)
        self._event = threading.Event()
        self._cmd = None
        self.stop_flag = threading.Event()
        self.thread = None
        self.browser = None
        self.page = None
        self.scan_url = ""
        self.scan_report = None
        self.flow_out = None
        self.runner = None

    # -- plumbing --------------------------------------------------------
    def log(self, msg):
        line = "%s  %s" % (time.strftime("%H:%M:%S"), msg)
        with self.lock:
            self.log_lines.append(line)

    def _set(self, **kw):
        with self.lock:
            for k, v in kw.items():
                setattr(self, k, v)

    def snapshot(self):
        with self.lock:
            return {
                "mode": self.mode,
                "phase": self.phase,
                "account": self.account,
                "index": self.index,
                "total": self.total,
                "counts": dict(self.counts),
                "log": list(self.log_lines)[-120:],
                "browser_open": self.browser is not None,
                "scan_url": self.scan_url,
                "results": read_results(),
                "flows": list_flows(),
                "accounts": count_accounts(),
                "proxies": count_lines(PROXIES),
            }

    # -- accounts / proxies ---------------------------------------------
    def save_text(self, path, text):
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        self.log("saved %s (%d lines)" % (os.path.basename(path), len(text.splitlines())))

    # -- manual recording ------------------------------------------------
    def start_manual(self, opts):
        if self.thread and self.thread.is_alive():
            raise RuntimeError("a session is already running")
        accounts = runner_mod.load_accounts(ACCOUNTS)
        if not accounts:
            raise RuntimeError("accounts.txt is empty")
        limit = opts.get("limit")
        if limit:
            accounts = accounts[: int(limit)]
        proxies = runner_mod.load_proxies(PROXIES)
        self.stop_flag.clear()
        self.counts = {"ok": 0, "skip": 0, "fail": 0}
        self.thread = threading.Thread(target=self._manual_loop,
                                       args=(accounts, proxies, opts), daemon=True)
        self.thread.start()
        return True

    def _manual_loop(self, accounts, proxies, opts):
        self._set(mode="manual", total=len(accounts))
        flow_out = opts.get("record")
        try:
            for idx, account in enumerate(accounts):
                if self.stop_flag.is_set():
                    break
                email = account["email"]
                password = account.get("password") or flow_mod._generate("password")
                self._set(account=email, index=idx + 1, phase="launching")
                self.log("launching profile for %s" % email)
                profile_dir = os.path.join(OUT, "profiles", runner_mod._safe(email))
                proxy_url = proxies[idx % len(proxies)] if proxies else None
                chrome_proxy, cleanup = resolve_proxy(proxy_url)
                cfg = stealth_mod_cfg(email)
                browser = launcher.ChromeBrowser(
                    profile_dir=profile_dir, headless=False, proxy=chrome_proxy,
                    window=(1366, 900), start_url=opts.get("url") or "about:blank")
                try:
                    browser.start()
                except Exception as exc:
                    self.log("launch failed: %s" % exc)
                    self.counts["fail"] += 1
                    cleanup()
                    continue
                self._set(browser=browser)
                status, note = "fail", "aborted"
                try:
                    page = browser.new_page(
                        url="about:blank", stealth_cfg=cfg,
                        timezone=cfg.get("timezone") or None, locale="en-US",
                        user_agent=stealth.user_agent(cfg, 158))
                    self._set(page=page)
                    if flow_out:
                        assist.install(page)
                    if opts.get("url"):
                        page.goto(opts["url"], timeout=60)
                    if opts.get("email_sel"):
                        try:
                            page.fill(opts["email_sel"], email)
                        except Exception as exc:
                            self.log("prefill email failed: %s" % exc)
                    if opts.get("pass_sel") and password:
                        try:
                            page.fill(opts["pass_sel"], password)
                        except Exception as exc:
                            self.log("prefill password failed: %s" % exc)

                    self._set(phase="waiting")
                    self.log("window ready -- [Done] saves, [Skip] moves on")
                    self._cmd = None
                    while not self._cmd and not self.stop_flag.is_set():
                        self._event.wait(0.3)
                        self._event.clear()
                    cmd = self._cmd or "stop"
                    self._cmd = None

                    if cmd == "stop":
                        note = "stopped by operator"
                    elif cmd == "skip":
                        status, note = "skip", "skipped by operator"
                        self.counts["skip"] += 1
                    else:
                        status, note = "ok", "manual" + (" + recorded" if flow_out else "")
                        self.counts["ok"] += 1
                        if flow_out:
                            self._record(flow_out, email, password)
                            flow_out = None  # only the first account is recorded
                except Exception as exc:
                    note = str(exc)[:300]
                    self.counts["fail"] += 1
                    self.log("session error: %s" % exc)
                finally:
                    append_result({"email": email, "password": password, "status": status,
                                   "note": note, "profile": profile_dir,
                                   "proxy": proxy_url or "",
                                   "ts": time.strftime("%Y-%m-%dT%H:%M:%S")})
                    cleanup()
                    browser.stop()
                    self._set(browser=None, page=None)
                self.log("%s %s -> %s" % (status.upper(), email, note))
                if cmd == "stop" or self.stop_flag.is_set():
                    break
        finally:
            self._set(mode="idle", phase="", account="")

    def _record(self, flow_out, email, password):
        """Write the recorded session as a page-split flow (manifest + per page)."""
        try:
            actions = assist.drain(self.page)
            steps = assist.actions_to_steps(actions, variables={"email": email,
                                                                "password": password})
            if not steps:
                self.log("recording empty: nothing to replay, no flow written")
                return
            info = assist.write_page_session(
                FLOWS, flow_out, steps,
                meta={"_recorded_from": email})
            self.log("recorded %d actions -> flows/%s" % (len(actions), info["name"]))
            for page in info["pages"]:
                self.log("  page %d  %-45s  %d steps  -> %s"
                         % (page["page"], (page["url"] or "")[:45],
                            page["steps"], page["flow"]))
        except Exception as exc:
            self.log("record failed: %s" % exc)

    # -- scan ------------------------------------------------------------
    def start_scan(self, url):
        self.close_scan()
        cfg = stealth_mod_cfg("scan")
        browser = launcher.ChromeBrowser(profile_dir=os.path.join(OUT, "profiles", "_scan"),
                                         headless=False, window=(1366, 900))
        browser.start()
        page = browser.new_page(url="about:blank", stealth_cfg=cfg,
                                timezone=cfg.get("timezone") or None, locale="en-US",
                                user_agent=stealth.user_agent(cfg, 158))
        if url:
            page.goto(url, timeout=60)
        self._set(browser=browser, page=page, scan_url=url or page.safe_url(), mode="scan",
                  phase="waiting")
        self.log("scan window open: %s" % (url or "about:blank"))
        return True

    def scan_now(self):
        if not self.page:
            raise RuntimeError("no scan window; start one first")
        report = inspect_mod.scan(self.page)
        self.scan_report = report
        self.scan_url = report.get("url") or self.scan_url
        self.log("scanned %s: %d fields, captcha=%s"
                 % (self.scan_url, len(report.get("fields", [])),
                    (report.get("captcha") or {}).get("kind")))
        return report

    def draft_from_scan(self, name):
        if not self.scan_report:
            raise RuntimeError("scan a page first")
        flow = inspect_mod.draft_flow(self.scan_report, self.scan_url)
        path = os.path.join(FLOWS, name if name.endswith(".json") else name + ".json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(flow, fh, indent=2, ensure_ascii=False)
        self.log("draft flow -> flows/%s (%d todo)" % (os.path.basename(path), len(flow["_todo"])))
        return {"name": os.path.basename(path), "todo": flow["_todo"],
                "steps": len(flow["steps"])}

    def close_scan(self):
        if self.mode == "scan" and self.browser:
            try:
                self.browser.stop()
            except Exception:
                pass
            self._set(browser=None, page=None, mode="idle", phase="")

    # -- batch -----------------------------------------------------------
    def start_run(self, opts):
        if self.thread and self.thread.is_alive():
            raise RuntimeError("something is already running")
        flows = opts.get("flows") or []
        if not flows:
            raise RuntimeError("pick at least one flow")
        paths = [os.path.join(FLOWS, f if f.endswith(".json") else f + ".json") for f in flows]
        accounts = runner_mod.load_accounts(ACCOUNTS)
        if not accounts:
            raise RuntimeError("accounts.txt is empty")
        proxies = runner_mod.load_proxies(PROXIES)
        self.counts = {"ok": 0, "skip": 0, "fail": 0}
        self._set(mode="run", total=len(accounts) * len(paths), index=0, account="",
                  phase="running")
        self.stop_flag.clear()
        self.thread = threading.Thread(target=self._run_loop,
                                       args=(paths, accounts, proxies, opts), daemon=True)
        self.thread.start()
        return True

    def _run_loop(self, paths, accounts, proxies, opts):
        try:
            self.runner = runner_mod.Runner(
                flow_path=paths, accounts=accounts, proxies=proxies, out_dir=OUT,
                workers=int(opts.get("workers", 2)), headless=bool(opts.get("headless", True)),
                logger=self.log, on_result=self._on_result,
                captcha_key=opts.get("captcha_key") or None)
            summary = self.runner.run(force=bool(opts.get("force")))
            self.counts["ok"] = summary.get("ok", 0)
            self.counts["fail"] = summary.get("fail", 0)
            self.log("batch done: ok=%s check=%s fail=%s"
                     % (summary.get("ok"), summary.get("check"), summary.get("fail")))
        except Exception as exc:
            self.log("batch error: %s" % exc)
        finally:
            self.runner = None
            self._set(mode="idle", phase="")

    def _on_result(self, result):
        with self.lock:
            self.index += 1
            self.account = result["email"]

    # -- commands --------------------------------------------------------
    def advance(self):
        self._cmd = "advance"
        self._event.set()

    def skip(self):
        self._cmd = "skip"
        self._event.set()

    def stop(self):
        self.stop_flag.set()
        self._cmd = "stop"
        self._event.set()
        if self.runner:
            self.runner.stop_flag.set()
        self.log("stop requested")


def stealth_mod_cfg(seed):
    return stealth.profile_config(seed.replace("@", "_").replace(".", "_"))


def list_flows():
    out = []
    if not os.path.isdir(FLOWS):
        return out
    for name in sorted(os.listdir(FLOWS)):
        if not name.endswith(".json"):
            continue
        path = os.path.join(FLOWS, name)
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            out.append({"name": name, "steps": len(data.get("steps", [])),
                        "todo": len(data.get("_todo", [])),
                        "pages": len(data.get("pages", [])) if data.get("kind") == "pages" else 0,
                        "url": (data.get("_source_url") or data.get("_recorded_from") or ""),
                        "mtime": time.strftime("%m-%d %H:%M", time.localtime(os.path.getmtime(path)))})
        except Exception:
            out.append({"name": name, "steps": 0, "todo": 0, "url": "unreadable", "mtime": ""})
    return out


def count_accounts():
    return len(runner_mod.load_accounts(ACCOUNTS)) if os.path.exists(ACCOUNTS) else 0


def count_lines(path):
    if not os.path.exists(path):
        return 0
    with open(path, "r", encoding="utf-8") as fh:
        return len([l for l in fh if l.strip() and not l.startswith("#")])


CONTROLLER = Controller()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    def _body(self):
        length = int(self.headers.get("Content-Length", "0") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            return json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            return {}

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        if path in ("/", "/index.html"):
            with open(os.path.join(ROOT, "ui.html"), "rb") as fh:
                self._send(200, fh.read(), "text/html; charset=utf-8")
            return
        if path == "/api/state":
            self._json(CONTROLLER.snapshot())
            return
        if path == "/api/accounts":
            text = ""
            if os.path.exists(ACCOUNTS):
                with open(ACCOUNTS, "r", encoding="utf-8") as fh:
                    text = fh.read()
            self._json({"text": text})
            return
        if path == "/api/proxies":
            text = ""
            if os.path.exists(PROXIES):
                with open(PROXIES, "r", encoding="utf-8") as fh:
                    text = fh.read()
            self._json({"text": text})
            return
        if path == "/api/flow":
            name = (query.get("name") or [""])[0]
            safe = os.path.basename(name)
            file_path = os.path.join(FLOWS, safe)
            if not os.path.exists(file_path):
                self._json({"error": "not found"}, 404)
                return
            with open(file_path, "r", encoding="utf-8") as fh:
                self._json({"name": safe, "content": fh.read()})
            return
        if path == "/api/shots":
            name = (query.get("name") or [""])[0]
            safe = os.path.basename(name)
            for base in (os.path.join(OUT, "shots"), os.path.join(OUT, "fail")):
                file_path = os.path.join(base, safe)
                if os.path.exists(file_path):
                    with open(file_path, "rb") as fh:
                        self._send(200, fh.read(), "image/png")
                    return
            self._json({"error": "not found"}, 404)
            return
        self._json({"error": "no route"}, 404)

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        body = self._body()
        try:
            if path == "/api/accounts":
                CONTROLLER.save_text(ACCOUNTS, body.get("text", ""))
                self._json({"ok": True, "count": count_accounts()})
                return
            if path == "/api/proxies":
                CONTROLLER.save_text(PROXIES, body.get("text", ""))
                self._json({"ok": True, "count": count_lines(PROXIES)})
                return
            if path == "/api/flow":
                name = os.path.basename(body.get("name", "flow.json"))
                raw = body.get("content", "")
                json.loads(raw)  # validate before writing
                with open(os.path.join(FLOWS, name), "w", encoding="utf-8") as fh:
                    fh.write(raw)
                self._json({"ok": True})
                return
            if path == "/api/manual/start":
                CONTROLLER.start_manual(body)
                self._json({"ok": True})
                return
            if path == "/api/manual/advance":
                CONTROLLER.advance()
                self._json({"ok": True})
                return
            if path == "/api/manual/skip":
                CONTROLLER.skip()
                self._json({"ok": True})
                return
            if path == "/api/stop":
                CONTROLLER.stop()
                self._json({"ok": True})
                return
            if path == "/api/scan/start":
                CONTROLLER.start_scan(body.get("url", ""))
                self._json({"ok": True})
                return
            if path == "/api/scan/scan":
                self._json({"ok": True, "report": CONTROLLER.scan_now(),
                            "summary": inspect_mod.summarize(CONTROLLER.scan_report)})
                return
            if path == "/api/scan/draft":
                self._json({"ok": True, "result": CONTROLLER.draft_from_scan(body.get("name", "draft"))})
                return
            if path == "/api/scan/close":
                CONTROLLER.close_scan()
                self._json({"ok": True})
                return
            if path == "/api/run/start":
                CONTROLLER.start_run(body)
                self._json({"ok": True})
                return
        except Exception as exc:
            self._json({"error": str(exc)}, 400)
            return
        self._json({"error": "no route"}, 404)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="ui.py", description="local control panel")
    parser.add_argument("--port", type=int, default=8788)
    parser.add_argument("--no-open", action="store_true")
    args = parser.parse_args(argv)
    ensure_dirs()
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    srv.daemon_threads = True
    url = "http://127.0.0.1:%d" % args.port
    print("control panel: %s" % url)
    if not args.no_open:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        CONTROLLER.stop()
        srv.server_close()
    return 0


def _run_with_crash_log():
    """A packaged app has no terminal: put tracebacks somewhere readable."""
    try:
        return main()
    except SystemExit:
        raise
    except BaseException:
        import traceback
        path = os.path.join(DATA, "ui-crash.log")
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("\n=== %s ===\n" % time.strftime("%Y-%m-%d %H:%M:%S"))
            fh.write(traceback.format_exc())
        raise


if __name__ == "__main__":
    sys.exit(_run_with_crash_log())
