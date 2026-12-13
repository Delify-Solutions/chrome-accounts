"""chrome_ctl.flow -- declarative signup flow, JSON on disk.

A flow is a list of steps run against one Page with one variable context.
Every site differs in selectors, so the flow lives in a file and the engine
stays untouched. `{{var}}` substitution lets one flow serve a whole batch.
"""

import json
import os
import random
import re
import time

from . import assist as assist_mod
from . import captcha as captcha_mod


class FlowError(RuntimeError):
    def __init__(self, step_name, message, index=None):
        self.step_name = step_name
        self.index = index
        super(FlowError, self).__init__("[step %s] %s" % (step_name, message))


_VAR_RE = re.compile(r"\{\{\s*([\w\.\-]+)\s*\}\}")


def substitute(value, variables):
    if not isinstance(value, str):
        return value

    def repl(match):
        key = match.group(1)
        if key in variables:
            return str(variables[key])
        raise FlowError("substitute", "unknown variable {{%s}}" % key)
    return _VAR_RE.sub(repl, value)


def _walk_sub(value, variables):
    if isinstance(value, str):
        return substitute(value, variables)
    if isinstance(value, list):
        return [_walk_sub(v, variables) for v in value]
    if isinstance(value, dict):
        return dict((k, _walk_sub(v, variables)) for k, v in value.items())
    return value


class Context(object):
    def __init__(self, page, variables=None, mailbox=None, solver=None, logger=None,
                 shot_dir="out/shots", dry=False):
        self.page = page
        self.vars = dict(variables or {})
        self.mailbox = mailbox
        self.solver = solver
        self.log = logger or (lambda msg: None)
        self.shot_dir = shot_dir
        self.dry = dry
        self.checks = {}
        self.step_count = 0
        self.last_step = None

    def set(self, key, value):
        self.vars[key] = value

    def shot(self, name):
        path = os.path.join(self.shot_dir, name)
        try:
            self.page.screenshot(path)
            return path
        except Exception:
            return None


def _num(value, default=0.0):
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, list) and len(value) == 2:
        return random.uniform(float(value[0]), float(value[1]))
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def run_steps(ctx, steps):
    for i, raw in enumerate(steps):
        if not isinstance(raw, dict):
            raise FlowError("step", "step must be an object, got %r" % (raw,), i)
        name = list(raw.keys())[0]
        spec = _walk_sub(raw[name], ctx.vars)
        ctx.step_count += 1
        ctx.last_step = name
        try:
            _run_one(ctx, name, spec, raw)
        except FlowError:
            raise
        except Exception as exc:
            raise FlowError(name, str(exc), i)


