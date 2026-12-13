"""chrome_ctl.inspect -- derive a flow from the live page.

Opens the target in a real profile, scans every field it can reach (main frame
plus same-origin iframes), builds a unique CSS selector for each, classifies
them (email / password / confirm / code / checkbox / submit), detects the
captcha flavour, and emits a draft flow JSON you then correct by hand.

Interactive: press Enter to re-scan after navigating deeper (SPA signup wizards).
Auto: one scan, write the file, exit.
"""

import json
import os
import time

SCAN_JS = r"""
() => {
  const out = {url: location.href, title: document.title, fields: [], captcha: null, notes: []};

  const esc = (s) => (window.CSS && CSS.escape) ? CSS.escape(s) : String(s).replace(/([^\w-])/g, '\\$1');

  function unique(sel) {
    try { return document.querySelectorAll(sel).length === 1; } catch (e) { return false; }
  }

  function cssPath(el) {
    if (el.id && unique('#' + esc(el.id))) return '#' + esc(el.id);
    const attrs = ['name', 'data-testid', 'data-test', 'data-qa', 'aria-label', 'placeholder', 'type'];
    for (const a of attrs) {
      const v = el.getAttribute(a);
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

  function visible(el) {
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && st.visibility !== 'hidden' && st.display !== 'none'
           && st.opacity !== '0';
  }

  function classify(el) {
    const type = (el.getAttribute('type') || '').toLowerCase();
    const blob = [el.getAttribute('name'), el.id, el.getAttribute('placeholder'),
                  el.getAttribute('autocomplete'), el.getAttribute('aria-label')]
                 .filter(Boolean).join(' ').toLowerCase();
    if (type === 'password') {
      if (/confirm|repeat|again|retype/.test(blob)) return 'password_confirm';
      return 'password';
    }
    if (type === 'email' || /e-?mail/.test(blob)) return 'email';
    if (/otp|code|token|verif/.test(blob) && type !== 'checkbox') return 'code';
    if (/first|given|fname/.test(blob)) return 'first_name';
    if (/last|surname|family|lname/.test(blob)) return 'last_name';
    if (/user|login|handle|nick/.test(blob)) return 'username';
    if (/phone|mobile|tel/.test(blob)) return 'phone';
    if (type === 'checkbox' || type === 'radio') {
      return /terms|agree|privacy|policy|consent/.test(blob) ? 'consent' : 'checkbox';
    }
    return 'text';
  }

  function scan(root, depth) {
    if (!root || depth > 3) return;
    const nodes = root.querySelectorAll('input, select, textarea, button, [role=button], a[role=button]');
    for (const el of nodes) {
      if (el.disabled) continue;
      const tag = el.tagName.toLowerCase();
      const type = (el.getAttribute('type') || (tag === 'button' ? 'button' : '')).toLowerCase();
      const isButton = tag === 'button' || el.getAttribute('role') === 'button';
      const item = {
        selector: cssPath(el),
        tag: tag,
        type: type,
        visible: visible(el),
        frame_depth: depth,
        text: (el.innerText || el.value || '').trim().slice(0, 60),
        name: el.getAttribute('name') || '',
        placeholder: el.getAttribute('placeholder') || '',
        autocomplete: el.getAttribute('autocomplete') || '',
        kind: isButton ? 'button' : classify(el),
      };
      if (isButton) {
        const label = (item.text || item.name || '').toLowerCase();
        item.kind = /sign ?up|create|register|join|submit|continue|next|get started/
          .test(label) ? 'submit' : 'button';
      }
      if (type === 'hidden') item.kind = 'hidden';
      out.fields.push(item);
    }
    const frames = root.querySelectorAll ? root.querySelectorAll('iframe, frame') : [];
    for (const f of frames) {
      let doc = null;
      try { doc = f.contentDocument; } catch (e) { continue; }
      if (!doc) { out.notes.push('cross-origin iframe skipped: ' + (f.src || 'srcdoc')); continue; }
      scan(doc, depth + 1);
    }
  }
  scan(document, 0);

  const html = document.documentElement.outerHTML;
  const captchas = [
    ['recaptcha_v2', ['.g-recaptcha', 'iframe[src*="recaptcha/api2"]', 'iframe[src*="recaptcha/enterprise"]']],
    ['hcaptcha', ['.h-captcha', 'iframe[src*="hcaptcha.com"]']],
    ['turnstile', ['.cf-turnstile', 'iframe[src*="challenges.cloudflare.com"]']],
  ];
  for (const [kind, sels] of captchas) {
    const hit = sels.map(s => document.querySelector(s)).find(Boolean);
    if (hit) {
      let sitekey = hit.getAttribute('data-sitekey');
      if (!sitekey && hit.src) {
        const m = hit.src.match(/(?:render|sitekey)=([\w-]{10,})/);
        sitekey = m ? m[1] : null;
      }
      if (!sitekey) {
        const m = html.match(/data-sitekey=["']([^"']+)["']/) || html.match(/sitekey["']?\s*[:=]\s*["']([\w-]{20,})["']/);
        sitekey = m ? m[1] : null;
      }
      out.captcha = {kind: kind, sitekey: sitekey};
      break;
    }
  }
  if (!out.captcha && /cf-chl|Just a moment|Checking your browser/i.test(html)) {
    out.captcha = {kind: 'cloudflare_challenge', sitekey: null};
    out.notes.push('Cloudflare interstitial: needs a real browser session, not a solver token.');
  }
  return out;
}
"""


