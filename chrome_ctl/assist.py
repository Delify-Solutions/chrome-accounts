"""chrome_ctl.assist -- human drives, tool assists.

Mode 1 (manual): one real Chrome window per account, prefilled email/password,
human clicks the fields that matter (captcha included), presses Enter in the
terminal, tool records the outcome and moves to the next profile.

Mode 2 (record): while the human works, every click / typed value / navigation
is captured through an injected recorder, then turned into a flow file that can
replay the same path on the remaining accounts. The first account costs a human,
the rest cost nothing.

Mode 3 (gate): a running flow can drop into `{"human": ...}` — browser comes to
the front, the flow waits until the JS condition is true or the operator presses
Enter. That is how a captcha is solved by a person instead of a solver.
"""

import json
import os
import re
import select
import sys
import time

RECORDER_JS = r"""
(() => {
  if (window.__ic_rec_installed) return;
  Object.defineProperty(window, '__ic_rec_installed', {value: true, enumerable: false});
  const rec = [];
  // Actions must survive navigation, including cross-origin hops (signup on
  // site A, confirmation on site B). sessionStorage is partitioned per origin,
  // window.name is not: it belongs to the tab and rides every navigation.
  // Both are written; drain unions them and dedupes by timestamp+kind.
  const STORE = '__ic_rec_store';
  const NAME_PREFIX = '__ic_rec::';
  const keyOf = (a) => a.t + '|' + a.type + '|' + (a.selector || a.url || '');
  const loadName = () => {
    try {
      const n = window.name || '';
      if (n.indexOf(NAME_PREFIX) === 0) {
        const parsed = JSON.parse(n.slice(NAME_PREFIX.length));
        return Array.isArray(parsed) ? parsed : [];
      }
    } catch (e) {}
    return [];
  };
  const writeName = () => {
    try {
      const cur = window.name || '';
      if (cur === '' || cur.indexOf(NAME_PREFIX) === 0) {
        window.name = NAME_PREFIX + JSON.stringify(rec.slice(-600));
      }
    } catch (e) {}
  };
  try {
    const seen = new Set();
    const seed = (list) => (list || []).forEach(a => {
      const k = keyOf(a);
      if (seen.has(k)) return;
      seen.add(k);
      rec.push(a);
    });
    seed(loadName());
    seed(JSON.parse(sessionStorage.getItem(STORE) || '[]'));
    rec.sort((a, b) => a.t - b.t);
  } catch (e) {}
  const flushStore = () => {
    writeName();
    try { sessionStorage.setItem(STORE, JSON.stringify(rec.slice(-600))); } catch (e) {}
  };
  Object.defineProperty(window, '__ic_rec', {value: rec, enumerable: false, configurable: true});

  const esc = (s) => (window.CSS && CSS.escape) ? CSS.escape(s) : String(s).replace(/([^\w-])/g, '\\$1');
  function unique(sel) {
    try { return document.querySelectorAll(sel).length === 1; } catch (e) { return false; }
  }
  function cssPath(el) {
    if (!el || el.nodeType !== 1) return null;
    if (el.id && unique('#' + esc(el.id))) return '#' + esc(el.id);
    for (const a of ['name', 'data-testid', 'data-test', 'aria-label', 'placeholder']) {
      const v = el.getAttribute && el.getAttribute(a);
      if (!v || v.length > 60) continue;
      const sel = el.tagName.toLowerCase() + '[' + a + '="' + v.replace(/"/g, '\\"') + '"]';
      if (unique(sel)) return sel;
    }
    const parts = [];
    let cur = el;
    while (cur && cur.nodeType === 1 && parts.length < 6) {
      let part = cur.tagName.toLowerCase();
      if (cur.id) { parts.unshift('#' + esc(cur.id)); break; }
      const parent = cur.parentElement;
      if (parent) {
        const same = [...parent.children].filter(c => c.tagName === cur.tagName);
        if (same.length > 1) part += ':nth-of-type(' + (same.indexOf(cur) + 1) + ')';
      }
      parts.unshift(part);
      cur = cur.parentElement;
    }
    return parts.join(' > ');
  }
  window.__ic_cssPath = cssPath;

  const push = (a) => { a.t = Date.now(); rec.push(a); flushStore(); };

  document.addEventListener('click', (e) => {
    const sel = cssPath(e.target);
    if (!sel) return;
    const tag = e.target.tagName.toLowerCase();
    if (tag === 'input' || tag === 'textarea' || tag === 'select') return;  // focus noise
    push({type: 'click', selector: sel, tag: tag, text: (e.target.innerText || '').trim().slice(0, 40)});
  }, true);

  // Typed values are recorded in order, coalesced per field: the first
  // keystroke opens an entry, later keystrokes in the same run rewrite it.
  const openFill = new Map();
  document.addEventListener('input', (e) => {
    const el = e.target;
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute('type') || '').toLowerCase();
    if (tag === 'select' || type === 'checkbox' || type === 'radio' || type === 'file') return;
    const sel = cssPath(el);
    if (!sel) return;
    const open = openFill.get(sel);
    if (open && rec[rec.length - 1] === open.entry) {
      open.entry.value = el.value;
      flushStore();
      return;
    }
    const entry = {type: 'fill', selector: sel, value: el.value, inputType: type};
    push(entry);
    openFill.set(sel, {entry: entry});
  }, true);
  document.addEventListener('blur', (e) => {
    const sel = cssPath(e.target);
    if (sel) openFill.delete(sel);
  }, true);

  document.addEventListener('change', (e) => {
    const el = e.target;
    const sel = cssPath(el);
    if (!sel) return;
    if (el.type === 'checkbox' || el.type === 'radio') {
      push({type: 'check', selector: sel, checked: !!el.checked});
    } else if (el.tagName.toLowerCase() === 'select') {
      push({type: 'select', selector: sel, value: el.value});
    }
  }, true);

  document.addEventListener('blur', (e) => {
    const sel = cssPath(e.target);
    if (sel && pending.has(sel)) { push(pending.get(sel)); pending.delete(sel); }
  }, true);

  document.addEventListener('submit', (e) => {
    push({type: 'submit', selector: cssPath(e.target)});
  }, true);

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' || e.key === 'Tab' || e.key === 'Escape') {
      const sel = cssPath(e.target);
      openFill.delete(sel);
      push({type: 'press', key: e.key, selector: sel});
    }
  }, true);

  window.addEventListener('load', () => {
    push({type: 'nav', url: location.href});
  }, true);
  push({type: 'nav', url: location.href});
})();
"""


