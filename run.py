#!/usr/bin/env python3
"""run.py -- CLI for the Chrome account toolkit.

    python3 run.py probe                      # open one profile, print fingerprint
    python3 run.py selftest                   # end-to-end input/stealth check
    python3 run.py run -f flows/example.json -a accounts.txt -w 3
"""

import argparse
import json
import os
import sys
import tempfile
import time
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from chrome_ctl import captcha as captcha_mod      # noqa: E402
from chrome_ctl import flow as flow_mod            # noqa: E402
from chrome_ctl import humanize
from chrome_ctl import assist as assist_mod
from chrome_ctl import inspect as inspect_mod                    # noqa: E402
from chrome_ctl import launcher                    # noqa: E402
from chrome_ctl import stealth as stealth_mod      # noqa: E402
from chrome_ctl.runner import Runner, load_accounts, load_proxies  # noqa: E402
from chrome_ctl.runner import _safe  # noqa: E402


def _profile_for(name, root=None):
    root = root or os.path.join(os.path.dirname(os.path.abspath(__file__)), "out", "profiles")
    os.makedirs(root, exist_ok=True)
    return os.path.join(root, name)


def cmd_probe(args):
    cfg = stealth_mod.profile_config(args.name, os_family=args.os)
    browser = launcher.ChromeBrowser(
        profile_dir=_profile_for("probe-" + args.name), chrome=args.chrome,
        headless=args.headless, proxy=args.proxy, window=(1280, 860), verbose=args.verbose)
    t0 = time.time()
    browser.start()
    try:
        page = browser.new_page(stealth_cfg=cfg, timezone=cfg.get("timezone") or None,
                                locale="en-US", user_agent=stealth_mod.user_agent(cfg, 158))
        page.goto("https://example.com" if not args.blank else "about:blank")
        report = page.stealth_report()
        report["launch_seconds"] = round(time.time() - t0, 2)
        report["devtools_port"] = browser.port
        print(json.dumps(report, indent=2, ensure_ascii=False))
        if args.hold:
            print("holding %ss (open chrome manually, ctrl-c to end)" % args.hold)
            time.sleep(args.hold)
    finally:
        browser.stop()
    return 0


SELFTEST_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><title>iris selftest</title></head>
<body style="font:14px -apple-system,sans-serif;padding:40px">
  <h1 id="hdr">iris selftest</h1>
  <label>email <input id="email" name="email" autocomplete="off"></label><br><br>
  <label>pass <input id="pw" type="password"></label><br><br>
  <label>agree <input id="agree" type="checkbox"></label><br><br>
  <button id="go" onclick="document.getElementById('out').textContent='submitted:'+document.getElementById('email').value">Submit</button>
  <p id="out"></p>
  <iframe id="fr" style="width:420px;height:80px;border:1px solid #ccc"
          srcdoc="&lt;input id='inner' placeholder='inside iframe'&gt;"></iframe>