def scan(page):
    return page.evaluate(SCAN_JS)


def _pick(fields, kind, visible_only=True):
    for f in fields:
        if f["kind"] == kind and (f["visible"] or not visible_only):
            return f
    return None


def draft_flow(report, signup_url, email_placeholder=True):
    fields = report.get("fields", [])
    steps = [{"goto": signup_url}, {"sleep": [1.0, 2.2]}]
    todo = []

    cookie = [f["selector"] for f in fields if f["kind"] == "button"
              and any(k in (f["text"] or "").lower() + (f["name"] or "").lower()
                      for k in ("accept", "agree", "allow", "got it"))]
    if cookie:
        steps.append({"try": [{"click": cookie[0]}]})

    email = _pick(fields, "email")
    password = _pick(fields, "password")
    confirm = _pick(fields, "password_confirm")
    consent = _pick(fields, "consent")
    first = _pick(fields, "first_name")
    last = _pick(fields, "last_name")
    username = _pick(fields, "username")
    phone = _pick(fields, "phone")

    if email:
        steps.append({"wait": {"selector": email["selector"], "timeout": 30}})
        steps.append({"scroll_through": 1})
        steps.append({"fill": {"selector": email["selector"], "value": "{{email}}"}})
    else:
        todo.append("no email field found — the form may load on a later step or live in a cross-origin iframe")

    if password:
        steps.append({"fill": {"selector": password["selector"], "value": "{{password}}"}})
    if confirm:
        steps.append({"fill": {"selector": confirm["selector"], "value": "{{password}}"}})
    if first:
        steps.append({"fill": {"selector": first["selector"], "value": {"generate": "name"}}})
    if last:
        steps.append({"fill": {"selector": last["selector"], "value": "Tran"}})
    if username:
        steps.append({"fill": {"selector": username["selector"], "value": "{{username}}"}})
    if phone:
        steps.append({"try": [{"fill": {"selector": phone["selector"], "value": "{{phone}}"}}]})
        todo.append("phone field needs a real number — add a `phone` variable or delete the step")
    if consent:
        steps.append({"check": {"selector": consent["selector"], "checked": True}})

    captcha = report.get("captcha")
    if captcha and captcha.get("kind") in ("recaptcha_v2", "hcaptcha", "turnstile"):
        step = {"kind": captcha["kind"], "url": signup_url}
        if captcha.get("sitekey"):
            step["sitekey"] = captcha["sitekey"]
        steps.append({"captcha": step})
    elif captcha and captcha.get("kind") == "cloudflare_challenge":
        todo.append("Cloudflare challenge present: solve it with a real session before running the batch")

    submit = _pick(fields, "submit")
    if submit:
        steps.append({"click": submit["selector"]})
    else:
        todo.append("no submit button matched — add {\"click\": \"<selector>\"} manually")

    steps.append({"wait_text": {"text": "verify", "timeout": 45}})
    todo.append("replace the wait_text above with the string the site actually shows after submit")

    code = _pick(fields, "code")
    if code:
        steps.append({"mail_code": {"timeout": 240, "save": "code"}})
        steps.append({"wait": {"selector": code["selector"], "timeout": 30}})
        steps.append({"fill": {"selector": code["selector"], "value": "{{code}}"}})
        steps.append({"click": submit["selector"] if submit else "button[type='submit']"})
    else:
        todo.append("no code field on this page — the confirmation may land in the same form later")

    steps.append({"screenshot": "draft-{{index}}.png"})

    flow = {
        "_generated": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "_source_url": report.get("url"),
        "_todo": todo,
        "window": [1366, 900],
        "language": "en-US",
        "steps": steps,
    }
    if email_placeholder:
        flow["mailbox"] = {"type": "imap", "host": "mail.yourdomain.test", "port": 993,
                           "user": "catchall@yourdomain.test", "password": "imap-password"}
    flow["verify"] = {"js": ["document.body.innerText.length > 0"]}
    return flow


def summarize(report):
    lines = []
    lines.append("url:   %s" % report.get("url"))
    lines.append("title: %s" % report.get("title"))
    visible = [f for f in report.get("fields", []) if f["visible"]]
    for f in visible:
        lines.append("  %-16s %-46s %s" % (
            f["kind"], f["selector"][:46],
            (f["placeholder"] or f["text"] or f["name"] or "")[:34]))
    hidden = [f for f in report.get("fields", []) if not f["visible"]]
    if hidden:
        lines.append("  (%d off-screen fields not listed)" % len(hidden))
    captcha = report.get("captcha")
    if captcha:
        lines.append("captcha: %s sitekey=%s" % (captcha.get("kind"), captcha.get("sitekey")))
    for note in report.get("notes", []):
        lines.append("note:  %s" % note)
    return "\n".join(lines)


def interactive(page, signup_url, out_path, logger=print):
    while True:
        report = scan(page)
        logger("")
        logger(summarize(report))
        logger("")
        logger("[enter] rescan   [w] write %s   [q] quit" % out_path)
        try:
            choice = input("> ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            return None
        if choice == "q":
            return None
        if choice == "w":
            flow = draft_flow(report, signup_url)
            directory = os.path.dirname(os.path.abspath(out_path))
            if directory:
                os.makedirs(directory, exist_ok=True)
            with open(out_path, "w", encoding="utf-8") as fh:
                json.dump(flow, fh, indent=2, ensure_ascii=False)
            logger("wrote %s (%d steps, %d todo)" % (out_path, len(flow["steps"]), len(flow["_todo"])))
            return flow