def install(page):
    page.cdp.call("Page.addScriptToEvaluateOnNewDocument", {
        "source": RECORDER_JS, "runImmediately": True}, session=page.session)


def drain(page):
    """Pull recorded actions out of the tab: heap, window.name, sessionStorage."""
    try:
        actions = page.evaluate("""() => {
            const PREFIX = '__ic_rec::';
            const out = [];
            const seen = new Set();
            const keyOf = (a) => a.t + '|' + a.type + '|' + (a.selector || a.url || '');
            const take = (list) => {
              (list || []).forEach(a => {
                const k = keyOf(a);
                if (seen.has(k)) return;
                seen.add(k);
                out.push(a);
              });
            };
            take(window.__ic_rec);
            try {
              const n = window.name || '';
              if (n.indexOf(PREFIX) === 0) take(JSON.parse(n.slice(PREFIX.length)));
            } catch (e) {}
            try { take(JSON.parse(sessionStorage.getItem('__ic_rec_store') || '[]')); } catch (e) {}
            out.sort((a, b) => a.t - b.t);
            if (window.__ic_rec) window.__ic_rec.length = 0;
            try {
              const n = window.name || '';
              if (n.indexOf(PREFIX) === 0) window.name = '';
            } catch (e) {}
            try { sessionStorage.removeItem('__ic_rec_store'); } catch (e) {}
            return out;
        }""") or []
        return actions
    except Exception:
        return []


