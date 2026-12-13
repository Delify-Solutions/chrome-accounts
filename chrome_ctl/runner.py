"""chrome_ctl.runner -- batch orchestration: one Chrome profile per account.

Each worker gets its own profile dir, its own fingerprint seed, and its own
proxy (own forwarder when the upstream needs credentials). Results stream to
CSV as they land, so a crash never loses what already worked.
"""

import csv
import json
import os
import queue
import random
import re
import shutil
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import captcha as captcha_mod
from . import flow as flow_mod
from . import launcher
from . import mailbox as mailbox_mod
from . import proxy as proxy_mod
from . import stealth as stealth_mod

_OUT_FIELDS = ["flow", "email", "password", "status", "note", "profile", "proxy",
               "ts", "elapsed", "checks"]


def _safe(text):
    return re.sub(r"[^A-Za-z0-9_.@-]+", "_", text)[:96]


def load_accounts(path):
    """csv `email,password[,extra...]`, or lines `email:password` / `email----password`."""
    accounts = []
    if not path or not os.path.exists(path):
        return accounts
    with open(path, "r", encoding="utf-8") as fh:
        if path.lower().endswith(".csv"):
            for row in csv.reader(fh):
                row = [c.strip() for c in row if c.strip() != ""]
                if not row or row[0].startswith("#"):
                    continue
                if row[0].lower() in ("email", "mail", "username"):
                    continue
                email = row[0]
                password = row[1] if len(row) > 1 else None
                extra = row[2:]
                accounts.append({"email": email, "password": password, "extra": extra})
        else:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if "--" in line:
                    email, _, password = line.partition("----")
                elif "|" in line:
                    email, _, password = line.partition("|")
                elif ":" in line:
                    email, _, password = line.partition(":")
                else:
                    email, password = line, None
                accounts.append({"email": email.strip(), "password": (password or "").strip() or None,
                                 "extra": []})
    return accounts


def load_proxies(path):
    if not path or not os.path.exists(path):
        return []
    out = []
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            out.append(line)
    return out


