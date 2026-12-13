"""chrome_ctl.page -- one tab, driven through its own CDP session."""

import base64
import json
import os
import random
import time

from . import humanize
from . import stealth as stealth_mod


class PageError(RuntimeError):
    pass


class Page(object):
    def __init__(self, cdp, session, target_id, profile=None, window=(1280, 860), cfg=None):
        self.cdp = cdp
        self.session = session
        self.target_id = target_id
        self.profile = profile
        self.window = window
        self.cfg = cfg or {}
        self.mouse_pos = (random.uniform(180, 720), random.uniform(120, 420))
        self.last_url = "about:blank"

    # -- construction ----------------------------------------------------
    @classmethod
    def create(cls, cdp, url="about:blank", profile=None, window=(1280, 860),
               stealth_cfg=None, timezone=None, locale=None, user_agent=None,
               viewport=None, browser_major=158, target_id=None):
        if target_id is None:
            target_id = cdp.create_target(url="about:blank")
        session = cdp.attach(target_id)
        page = cls(cdp, session, target_id, profile=profile, window=window, cfg=stealth_cfg or {})

        # Page domain must be enabled, otherwise addScriptToEvaluateOnNewDocument
        # registers an identifier and silently never runs.
        try:
            page.cdp.call("Page.enable", {}, session=session)
        except Exception:
            pass

        if stealth_cfg:
            page.cdp.call("Page.addScriptToEvaluateOnNewDocument", {
                "source": stealth_mod.payload(stealth_cfg),
                "runImmediately": True,
            }, session=session)

        if timezone:
            try:
                page.cdp.call("Emulation.setTimezoneOverride", {"timezoneId": timezone}, session=session)
            except Exception:
                pass
        if locale:
            try:
                page.cdp.call("Emulation.setLocaleOverride", {"locale": locale}, session=session)
            except Exception:
                pass

        ua = user_agent or (stealth_mod.user_agent(stealth_cfg, browser_major) if stealth_cfg else None)
        if ua:
            meta = {
                "brands": [
                    {"brand": "Chromium", "version": str(browser_major)},
                    {"brand": "Google Chrome", "version": str(browser_major)},
                    {"brand": "Not_A Brand", "version": "24"},
                ],
                "fullVersionList": [
                    {"brand": "Chromium", "version": "%d.0.0.0" % browser_major},
                    {"brand": "Google Chrome", "version": "%d.0.0.0" % browser_major},
                    {"brand": "Not_A Brand", "version": "24.0.0.0"},
                ],
                "platform": "macOS" if "Mac" in (stealth_cfg or {}).get("platform", "Mac")
                            else ("Windows" if "Win" in (stealth_cfg or {}).get("platform", "") else "Linux"),
                "platformVersion": "14.6.0",
                "architecture": "x86",
                "model": "",
                "mobile": False,
                "bitness": "64",
                "wow64": False,
            }
            try:
                page.cdp.call("Emulation.setUserAgentOverride", {
                    "userAgent": ua,
                    "acceptLanguage": ",".join((stealth_cfg or {}).get("languages", ["en-US"])),
                    "platform": (stealth_cfg or {}).get("platform", "MacIntel"),
                    "userAgentMetadata": meta,
                }, session=session)
            except Exception:
                pass

        if viewport:
            try:
                page.cdp.call("Emulation.setDeviceMetricsOverride", {
                    "width": viewport[0], "height": viewport[1],
                    "deviceScaleFactor": 1, "mobile": False,
                    "screenWidth": viewport[0], "screenHeight": viewport[1],
                }, session=session)
            except Exception:
                pass

        if url and url != "about:blank":
            page.goto(url)
        return page

    # -- eval ------------------------------------------------------------
    def evaluate(self, expression, *args, **kwargs):
        # A bare arrow/function expression would otherwise evaluate to a function
        # object and serialize as {}. Wrapping makes "call it if it is callable"
        # uniform for both styles:
        #   page.evaluate("1+1")            -> 2
        #   page.evaluate("() => document.title") -> string
        #   page.evaluate("(a,b) => a+b", 2, 3)   -> 5
        if args:
            js = ("(function(__f){ return __f(" + ",".join(json.dumps(a) for a in args)
                  + "); })(" + expression + ")")
        else:
            js = ("(function(){ const __v = (" + expression + ");"
                  " return (typeof __v === 'function') ? __v() : __v; })()")
        res = self.cdp.call("Runtime.evaluate", {
            "expression": js,
            "returnByValue": True,
            "awaitPromise": kwargs.get("await_promise", True),
            "userGesture": True,
            "timeout": int(kwargs.get("timeout", 30) * 1000),
        }, session=self.session)
        if "exceptionDetails" in res:
            det = res["exceptionDetails"]
            text = det.get("text", "evaluation error")
            exc = det.get("exception", {}).get("description")
            raise PageError("js error: %s%s" % (text, (" | " + exc) if exc else ""))
        return res.get("result", {}).get("value")

    def eval_json(self, expression, *args):
        return self.evaluate(expression, *args)

    # -- navigation ------------------------------------------------------
    def goto(self, url, wait="load", timeout=45.0):
        self.cdp.call("Page.navigate", {"url": url}, session=self.session, timeout=timeout)
        self.last_url = url
        if wait:
            self.wait_ready(wait, timeout)
        return self

    def wait_ready(self, state="load", timeout=45.0):
        want = {"load": ("complete",), "domcontentloaded": ("interactive", "complete"),
                "interactive": ("interactive", "complete")}.get(state, (state,))
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                rs = self.evaluate("document.readyState")
            except Exception:
                rs = None
            if rs in want:
                time.sleep(random.uniform(0.12, 0.4))
                return True
            time.sleep(0.12)
        return False

    def wait_network_idle(self, idle=0.7, timeout=45.0):
        """Heuristic: DOM stable and no pending resource-timing entries for `idle` seconds."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                busy = self.evaluate(
                    "document.readyState !== 'complete' || "
                    "performance.getEntriesByType('resource').slice(-8)"
                    ".some(r => !r.responseEnd)")
            except Exception:
                busy = True
            if not busy:
                time.sleep(idle)
                return True
            time.sleep(0.25)
        return False

    def url(self):
        return self.evaluate("location.href")

    def title(self):
        return self.evaluate("document.title")

    # -- waits -----------------------------------------------------------
    def exists(self, selector):
        return bool(self.evaluate(
            r"""(sel) => {
              function find(doc, d) {
                if (!doc || d > 4) return null;
                let el = null;
                try { el = doc.querySelector(sel); } catch (e) { return null; }
                if (el) return el;
                for (const f of doc.querySelectorAll('iframe, frame')) {
                  let sub = null;
                  try { sub = f.contentDocument; } catch (e) { continue; }
                  const hit = find(sub, d + 1);
                  if (hit) return hit;
                }
                return null;
              }
              return !!find(document, 0);
            }""", selector))

    def wait_for(self, selector, timeout=30.0, visible=True, poll=0.15):
        deadline = time.time() + timeout
        while time.time() < deadline:
            rect = humanize.element_rect(self, selector, scroll=False)
            if rect and (rect.get("visible") or not visible):
                return rect
            time.sleep(poll)
        raise TimeoutError("wait_for(%s) timed out after %.0fs on %s"
                           % (selector, timeout, self.safe_url()))

    def wait_gone(self, selector, timeout=30.0, poll=0.15):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not self.exists(selector):
                return True
            time.sleep(poll)
        raise TimeoutError("wait_gone(%s) timed out after %.0fs" % (selector, timeout))

    def wait_text(self, needle, timeout=30.0, selector="body"):
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                if needle in (self.text(selector) or ""):
                    return True
            except Exception:
                pass
            time.sleep(0.2)
        raise TimeoutError("wait_text(%r) timed out after %.0fs" % (needle, timeout))

    def safe_url(self):
        try:
            return self.evaluate("location.href")
        except Exception:
            return self.last_url

    # -- interaction -----------------------------------------------------
    def click(self, selector, scroll=True, clicks=1):
        return humanize.click(self, selector, scroll=scroll, clicks=clicks)

    def click_at(self, x, y):
        humanize.click_at(self, x, y)

    def fill(self, selector, text, clear=True):
        humanize.type_into(self, selector, str(text), clear=clear)

    def type_fast(self, selector, text, clear=True):
        humanize.click(self, selector)
        time.sleep(random.uniform(0.06, 0.15))
        if clear:
            humanize.clear_field(self)
        self.cdp.call("Input.insertText", {"text": str(text)}, session=self.session)

    def press(self, key_name):
        humanize.press(self, key_name)

    def press_hotkey(self, key_name, modifiers=0):
        key, code, vk, text, _ = humanize.key_payload(key_name)
        base = {"key": key, "code": code, "windowsVirtualKeyCode": vk,
                "nativeVirtualKeyCode": vk, "modifiers": modifiers, "timestamp": time.time()}
        self.cdp.call("Input.dispatchKeyEvent", dict(base, type="rawKeyDown"), session=self.session)
        time.sleep(random.uniform(0.02, 0.05))
        self.cdp.call("Input.dispatchKeyEvent", dict(base, type="keyUp"), session=self.session)

    def scroll(self, delta_y=600, times=1):
        humanize.scroll(self, delta_y=delta_y, times=times)

    def scroll_through(self, rounds=3):
        humanize.scroll_through(self, rounds=rounds)

    def idle(self, seconds=1.0):
        humanize.idle_moves(self, seconds)

    def select(self, selector, value):
        self.evaluate(r"""(...args) => {
            const [sel, val] = args;
            const el = document.querySelector(sel);
            if (!el) return false;
            el.value = val;
            el.dispatchEvent(new Event('input', {bubbles: true}));
            el.dispatchEvent(new Event('change', {bubbles: true}));
            return true;
        }""", selector, value)

    def set_checked(self, selector, checked=True):
        return self.evaluate(r"""(...args) => {
            const [sel, want] = args;
            const el = document.querySelector(sel);
            if (!el) return false;
            if (el.checked !== want) el.click();
            return el.checked;
        }""", selector, bool(checked))

    # -- getters ---------------------------------------------------------
    def text(self, selector="body"):
        return self.evaluate(r"""(sel) => {
            const el = document.querySelector(sel);
            return el ? (el.innerText || el.textContent || '') : null;
        }""", selector)

    def html(self, selector="html"):
        return self.evaluate(r"""(sel) => {
            const el = document.querySelector(sel);
            return el ? el.outerHTML : null;
        }""", selector)

    def attr(self, selector, name):
        return self.evaluate(r"""(...args) => {
            const el = document.querySelector(args[0]);
            return el ? el.getAttribute(args[1]) : null;
        }""", selector, name)

    def value_of(self, selector):
        return self.evaluate(r"""(sel) => {
            const el = document.querySelector(sel);
            return el ? el.value : null;
        }""", selector)

    def cookies(self):
        res = self.cdp.call("Network.getCookies", {}, session=self.session)
        return res.get("cookies", [])

    # -- capture ---------------------------------------------------------
    def screenshot(self, path, full=True):
        res = self.cdp.call("Page.captureScreenshot", {
            "format": "png", "captureBeyondViewport": bool(full),
        }, session=self.session, timeout=60)
        data = base64.b64decode(res["data"])
        directory = os.path.dirname(os.path.abspath(path))
        if directory:
            os.makedirs(directory, exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data)
        return path

    # -- introspection ---------------------------------------------------
    def stealth_report(self):
        return self.evaluate(r"""
        () => {
          const out = {};
          out.webdriver = navigator.webdriver;
          out.ua = navigator.userAgent;
          out.platform = navigator.platform;
          out.languages = navigator.languages;
          out.plugins = navigator.plugins.length;
          out.mimeTypes = navigator.mimeTypes.length;
          out.hardwareConcurrency = navigator.hardwareConcurrency;
          out.deviceMemory = navigator.deviceMemory;
          out.chromeRuntime = !!(window.chrome && window.chrome.runtime);
          out.screen = [screen.width, screen.height, screen.availWidth, screen.availHeight];
          out.window = [innerWidth, innerHeight, outerWidth, outerHeight];
          out.devicePixelRatio = devicePixelRatio;
          out.timezone = Intl.DateTimeFormat().resolvedOptions().timeZone;
          out.webrtc = typeof RTCPeerConnection !== 'undefined';
          try {
            const c = document.createElement('canvas');
            c.width = 200; c.height = 40;
            const ctx = c.getContext('2d');
            ctx.textBaseline = 'top';
            ctx.font = '14px Arial';
            ctx.fillStyle = '#f60';
            ctx.fillRect(0, 0, 200, 40);
            ctx.fillStyle = '#069';
            ctx.fillText('iris-probe', 2, 8);
            const url = c.toDataURL();
            let h = 2166136261 >>> 0;
            for (let i = 0; i < url.length; i++) {
              h ^= url.charCodeAt(i);
              h = Math.imul(h, 16777619) >>> 0;
            }
            out.canvasHash = h.toString(16);
            out.canvasLength = url.length;
          } catch (e) { out.canvasHash = 'err'; }
          try {
            const gl = document.createElement('canvas').getContext('webgl');
            const ext = gl && gl.getExtension('WEBGL_debug_renderer_info');
            out.glVendor = ext ? gl.getParameter(ext.UNMASKED_VENDOR_WEBGL) : null;
            out.glRenderer = ext ? gl.getParameter(ext.UNMASKED_RENDERER_WEBGL) : null;
          } catch (e) { out.glRenderer = 'err'; }
          out.notificationPermission = (typeof Notification === 'undefined') ? null : Notification.permission;
          out.hasCDCTrace = Object.keys(window).some(k => k.startsWith('cdc_') || k.startsWith('$cdc_'));
          out.iframeContentWindowPatched = false;
          try {
            const f = document.createElement('iframe');
            document.body.appendChild(f);
            out.iframeWebdriver = f.contentWindow.navigator.webdriver;
            out.iframePlugins = f.contentWindow.navigator.plugins.length;
            f.remove();
          } catch (e) {}
          return out;
        }""")

    def bring_to_front(self):
        try:
            self.cdp.call("Page.bringToFront", {}, session=self.session)
            return True
        except Exception:
            return False

    # -- lifecycle -------------------------------------------------------
    def frame_eval(self, frame_selector, expression):
        """Evaluate an expression inside a same-origin iframe."""
        js = ("(sel, src) => { const f = document.querySelector(sel); if (!f) throw new Error('no frame'); "
              "const fn = new Function('return (' + src + ')'); "
              "return fn.call(f.contentWindow); }")
        return self.evaluate(js, frame_selector, expression)

    def close(self):
        try:
            self.cdp.close_target(self.target_id)
        except Exception:
            pass