def page_targets(cdp):
    try:
        infos = cdp.call("Target.getTargets").get("targetInfos", [])
    except Exception:
        return []
    return [t for t in infos
            if t.get("type") == "page" and not (t.get("url") or "").startswith("devtools://")]


class TabFollower(object):
    """Keeps the recorder attached when a click opens a new tab or window.

    Signup flows routinely hop: form on one origin, confirmation on another,
    mail client in a third tab. The recorder rides window.name inside a tab, so
    the trail follows the tab; this class makes sure we are looking at the right
    tab and that the recorder is installed in each new one.
    """

    def __init__(self, browser, page, logger=None):
        self.browser = browser
        self.page = page
        self.log = logger or (lambda m: None)
        self.seen = set([page.target_id])
        install(page)

    def sync(self):
        targets = page_targets(self.browser.cdp)
        if not targets:
            return self.page
        ids = [t["targetId"] for t in targets]
        current_alive = self.page is not None and self.page.target_id in ids
        fresh = [t for t in targets if t["targetId"] not in self.seen]
        if current_alive and not fresh:
            return self.page
        pick = fresh[-1] if fresh else targets[-1]
        if self.page is not None and pick["targetId"] == self.page.target_id:
            self.seen.add(pick["targetId"])
            return self.page
        try:
            from .page import Page
            page = Page.create(self.browser.cdp, url=None, profile=self.browser.profile_dir,
                               window=(1366, 900), target_id=pick["targetId"])
        except Exception as exc:
            self.log("tab follow failed: %s" % exc)
            return self.page
        self.seen.add(pick["targetId"])
        install(page)
        self.log("switched to tab: %s" % (pick.get("url") or "")[:80])
        self.page = page
        return page


def _looks_like(selector, words):
    return any(w in (selector or "").lower() for w in words)


def actions_to_steps(actions, variables=None):
    """Recorded actions -> flow steps. Values matching known variables become {{var}}."""
    variables = variables or {}
    steps = []
    last_fill = {}

    def seed(value):
        for key, real in variables.items():
            if real and value == real:
                return "{{%s}}" % key
        return value

    after_submit = False
    for a in actions:
        kind = a.get("type")
        if kind == "submit":
            after_submit = True
            continue
        if kind == "nav":
            url = a.get("url") or ""
            # Every nav between a submit and the next real action is the result
            # page (the browser often records it two or three times). Dropping
            # them keeps the flow replaying the signup instead of teleporting to
            # the success page. A nav after a link click is a real site hop and
            # stays in.
            if after_submit or not url or url.startswith("about:"):
                continue
            if steps and "goto" in steps[-1]:
                steps[-1]["goto"] = url
            else:
                steps.append({"goto": url})
            continue
        elif kind == "fill":
            sel = a.get("selector")
            value = a.get("value")
            if not sel or value is None:
                continue
            if a.get("inputType") == "password" and value and variables.get("password") == value:
                value = "{{password}}"
            else:
                value = seed(value)
            if last_fill.get(sel) == value:
                continue
            last_fill[sel] = value
            steps.append({"fill": {"selector": sel, "value": value}})
        elif kind == "check":
            steps.append({"check": {"selector": a["selector"], "checked": bool(a.get("checked"))}})
        elif kind == "select":
            steps.append({"select": {"selector": a["selector"], "value": a.get("value")}})
        elif kind == "click":
            steps.append({"click": a["selector"]})
        elif kind == "press" and a.get("key") in ("Enter", "Tab", "Escape"):
            steps.append({"press": a["key"]})
        after_submit = False
        # discard everything else

    # A field prefilled by the tool can arrive as several partial fills (the
    # focus/blur cycle splits the run). Keep the last fill per selector: on a
    # signup form a field is written once, and the last value is the real one.
    last_fill_index = {}
    for i, step in enumerate(steps):
        if "fill" in step:
            last_fill_index[step["fill"]["selector"]] = i
    deduped = []
    for i, step in enumerate(steps):
        if "fill" in step and last_fill_index.get(step["fill"]["selector"]) != i:
            continue
        deduped.append(step)

    # collapse duplicate steps produced by double-fired events
    cleaned = []
    for step in deduped:
        if cleaned and step == cleaned[-1] and "goto" not in step:
            continue
        cleaned.append(step)
    return cleaned


