"""chrome_ctl.captcha -- token acquisition + in-page injection.

Solver side talks to an anti-captcha compatible HTTP API (anti-captcha.com,
capmonster.cloud, any clone with the same createTask/getTaskResult shape).
Injector side writes the token where the widget's own JS would have written it
and fires the callbacks the page is waiting on.
"""

import json
import time
import urllib.request

_DEFAULTS = {
    "anticaptcha": "https://api.anti-captcha.com",
    "capmonster": "https://api.capmonster.cloud",
}


class CaptchaError(RuntimeError):
    pass


class CaptchaSolver(object):
    def __init__(self, api_key, provider="anticaptcha", base_url=None, verbose=False):
        self.api_key = api_key
        self.base_url = (base_url or _DEFAULTS.get(provider, _DEFAULTS["anticaptcha"])).rstrip("/")
        self.verbose = verbose

    # -- transport -------------------------------------------------------
    def _post(self, method, payload, timeout=40):
        body = dict(payload)
        body["clientKey"] = self.api_key
        req = urllib.request.Request(self.base_url + method, data=json.dumps(body).encode(),
                                     method="POST")
        req.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        if data.get("errorId"):
            raise CaptchaError("%s: %s" % (data.get("errorCode"), data.get("errorDescription")))
        return data

    # -- task lifecycle --------------------------------------------------
    def create_task(self, task):
        res = self._post("/createTask", {"task": task, "softId": 0, "languagePool": "en"})
        return res["taskId"]

    def get_result(self, task_id, timeout=240.0, poll=4.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            res = self._post("/getTaskResult", {"taskId": task_id})
            if res.get("status") == "ready":
                return res.get("solution", {})
            time.sleep(poll)
        raise CaptchaError("task %s not ready within %.0fs" % (task_id, timeout))

    def solve(self, task, timeout=240.0):
        return self.get_result(self.create_task(task), timeout=timeout)

    # -- task builders ---------------------------------------------------
    def recaptcha_v2(self, sitekey, url, invisible=False, timeout=240.0):
        task = {"type": "RecaptchaV2TaskProxyless", "websiteURL": url,
                "websiteKey": sitekey, "isInvisible": bool(invisible)}
        return self.solve(task, timeout=timeout).get("gRecaptchaResponse")

    def recaptcha_v3(self, sitekey, url, action="verify", min_score=0.3, timeout=240.0):
        task = {"type": "RecaptchaV3TaskProxyless", "websiteURL": url, "websiteKey": sitekey,
                "pageAction": action, "minScore": min_score}
        return self.solve(task, timeout=timeout).get("gRecaptchaResponse")

    def hcaptcha(self, sitekey, url, timeout=240.0):
        task = {"type": "HCaptchaTaskProxyless", "websiteURL": url, "websiteKey": sitekey}
        return self.solve(task, timeout=timeout).get("gRecaptchaResponse")

    def turnstile(self, sitekey, url, action=None, timeout=240.0):
        task = {"type": "TurnstileTaskProxyless", "websiteURL": url, "websiteKey": sitekey}
        if action:
            task["action"] = action
        return self.solve(task, timeout=timeout).get("token")

    def image(self, b64_body, timeout=120.0, numeric=0, min_len=0, max_len=0):
        task = {"type": "ImageToTextTask", "body": b64_body, "numeric": numeric,
                "minLength": min_len, "maxLength": max_len}
        return self.solve(task, timeout=timeout).get("text")

    def balance(self):
        return self._post("/getBalance", {}).get("balance")


# --- in-page injection -------------------------------------------------

_INJECT_GENERIC = r"""
(args) => {
  const [token, kinds] = args;
  let touched = 0;
  const fire = (el) => {
    el.dispatchEvent(new Event('input', {bubbles: true}));
    el.dispatchEvent(new Event('change', {bubbles: true}));
    touched++;
  };
  for (const sel of ['textarea[name="g-recaptcha-response"]', '#g-recaptcha-response',
                     'textarea[name="h-captcha-response"]', '#h-captcha-response',
                     'input[name="cf-turnstile-response"]', 'textarea[name="cf-turnstile-response"]',
                     'input[name="captcha-token"]', 'textarea#captcha-token']) {
    const el = document.querySelector(sel);
    if (el) { el.value = token; el.innerHTML = token; fire(el); }
  }
  // visible/hidden widget wrappers some pages read from
  for (const sel of ['[data-sitekey]', '.g-recaptcha', '.h-captcha']) {
    document.querySelectorAll(sel).forEach(el => { el.dataset.response = token; });
  }
  const msg = {token: token};
  try { window.postMessage(msg, '*'); } catch (e) {}
  return touched;
}
"""

_RECAPTCHA_CALLBACK = r"""
(args) => {
  const token = args[0];
  let called = 0;
  const names = ['onCaptchaSuccess', 'captchaCallback', 'onRecaptchaSuccess', 'recaptchaCallback'];
  for (const name of names) {
    if (typeof window[name] === 'function') { try { window[name](token); called++; } catch (e) {} }
  }
  if (typeof window.___grecaptcha_cfg !== 'undefined') {
    try {
      const clients = window.___grecaptcha_cfg.clients || {};
      Object.keys(clients).forEach(ck => {
        const walk = (obj, depth) => {
          if (!obj || depth > 4) return;
          Object.keys(obj).forEach(k => {
            const v = obj[k];
            if (v && typeof v.callback === 'function') {
              try { v.callback(token); called++; } catch (e) {}
            } else if (v && typeof v === 'object') { walk(v, depth + 1); }
          });
        };
        walk(clients[ck], 0);
      });
    } catch (e) {}
  }
  return called;
}
"""


def inject_token(page, token):
    if not token:
        raise CaptchaError("empty token")
    touched = page.evaluate(_INJECT_GENERIC, token, ["recaptcha", "hcaptcha", "turnstile"])
    called = 0
    try:
        called = page.evaluate(_RECAPTCHA_CALLBACK, token)
    except Exception:
        pass
    return {"fields": touched, "callbacks": called}


def solve_and_inject(page, solver, kind="recaptcha_v2", sitekey=None, url=None, **kwargs):
    url = url or page.evaluate("location.href")
    if sitekey is None:
        sitekey = page.evaluate(
            r"""() => {
                const el = document.querySelector('[data-sitekey]')
                    || document.querySelector('.g-recaptcha') || document.querySelector('.h-captcha');
                if (el) return el.getAttribute('data-sitekey');
                const m = document.body.innerHTML.match(/data-sitekey=["']([^"']+)["']/);
                if (m) return m[1];
                const src = [...document.querySelectorAll('iframe')].map(f => f.src).join(' ');
                const hit = src.match(/render=([\w-]{20,})/);
                return hit ? hit[1] : null;
            }""")
    if not sitekey:
        raise CaptchaError("sitekey not found on %s" % url)
    if kind == "recaptcha_v2":
        token = solver.recaptcha_v2(sitekey, url, invisible=kwargs.get("invisible", False))
    elif kind == "recaptcha_v3":
        token = solver.recaptcha_v3(sitekey, url, action=kwargs.get("action", "verify"),
                                    min_score=kwargs.get("min_score", 0.3))
    elif kind == "hcaptcha":
        token = solver.hcaptcha(sitekey, url)
    elif kind == "turnstile":
        token = solver.turnstile(sitekey, url, action=kwargs.get("action"))
    else:
        raise CaptchaError("unknown captcha kind: %s" % kind)
    return inject_token(page, token)