class Runner(object):
    def __init__(self, flow_path, accounts, proxies=None, out_dir="out", workers=2,
                 headless=False, chrome=None, keep_profiles=True, keep_open=False,
                 captcha_key=None, captcha_provider="anticaptcha", flow_vars=None,
                 verbose=False, mailbox_override=None, logger=None, on_result=None):
        self.flow_paths = list(flow_path) if isinstance(flow_path, (list, tuple)) else [flow_path]
        self.flow_path = self.flow_paths[0]
        self.flow = flow_mod.load(self.flow_path)
        self.accounts = accounts
        self.proxies = proxies or []
        self.out_dir = out_dir
        self.workers = max(1, int(workers))
        self.headless = headless
        self.chrome = chrome
        self.keep_profiles = keep_profiles
        self.keep_open = keep_open
        self.captcha_key = captcha_key or self.flow.get("captcha_key")
        self.captcha_provider = self.flow.get("captcha_provider", captcha_provider)
        self.flow_vars = dict(flow_vars or {})
        self.verbose = verbose
        self.mailbox_override = mailbox_override

        os.makedirs(os.path.join(out_dir, "profiles"), exist_ok=True)
        os.makedirs(os.path.join(out_dir, "shots"), exist_ok=True)
        os.makedirs(os.path.join(out_dir, "fail"), exist_ok=True)
        self.results_path = os.path.join(out_dir, "results.csv")
        self._lock = threading.RLock()  # _append takes it again from run_one
        self.logger = logger
        self.on_result = on_result
        self.stop_flag = threading.Event()
        self._done = self._load_done()

    # -- state -----------------------------------------------------------
    def _load_done(self):
        done = set()
        if os.path.exists(self.results_path):
            try:
                with open(self.results_path, "r", encoding="utf-8") as fh:
                    for row in csv.DictReader(fh):
                        if row.get("status") in ("ok", "created"):
                            done.add("%s|%s" % (row.get("flow") or "", row["email"]))
            except Exception:
                pass
        return done

    def _append(self, row):
        with self._lock:
            new = not os.path.exists(self.results_path)
            with open(self.results_path, "a", newline="", encoding="utf-8") as fh:
                writer = csv.DictWriter(fh, fieldnames=_OUT_FIELDS)
                if new:
                    writer.writeheader()
                writer.writerow(row)
                fh.flush()

    def _say(self, msg):
        with self._lock:
            if self.logger:
                try:
                    self.logger(msg)
                except Exception:
                    pass
            else:
                sys.stderr.write(msg + "\n")
                sys.stderr.flush()

    # -- per-account -----------------------------------------------------
    def _proxy_for(self, index, email):
        if not self.proxies:
            return None
        if self.flow.get("proxy_mode") == "random":
            return random.choice(self.proxies)
        return self.proxies[index % len(self.proxies)]

    def _resolve_proxy(self, proxy_url):
        """-> (chrome --proxy-server value, cleanup callable)"""
        if not proxy_url:
            return None, (lambda: None)
        info = proxy_mod.parse_proxy(proxy_url)
        if info["scheme"].startswith("socks"):
            return proxy_mod.chrome_proxy_arg(proxy_url), (lambda: None)
        if not info["auth_header"]:
            return "http://%s:%d" % (info["host"], info["port"]), (lambda: None)
        fwd = proxy_mod.AuthProxy(proxy_url).start()
        return ("http://%s" % fwd.address), fwd.stop

    def _mailbox_for(self, account):
        if self.mailbox_override:
            return self.mailbox_override
        spec = self.flow.get("mailbox")
        if not spec:
            return None
        spec = dict(spec)
        for key in ("user", "address", "host", "password"):
            if isinstance(spec.get(key), str) and "{{" in spec[key]:
                spec[key] = flow_mod.substitute(spec[key], {"email": account["email"]})
        if spec.get("type") == "imap" and spec.get("user", "").endswith("{{email}}"):
            spec["user"] = account["email"]
        return mailbox_mod.from_flow(spec)

    def run_one(self, index, account):
        email = account["email"]
        password = account.get("password") or flow_mod._generate("password")
        profile_name = _safe(email)
        profile_dir = os.path.join(self.out_dir, "profiles", profile_name)
        proxy_url = self._proxy_for(index, email)
        chrome_proxy, cleanup_proxy = self._resolve_proxy(proxy_url)

        cfg = stealth_mod.profile_config(profile_name, os_family=self.flow.get("os", "mac"),
                                        language=self.flow.get("language", "en-US"))
        tz = cfg.get("timezone") or None
        result = {"flow": os.path.basename(self.flow_path), "email": email, "password": password,
                  "status": "fail", "note": "",
                  "profile": profile_dir, "proxy": proxy_url or "",
                  "ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "checks": "{}"}

        browser = None
        page = None
        started = time.time()
        try:
            browser = launcher.ChromeBrowser(
                profile_dir=profile_dir, chrome=self.chrome, headless=self.headless,
                proxy=chrome_proxy, lang=self.flow.get("language", "en-US"),
                window=tuple(self.flow.get("window", (1280, 860))), verbose=self.verbose)
            browser.start()
            major = 158
            try:
                product = browser.cdp.version().get("product", "")
                hit = re.search(r"/(\d+)\.", product)
                if hit:
                    major = int(hit.group(1))
            except Exception:
                pass
            page = browser.new_page(
                url="about:blank", stealth_cfg=cfg, timezone=tz,
                locale=self.flow.get("language", "en-US"),
                user_agent=stealth_mod.user_agent(cfg, major),
                viewport=tuple(self.flow["window"]) if self.headless else None,
                browser_major=major)

            solver = (captcha_mod.CaptchaSolver(self.captcha_key, self.captcha_provider)
                      if self.captcha_key else None)

            variables = {
                "email": email,
                "password": password,
                "username": email.split("@")[0],
                "index": index,
                "ts": int(time.time()),
            }
            variables.update(self.flow.get("vars", {}))
            variables.update(self.flow_vars)
            for key, value in list(variables.items()):
                if isinstance(value, str) and "{{" in value:
                    variables[key] = flow_mod.substitute(value, variables)

            ctx = flow_mod.Context(
                page, variables=variables, mailbox=self._mailbox_for(account),
                solver=solver, logger=(lambda m: self._say("  [%s] %s" % (email, m))),
                shot_dir=os.path.join(self.out_dir, "shots"))
            ctx.set("email", email)
            ctx.set("password", password)

            steps = self.flow.get("steps", [])
            flow_mod.run_steps(ctx, steps)

            verify = self.flow.get("verify")
            if verify:
                if isinstance(verify, str):
                    ok = bool(page.evaluate(verify))
                else:
                    ok = True
                    for cond in verify.get("js", []):
                        ok = ok and bool(page.evaluate(cond))
                if not ok:
                    result["status"] = "check"
                    result["note"] = "flow finished, verify failed at %s" % page.safe_url()
                else:
                    result["status"] = "ok"
                    result["note"] = "verified"
            else:
                result["status"] = "ok"
                result["note"] = "flow finished (no verify block)"
            result["checks"] = json.dumps(ctx.checks, sort_keys=True)
            failed = [k for k, v in ctx.checks.items() if not v]
            if failed and result["status"] == "ok":
                result["note"] = "%s | failed checks: %s" % (result["note"], ",".join(failed))
            result["elapsed"] = round(time.time() - started, 1)
        except Exception as exc:
            result["status"] = "fail"
            result["note"] = str(exc)[:400]
            if page:
                try:
                    page.screenshot(os.path.join(self.out_dir, "fail", "%s.png" % profile_name))
                except Exception:
                    pass
        finally:
            cleanup_proxy()
            if browser and not self.keep_open:
                browser.stop()
            if browser and self.keep_open:
                self._say("  [%s] browser left open on port %s (profile %s)"
                          % (email, browser.port, profile_dir))

        with self._lock:
            self._append(result)
        if self.on_result:
            try:
                self.on_result(result)
            except Exception:
                pass
        tag = "OK  " if result["status"] == "ok" else ("CHK " if result["status"] == "check" else "FAIL")
        self._say("%s %-40s %-40s %ss" % (tag, email, result["note"][:38],
                                          result.get("elapsed", "?")))
        return result

    # -- batch -----------------------------------------------------------
    def run(self, force=False):
        all_results = []
        totals = {"total": 0, "skipped": 0, "ok": 0, "check": 0, "fail": 0}
        for flow_path in self.flow_paths:
            if self.stop_flag.is_set():
                break
            self.flow_path = flow_path
            self.flow = flow_mod.load(flow_path)
            self._say("flow=%s" % os.path.basename(flow_path))
            summary = self._run_single(force)
            for key in totals:
                totals[key] += summary.get(key, 0)
            all_results.extend(summary.get("results", []))
        totals.pop("results", None)
        self._say("done: ok=%(ok)d check=%(check)d fail=%(fail)d skipped=%(skipped)d" % totals)
        return totals

    def _run_single(self, force=False):
        keyed = lambda email: "%s|%s" % (os.path.basename(self.flow_path), email)
        todo = [(i, a) for i, a in enumerate(self.accounts)
                if force or keyed(a["email"]) not in self._done]
        skipped = len(self.accounts) - len(todo)
        self._say("accounts=%d run=%d skip=%d workers=%d proxies=%d"
                  % (len(self.accounts), len(todo), skipped, self.workers, len(self.proxies)))
        results = []
        if not todo:
            return {"total": 0, "skipped": skipped, "ok": 0, "check": 0, "fail": 0, "results": []}

        q = queue.Queue()
        for item in todo:
            q.put(item)

        def worker():
            while not self.stop_flag.is_set():
                try:
                    index, account = q.get_nowait()
                except queue.Empty:
                    return
                try:
                    results.append(self.run_one(index, account))
                except Exception as exc:
                    self._say("worker crashed on %s: %s" % (account["email"], exc))

        threads = [threading.Thread(target=worker, daemon=True) for _ in range(min(self.workers, len(todo)))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        return {
            "total": len(todo),
            "skipped": skipped,
            "ok": sum(1 for r in results if r["status"] == "ok"),
            "check": sum(1 for r in results if r["status"] == "check"),
            "fail": sum(1 for r in results if r["status"] == "fail"),
            "results": results,
        }

    def purge_profiles(self):
        path = os.path.join(self.out_dir, "profiles")
        if os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