def split_steps_by_page(steps):
    """Split a recorded step list into page segments.

    A recorded session that walks portal -> form -> confirmation becomes three
    segments, each replayable on its own. Splitting happens on `goto`: a
    navigation starts a new page, everything after it belongs to that page.
    """
    pages = []
    current = []
    for step in steps:
        if "goto" in step and current:
            pages.append(current)
            current = [step]
        else:
            current.append(step)
    if current:
        pages.append(current)

    out = []
    for index, chunk in enumerate(pages, start=1):
        url = None
        for step in chunk:
            if "goto" in step:
                url = step["goto"]
                break
        out.append({"page": index, "url": url or "", "steps": chunk})
    return out


def _page_slug(url, index):
    try:
        from urllib.parse import urlsplit
        path = urlsplit(url or "").path.strip("/")
        slug = "".join(c if c.isalnum() else "-" for c in path)[:24].strip("-")
    except Exception:
        slug = ""
    return "p%d%s" % (index, ("-" + slug) if slug else "")


def write_page_session(flows_dir, name, steps, meta=None):
    """Write a page-split session: one manifest + one flow per page.

    flows/<name>.json        manifest, `steps` holds the flattened chain so any
                             existing runner can replay it in one go
    flows/<name>.pN.json     that page alone, for fixing/replaying piecemeal
    """
    import json as _json
    import os as _os
    base = name[:-5] if name.endswith(".json") else name
    segments = split_steps_by_page(steps)
    written = []
    page_entries = []
    for seg in segments:
        slug = _page_slug(seg["url"], seg["page"])
        page_name = "%s.%s.json" % (base, slug)
        flow = {
            "_generated": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "_page": seg["page"],
            "_todo": [],
            "window": [1366, 900],
            "steps": seg["steps"],
            "verify": {"js": ["document.body.innerText.length > 0"]},
        }
        with open(_os.path.join(flows_dir, page_name), "w", encoding="utf-8") as fh:
            _json.dump(flow, fh, indent=2, ensure_ascii=False)
        written.append(page_name)
        page_entries.append({"page": seg["page"], "url": seg["url"],
                             "flow": page_name, "steps": len(seg["steps"])})

    manifest = {
        "kind": "pages",
        "_generated": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "_note": "recorded page by page; replay with: run.py run -f this.json",
        "window": [1366, 900],
        "pages": page_entries,
        "steps": [step for seg in segments for step in seg["steps"]],
        "verify": {"js": ["document.body.innerText.length > 0"]},
    }
    if meta:
        manifest.update(meta)
    with open(_os.path.join(flows_dir, base + ".json"), "w", encoding="utf-8") as fh:
        _json.dump(manifest, fh, indent=2, ensure_ascii=False)
    return {"name": base + ".json", "pages": page_entries, "page_files": written}


def wait_enter(prompt="press Enter when done (or Ctrl-C to abort): "):
    try:
        sys.stdout.write(prompt)
        sys.stdout.flush()
    except Exception:
        pass
    try:
        return input()
    except (EOFError, KeyboardInterrupt):
        return None


def stdin_ready():
    """True only for a real interactive terminal: a redirected stdin must never
    count as the operator pressing Enter."""
    try:
        if not sys.stdin or not sys.stdin.isatty():
            return False
        ready, _, _ = select.select([sys.stdin], [], [], 0)
        return bool(ready)
    except (OSError, ValueError):
        return False