def _run_one(ctx, name, spec, raw):
    page = ctx.page

    if name == "goto":
        if isinstance(spec, dict):
            page.goto(spec["url"], wait=spec.get("wait", "load"),
                      timeout=float(spec.get("timeout", 45)))
        else:
            page.goto(spec)
        return

    if name == "wait":
        if isinstance(spec, dict):
            page.wait_for(spec.get("selector", spec.get("for")), timeout=float(spec.get("timeout", 30)),
                          visible=bool(spec.get("visible", True)))
        else:
            page.wait_for(spec, timeout=float(raw.get("timeout", 30)) if "timeout" in raw else 30)
        return

    if name == "wait_gone":
        page.wait_gone(spec if not isinstance(spec, dict) else spec["selector"],
                       timeout=float(spec.get("timeout", 30)) if isinstance(spec, dict) else 30)
        return

    if name == "wait_text":
        if isinstance(spec, dict):
            page.wait_text(spec["text"], timeout=float(spec.get("timeout", 30)),
                           selector=spec.get("selector", "body"))
        else:
            page.wait_text(spec)
        return

    if name == "click":
        selector = spec if not isinstance(spec, dict) else spec["selector"]
        if not ctx.dry:
            page.click(selector)
        return

    if name in ("fill", "type"):
        selector = spec["selector"] if isinstance(spec, dict) else spec[0]
        value = spec["value"] if isinstance(spec, dict) else spec[1]
        if isinstance(value, dict) and "generate" in value:
            value = _generate(value["generate"])
            ctx.log("generated %s = %s" % (selector, value))
        if not ctx.dry:
            page.fill(selector, value)
        ctx.set("last_fill", value)
        return

    if name == "fill_fast":
        selector = spec["selector"] if isinstance(spec, dict) else spec[0]
        value = spec["value"] if isinstance(spec, dict) else spec[1]
        if not ctx.dry:
            page.type_fast(selector, value)
        return

    if name == "press":
        if not ctx.dry:
            page.press(spec if not isinstance(spec, dict) else spec["key"])
        return

    if name == "select":
        page.select(spec["selector"], spec["value"])
        return

    if name == "check":
        page.set_checked(spec["selector"], spec.get("checked", True))
        return

    if name == "scroll":
        if isinstance(spec, dict):
            page.scroll(delta_y=float(spec.get("delta", 600)), times=int(spec.get("times", 1)))
        else:
            page.scroll(delta_y=float(spec) if not isinstance(spec, list) else 600,
                        times=1 if not isinstance(spec, list) else int(spec[0]))
        return

    if name == "scroll_through":
        page.scroll_through(int(spec if not isinstance(spec, dict) else spec.get("rounds", 3)))
        return

    if name == "sleep":
        time.sleep(_num(spec, 1.0))
        return

    if name == "idle":
        page.idle(_num(spec, 1.2))
        return

    if name == "eval":
        js = spec if isinstance(spec, str) else spec["js"]
        result = page.evaluate(js)
        key = raw.get("save") or (spec.get("save") if isinstance(spec, dict) else None)
        if key:
            ctx.set(key, result)
        return

    if name == "assert":
        js = spec if isinstance(spec, str) else spec.get("js")
        if js and not page.evaluate(js):
            raise FlowError("assert", "condition false: %s" % js)
        if isinstance(spec, dict) and spec.get("text"):
            page.wait_text(spec["text"], timeout=float(spec.get("timeout", 15)))
        return

    if name == "assert_url":
        needle = spec if isinstance(spec, str) else spec["contains"]
        deadline = time.time() + float(spec.get("timeout", 15) if isinstance(spec, dict) else 15)
        while time.time() < deadline:
            if needle in page.evaluate("location.href"):
                return
            time.sleep(0.2)
        raise FlowError("assert_url", "url never contained %r (now %s)" % (needle, page.safe_url()))

    if name == "assert_text":
        selector = spec["selector"] if isinstance(spec, dict) else "body"
        needle = spec["contains"] if isinstance(spec, dict) else spec
        body = page.text(selector) or ""
        if needle.lower() not in body.lower():
            raise FlowError("assert_text", "%r not in %s" % (needle, selector))
        return

    if name == "mail_code":
        if not ctx.mailbox:
            raise FlowError("mail_code", "no mailbox configured for this run")
        opts = spec if isinstance(spec, dict) else {}
        kwargs = {
            "pattern": opts.get("pattern", r"(?<!\d)(\d{4,8})(?!\d)"),
            "timeout": float(opts.get("timeout", 180)),
        }
        if ctx.mailbox.__class__.__name__ == "MailTm":
            kwargs["contains"] = opts.get("contains")
        else:
            kwargs["to_contains"] = opts.get("to") or ctx.vars.get("email")
            kwargs["from_contains"] = opts.get("from")
        code = ctx.mailbox.wait_code(**kwargs)
        ctx.set(opts.get("save", "code"), code)
        ctx.log("mail code: %s" % code)
        return

    if name == "mail_link":
        if not ctx.mailbox:
            raise FlowError("mail_link", "no mailbox configured for this run")
        opts = spec if isinstance(spec, dict) else {}
        link = ctx.mailbox.wait_link(
            pattern=opts.get("pattern", r"https?://[^\s\"'<>]+"),
            timeout=float(opts.get("timeout", 180)),
            contains=opts.get("contains"))
        ctx.set(opts.get("save", "link"), link)
        ctx.log("mail link: %s" % link[:120])
        return

    if name == "captcha":
        if not ctx.solver:
            raise FlowError("captcha", "no captcha key configured")
        opts = spec if isinstance(spec, dict) else {"kind": spec}
        info = captcha_mod.solve_and_inject(
            page, ctx.solver, kind=opts.get("kind", "recaptcha_v2"),
            sitekey=opts.get("sitekey"), url=opts.get("url"),
            action=opts.get("action"), min_score=opts.get("min_score"),
            invisible=opts.get("invisible", False))
        ctx.log("captcha injected fields=%s callbacks=%s" % (info["fields"], info["callbacks"]))
        time.sleep(random.uniform(0.4, 1.1))
        return

    if name == "screenshot":
        path = spec if isinstance(spec, str) else spec.get("path", "shot.png")
        saved = ctx.shot(path)
        if saved:
            ctx.log("screenshot: %s" % saved)
        return

    if name == "if":
        cond = spec.get("js")
        ok = False
        if cond:
            ok = bool(page.evaluate(cond))
        elif "exists" in spec:
            ok = page.exists(spec["exists"])
        elif "text" in spec:
            ok = spec["text"].lower() in (page.text("body") or "").lower()
        branch = "then" if ok else "else"
        if spec.get(branch):
            run_steps(ctx, spec[branch])
        return

    if name == "try":
        steps = spec if isinstance(spec, list) else spec.get("steps", [])
        try:
            run_steps(ctx, steps)
        except Exception as exc:
            ctx.log("try block swallowed: %s" % exc)
        return

    if name == "set":
        for key, value in spec.items():
            ctx.set(key, value)
        return

    if name == "expect":
        opts = spec if isinstance(spec, dict) else {"name": str(spec)[:40], "js": spec}
        name_ = opts.get("name") or "check%d" % (len(ctx.checks) + 1)
        if opts.get("exists"):
            ok = page.exists(opts["exists"])
        elif opts.get("text"):
            ok = opts["text"].lower() in (page.text(opts.get("selector", "body")) or "").lower()
        elif opts.get("url"):
            ok = opts["url"] in page.evaluate("location.href")
        else:
            ok = bool(page.evaluate(opts.get("js", "true")))
        ctx.checks[name_] = bool(ok)
        ctx.log("check %s = %s" % (name_, ok))
        if opts.get("required") and not ok:
            raise FlowError("expect", "required check failed: %s" % name_)
        return

    if name == "wait_any":
        opts = spec if isinstance(spec, dict) else {"selectors": spec}
        selectors = opts.get("selectors") or []
        deadline = time.time() + float(opts.get("timeout", 30))
        while time.time() < deadline:
            for sel in selectors:
                if page.exists(sel):
                    ctx.set(opts.get("save", "matched"), sel)
                    ctx.log("wait_any matched: %s" % sel)
                    return
            time.sleep(0.2)
        raise FlowError("wait_any", "none of %r appeared within %.0fs" % (selectors, opts.get("timeout", 30)))

    if name == "human":
        opts = spec if isinstance(spec, dict) else {"prompt": spec}
        result = assist_mod.human_gate(
            page, prompt=opts.get("prompt", "take over the browser (captcha, SMS, odd field)"),
            until_js=opts.get("until"), timeout=float(opts.get("timeout", 900)))
        ctx.set("human_result", result)
        ctx.log("human gate closed: %s" % result)
        return

    if name == "log":
        ctx.log(spec if isinstance(spec, str) else json.dumps(spec))
        return

    if name == "stop":
        raise FlowError("stop", spec or "flow stopped by step")

    raise FlowError(name, "unknown step")


def _generate(kind):
    import secrets
    import string
    alphabet = string.ascii_letters + string.digits
    if kind == "password":
        head = "".join(secrets.choice(string.ascii_uppercase) for _ in range(2))
        body = "".join(secrets.choice(alphabet) for _ in range(12))
        tail = "".join(secrets.choice(string.digits) for _ in range(3))
        return head + body + tail + secrets.choice("!@#$%")
    if kind == "name":
        return random.choice(["Alex", "Minh", "Daniel", "Sofia", "Lucas", "Emma", "Noah", "Mia",
                              "Ethan", "Chloe", "Marco", "Linh"])
    if kind == "word":
        return "".join(secrets.choice(string.ascii_lowercase) for _ in range(8))
    if kind == "digits":
        return "".join(secrets.choice(string.digits) for _ in range(6))
    return "".join(secrets.choice(alphabet) for _ in range(10))


def load(path):
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    # A page-split session: replay every page in order. `steps` is normally
    # already flattened at record time; rebuild it if the file was hand-edited.
    if data.get("kind") == "pages" and not data.get("steps"):
        data["steps"] = [step for page in data.get("pages", [])
                         for step in page.get("steps", [])]
    return data