</body></html>"""


def cmd_selftest(args):
    cfg = stealth_mod.profile_config("selftest", os_family=args.os)
    tmp = tempfile.mkdtemp(prefix="iris-selftest-")
    browser = launcher.ChromeBrowser(profile_dir=os.path.join(tmp, "profile"), chrome=args.chrome,
                                     headless=True, window=(1280, 900), verbose=args.verbose)
    failures = []
    browser.start()
    try:
        page = browser.new_page(stealth_cfg=cfg, timezone=cfg.get("timezone") or None,
                                locale="en-US", user_agent=stealth_mod.user_agent(cfg, 158),
                                viewport=(1280, 900), browser_major=158)
        url = "data:text/html;charset=utf-8," + urllib.parse.quote(SELFTEST_HTML)
        page.goto(url)
        page.wait_for("#email")

        page.fill("#email", "selftest.user@example.com")
        page.fill("#pw", "Str0ng!Passw0rd")
        page.set_checked("#agree", True)
        page.click("#go")
        time.sleep(0.6)
        out = page.text("#out") or ""
        if "submitted:selftest.user@example.com" not in out:
            failures.append("form submit mismatch: %r" % out)

        if page.value_of("#email") != "selftest.user@example.com":
            failures.append("typed value wrong")

        page.fill("#inner", "iframe typist")
        inner = page.evaluate(
            "document.querySelector('#fr').contentDocument.querySelector('#inner').value")
        if inner != "iframe typist":
            failures.append("iframe typing failed: %r" % inner)

        report = page.stealth_report()
        if report.get("webdriver") not in (None, False):
            failures.append("navigator.webdriver = %r" % report.get("webdriver"))
        if (report.get("plugins") or 0) < 5:
            failures.append("plugins = %r" % report.get("plugins"))
        if not report.get("chromeRuntime"):
            failures.append("window.chrome.runtime missing")
        if not report.get("glRenderer") or report["glRenderer"] == "err":
            failures.append("webgl renderer not readable")
        if report.get("hasCDCTrace"):
            failures.append("cdc_ artifacts visible")
        if report.get("iframeWebdriver") not in (None, False):
            failures.append("iframe webdriver leaked: %r" % report.get("iframeWebdriver"))
        if (report.get("iframePlugins") or 0) < 5:
            failures.append("iframe plugins not patched: %r" % report.get("iframePlugins"))

        # second profile must look different from the first
        cfg2 = stealth_mod.profile_config("selftest-other", os_family=args.os)
        other_canvas = None
        page2 = browser.new_page(stealth_cfg=cfg2, locale="en-US",
                                 user_agent=stealth_mod.user_agent(cfg2, 158))
        page2.goto(url)
        page2.wait_for("#email")
        other_canvas = (page2.stealth_report() or {}).get("canvasHash")
        if other_canvas and other_canvas == report.get("canvasHash"):
            failures.append("two profiles share a canvas hash")

        print(json.dumps({"ok": not failures, "failures": failures, "report": report},
                         indent=2, ensure_ascii=False))
    finally:
        browser.stop()
    return 0 if not failures else 1


def cmd_inspect(args):
    cfg = stealth_mod.profile_config("inspect-" + args.name, os_family=args.os)
    profile_dir = _profile_for("inspect-" + args.name)
    browser = launcher.ChromeBrowser(
        profile_dir=profile_dir, chrome=args.chrome, headless=args.headless,
        proxy=args.proxy, window=(1366, 900), verbose=args.verbose)
    browser.start()
    out_path = args.out or os.path.join("flows", "%s.json" % args.name)
    try:
        page = browser.new_page(stealth_cfg=cfg, timezone=cfg.get("timezone") or None,
                                locale="en-US", user_agent=stealth_mod.user_agent(cfg, 158),
                                viewport=(1366, 900) if args.headless else None)
        page.goto(args.url, timeout=60)
        if args.auto:
            report = inspect_mod.scan(page)
            print(inspect_mod.summarize(report))
            flow = inspect_mod.draft_flow(report, args.url)
            directory = os.path.dirname(os.path.abspath(out_path))
            if directory:
                os.makedirs(directory, exist_ok=True)
            with open(out_path, "w", encoding="utf-8") as fh:
                json.dump(flow, fh, indent=2, ensure_ascii=False)
            print("\nwrote %s  (%d steps, %d todo)" % (out_path, len(flow["steps"]), len(flow["_todo"])))
            for item in flow["_todo"]:
                print("  todo: %s" % item)
        else:
            print("profile: %s  (log in here by hand if the site needs it)" % profile_dir)
            inspect_mod.interactive(page, args.url, out_path)
    finally:
        browser.stop()
    return 0


def cmd_run(args):
    accounts = load_accounts(args.accounts)
    if not accounts and args.email:
        accounts = [{"email": e, "password": None, "extra": []} for e in args.email]
    if not accounts:
        sys.stderr.write("no accounts: pass --accounts file.csv or --email addr\n")
        return 2
    proxies = load_proxies(args.proxies) if args.proxies else []
    runner = Runner(
        flow_path=args.flow, accounts=accounts, proxies=proxies, out_dir=args.out,
        workers=args.workers, headless=args.headless, chrome=args.chrome,
        keep_open=args.keep_open, captcha_key=args.captcha_key,
        captcha_provider=args.captcha_provider, verbose=args.verbose,
        flow_vars=json.loads(args.vars) if args.vars else None)
    summary = runner.run(force=args.force)
    print(json.dumps(summary, indent=2))
    return 0 if summary.get("fail", 0) == 0 else 1


def cmd_manual(args):
    accounts = load_accounts(args.accounts)
    if not accounts and args.email:
        accounts = [{"email": e, "password": None, "extra": []} for e in args.email]
    if not accounts:
        sys.stderr.write("no accounts: --accounts file or --email addr\n")
        return 2
    proxies = load_proxies(args.proxies) if args.proxies else []
    out_dir = args.out
    os.makedirs(os.path.join(out_dir, "profiles"), exist_ok=True)
    results_path = os.path.join(out_dir, "results.csv")
    done = set()
    if os.path.exists(results_path):
        import csv as _csv
        with open(results_path, "r", encoding="utf-8") as fh:
            for row in _csv.DictReader(fh):
                if row.get("status") == "ok":
                    done.add(row["email"])

    flow_out = args.record
    for index, account in enumerate(accounts):
        if account["email"] in done and not args.force:
            print("skip %s (already ok)" % account["email"])
            continue
        password = account.get("password") or flow_mod._generate("password")
        account["password"] = password
        if args.email_selector or args.password_selector:
            account["_selectors"] = {"email": args.email_selector,
                                     "password": args.password_selector}
        profile_dir = os.path.join(out_dir, "profiles", _safe(account["email"]))
        proxy_url = proxies[index % len(proxies)] if proxies else None
        chrome_proxy, cleanup = None, (lambda: None)
        if proxy_url:
            from chrome_ctl import proxy as proxy_mod
            info = proxy_mod.parse_proxy(proxy_url)
            if info["scheme"].startswith("socks") or not info["auth_header"]:
                chrome_proxy = proxy_mod.chrome_proxy_arg(proxy_url) if info["scheme"].startswith("socks") \
                    else "http://%s:%d" % (info["host"], info["port"])
            else:
                fwd = proxy_mod.AuthProxy(proxy_url).start()
                chrome_proxy, cleanup = "http://%s" % fwd.address, fwd.stop

        cfg = stealth_mod.profile_config(_safe(account["email"]), os_family=args.os)
        browser = launcher.ChromeBrowser(
            profile_dir=profile_dir, chrome=args.chrome, headless=False,
            proxy=chrome_proxy, window=(1366, 900), verbose=args.verbose,
            start_url=args.start or "about:blank")
        browser.start()
        status = "fail"
        note = "aborted by operator"
        try:
            page = browser.new_page(
                url="about:blank", stealth_cfg=cfg, timezone=cfg.get("timezone") or None,
                locale="en-US", user_agent=stealth_mod.user_agent(cfg, 158))
            if args.record:
                assist_mod.install(page)
            if args.url:
                page.goto(args.url, timeout=60)
            session = assist_mod.ManualSession(browser, page, account, out_dir=out_dir,
                                               logger=lambda m: print(m, flush=True))
            session.prefill()
            outcome = session.run(record=bool(args.record), flow_out=flow_out,
                                  page_split=bool(args.pages))
            if outcome is None or outcome.get("action") == "quit":
                note = "quit"
            elif outcome.get("action") == "skip":
                note = "skipped by operator"
            else:
                status = "ok"
                note = "manual" + (" + recorded" if args.record else "")
                if flow_out and args.record:
                    flow_out = None  # record the first account only
        except Exception as exc:
            note = str(exc)[:300]
        finally:
            cleanup()
            browser.stop()

        import csv as _csv
        new = not os.path.exists(results_path)
        with open(results_path, "a", newline="", encoding="utf-8") as fh:
            writer = _csv.DictWriter(fh, fieldnames=["email", "password", "status", "note",
                                                     "profile", "proxy", "ts", "elapsed"])
            if new:
                writer.writeheader()
            writer.writerow({"email": account["email"], "password": password, "status": status,
                             "note": note, "profile": profile_dir, "proxy": proxy_url or "",
                             "ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "elapsed": 0})
        print("%-5s %s -> %s" % ("OK" if status == "ok" else "FAIL", account["email"], note))
        if outcome == {"action": "quit"}:
            break
    return 0


def cmd_solve(args):
    solver = captcha_mod.CaptchaSolver(args.key, args.provider)
    token = None
    if args.kind == "recaptcha_v2":
        token = solver.recaptcha_v2(args.sitekey, args.url, invisible=args.invisible)
    elif args.kind == "recaptcha_v3":
        token = solver.recaptcha_v3(args.sitekey, args.url, action=args.action or "verify")
    elif args.kind == "hcaptcha":
        token = solver.hcaptcha(args.sitekey, args.url)
    elif args.kind == "turnstile":
        token = solver.turnstile(args.sitekey, args.url)
    print(json.dumps({"token": token, "balance": solver.balance()}, indent=2))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="run.py", description="Chrome account toolkit")
    parser.add_argument("--chrome", help="path to chrome binary")
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--verbose", action="store_true")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_probe = sub.add_parser("probe", help="launch one profile and dump its fingerprint")
    p_probe.add_argument("--name", default="probe1")
    p_probe.add_argument("--os", default="mac", choices=["mac", "win", "linux"])
    p_probe.add_argument("--proxy")
    p_probe.add_argument("--blank", action="store_true")
    p_probe.add_argument("--hold", type=int, default=0)
    p_probe.set_defaults(func=cmd_probe)

    p_insp = sub.add_parser("inspect", help="scan a signup page and draft a flow")
    p_insp.add_argument("url")
    p_insp.add_argument("--name", default="site1")
    p_insp.add_argument("-o", "--out")
    p_insp.add_argument("--auto", action="store_true", help="one scan, write, exit")
    p_insp.add_argument("--proxy")
    p_insp.add_argument("--os", default="mac", choices=["mac", "win", "linux"])
    p_insp.set_defaults(func=cmd_inspect)

    p_self = sub.add_parser("selftest", help="verify input path and stealth payload")
    p_self.add_argument("--os", default="mac", choices=["mac", "win", "linux"])
    p_self.set_defaults(func=cmd_selftest)

    p_run = sub.add_parser("run", help="run a flow over accounts")
    p_run.add_argument("-f", "--flow", required=True, action="append",
                       help="flow file; repeat to run several in sequence")
    p_run.add_argument("-a", "--accounts")
    p_run.add_argument("-e", "--email", action="append")
    p_run.add_argument("-p", "--proxies")
    p_run.add_argument("-w", "--workers", type=int, default=2)
    p_run.add_argument("-o", "--out", default="out")
    p_run.add_argument("--keep-open", action="store_true")
    p_run.add_argument("--force", action="store_true")
    p_run.add_argument("--vars", help="json object merged into flow variables")
    p_run.add_argument("--captcha-key")
    p_run.add_argument("--captcha-provider", default="anticaptcha",
                       choices=["anticaptcha", "capmonster"])
    p_run.set_defaults(func=cmd_run)

    p_man = sub.add_parser("manual", help="human drives the browser, tool handles the rest")
    p_man.add_argument("-a", "--accounts")
    p_man.add_argument("-e", "--email", action="append")
    p_man.add_argument("-p", "--proxies")
    p_man.add_argument("-o", "--out", default="out")
    p_man.add_argument("--url", help="signup url to open in each window")
    p_man.add_argument("--start", help="url chrome opens with")
    p_man.add_argument("--record", help="write recorded actions to this flow file")
    p_man.add_argument("--pages", action="store_true",
                       help="split the recording per page (manifest + one flow per page)")
    p_man.add_argument("--email-selector", help="prefill this field with the account email")
    p_man.add_argument("--password-selector", help="prefill this field with the password")
    p_man.add_argument("--force", action="store_true")
    p_man.add_argument("--os", default="mac", choices=["mac", "win", "linux"])
    p_man.set_defaults(func=cmd_manual)

    p_solve = sub.add_parser("solve", help="solve one captcha and print the token")
    p_solve.add_argument("--kind", required=True,
                         choices=["recaptcha_v2", "recaptcha_v3", "hcaptcha", "turnstile"])
    p_solve.add_argument("--key", required=True)
    p_solve.add_argument("--provider", default="anticaptcha")
    p_solve.add_argument("--sitekey", required=True)
    p_solve.add_argument("--url", required=True)
    p_solve.add_argument("--action")
    p_solve.add_argument("--invisible", action="store_true")
    p_solve.set_defaults(func=cmd_solve)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