def human_gate(page, prompt=None, until_js=None, timeout=900.0, poll=0.4):
    """Hand control to the operator; return when the condition holds or Enter is pressed."""
    try:
        page.cdp.call("Page.bringToFront", {}, session=page.session)
    except Exception:
        pass
    if prompt:
        tail = " or when the condition is met" if until_js else ""
        sys.stderr.write("\n[human] %s\n[human] the flow resumes when you press Enter%s\n"
                         % (prompt, tail))
        sys.stderr.flush()
    deadline = time.time() + timeout
    while time.time() < deadline:
        if until_js:
            try:
                if page.evaluate(until_js):
                    return "condition"
            except Exception:
                pass
        if stdin_ready():
            try:
                sys.stdin.readline()
            except Exception:
                pass
            return "enter"
        time.sleep(poll)
    return "timeout"


class ManualSession(object):
    """One browser window, one account, human at the controls."""

    def __init__(self, browser, page, account, out_dir="out", logger=None):
        self.browser = browser
        self.page = page
        self.tabs = TabFollower(browser, page,
                                logger=(logger or (lambda m: sys.stderr.write(m + "\n"))))
        self.account = account
        self.out_dir = out_dir
        self.log = logger or (lambda m: sys.stderr.write(m + "\n"))

    def prefill(self, selector_map=None):
        selector_map = selector_map or self.account.get("_selectors") or {}
        email_sel = selector_map.get("email") or self.account.get("email_selector")
        pw_sel = selector_map.get("password") or self.account.get("password_selector")
        if email_sel:
            try:
                self.page.fill(email_sel, self.account["email"])
            except Exception as exc:
                self.log("prefill email failed: %s" % exc)
        if pw_sel and self.account.get("password"):
            try:
                self.page.fill(pw_sel, self.account["password"])
            except Exception as exc:
                self.log("prefill password failed: %s" % exc)

    def run(self, record=False, flow_out=None, page_split=False):
        actions = []
        self.log("\n=== %s ===" % self.account["email"])
        self.log("profile: %s" % self.browser.profile_dir)
        if self.account.get("password"):
            self.log("password: %s" % self.account["password"])
        self.log("do the signup in that window. Enter = saved & next, 's' = skip, 'q' = quit")
        while True:
            line = wait_enter("> ")
            if line is None:
                return None
            line = line.strip().lower()
            if line == "q":
                return {"action": "quit"}
            if line == "s":
                return {"action": "skip"}
            break

        if record:
            page = self.tabs.sync()
            actions = drain(page)
            steps = actions_to_steps(actions, variables={
                "email": self.account["email"],
                "password": self.account.get("password"),
            })
            if flow_out and page_split:
                import os as _os
                flows_dir = _os.path.dirname(_os.path.abspath(flow_out)) or "."
                _os.makedirs(flows_dir, exist_ok=True)
                info = write_page_session(flows_dir, _os.path.basename(flow_out), steps,
                                          meta={"_recorded_from": self.account["email"]})
                self.log("recorded %d actions -> %s (%d pages, %d steps): %s"
                         % (len(actions), info["name"], len(info["pages"]),
                            len(steps), ", ".join(p["flow"] for p in info["pages"])))
                flow_out = None
            if flow_out:
                flow = {
                    "_generated": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "_recorded_from": self.account["email"],
                    "_note": "recorded by hand, replay with: run.py run -f this.json",
                    "window": [1366, 900],
                    "steps": steps,
                    "verify": {"js": ["document.body.innerText.length > 0"]},
                }
                directory = os.path.dirname(os.path.abspath(flow_out))
                if directory:
                    os.makedirs(directory, exist_ok=True)
                with open(flow_out, "w", encoding="utf-8") as fh:
                    json.dump(flow, fh, indent=2, ensure_ascii=False)
                self.log("recorded %d actions -> %s (%d steps)" % (len(actions), flow_out, len(steps)))
        return {"action": "ok", "actions": len(actions)}
