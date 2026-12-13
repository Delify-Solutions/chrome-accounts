"""chrome_ctl.humanize -- trusted input at human speed.

Everything goes through Input.dispatchKeyEvent / Input.dispatchMouseEvent, so
the page receives isTrusted events with real keycodes, real bezier pointer
travel and per-character timing. No element.click(), no insertText by default:
both leave event-shaped holes that behavioural scoring picks up.
"""

import math
import random
import time

# --- key table -------------------------------------------------------

_LETTER_VK = {}
for _i, _c in enumerate("abcdefghijklmnopqrstuvwxyz"):
    _LETTER_VK[_c] = (65 + _i, "Key" + _c.upper())
for _i, _c in enumerate("0123456789"):
    _LETTER_VK[_c] = (48 + _i, "Digit" + _c)

_SHIFTED = {
    "!": ("Digit1", 49), "@": ("Digit2", 50), "#": ("Digit3", 51), "$": ("Digit4", 52),
    "%": ("Digit5", 53), "^": ("Digit6", 54), "&": ("Digit7", 55), "*": ("Digit8", 56),
    "(": ("Digit9", 57), ")": ("Digit0", 48), "_": ("Minus", 189), "+": ("Equal", 187),
    "{": ("BracketLeft", 219), "}": ("BracketRight", 221), "|": ("Backslash", 220),
    ":": ("Semicolon", 186), '"': ("Quote", 222), "<": ("Comma", 188), ">": ("Period", 190),
    "?": ("Slash", 191), "~": ("Backquote", 192),
}

_PLAIN = {
    " ": ("Space", 32), "-": ("Minus", 189), "=": ("Equal", 187), "[": ("BracketLeft", 219),
    "]": ("BracketRight", 221), "\\": ("Backslash", 220), ";": ("Semicolon", 186),
    "'": ("Quote", 222), ",": ("Comma", 188), ".": ("Period", 190), "/": ("Slash", 191),
    "`": ("Backquote", 192),
}

_NAMED = {
    "Enter": (13, "Enter", "\r"),
    "Tab": (9, "Tab", "\t"),
    "Backspace": (8, "Backspace", None),
    "Escape": (27, "Escape", None),
    "ArrowLeft": (37, "ArrowLeft", None),
    "ArrowUp": (38, "ArrowUp", None),
    "ArrowRight": (39, "ArrowRight", None),
    "ArrowDown": (40, "ArrowDown", None),
    "Delete": (46, "Delete", None),
    "Home": (36, "Home", None),
    "End": (35, "End", None),
    "PageUp": (33, "PageUp", None),
    "PageDown": (34, "PageDown", None),
}

MOD_SHIFT = 8


def key_payload(ch):
    """char -> (key, code, vk, text, modifiers)"""
    if ch in _NAMED:
        vk, code, text = _NAMED[ch]
        return ch, code, vk, text, 0
    if ch in _LETTER_VK:
        vk, code = _LETTER_VK[ch]
        upper = ch.isupper()
        return ch, code, vk, ch, MOD_SHIFT if upper else 0
    if ch in _SHIFTED:
        code, vk = _SHIFTED[ch]
        return ch, code, vk, ch, MOD_SHIFT
    if ch in _PLAIN:
        code, vk = _PLAIN[ch]
        return ch, code, vk, ch, 0
    if ord(ch) < 128:
        return ch, "", 0, ch, 0
    # non-ascii (vietnamese, etc): let the browser compose it
    return ch, "", 0, ch, 0


# --- element geometry -------------------------------------------------

_RECT_JS = r"""
(sel) => {
  function rectOf(el) {
    const r = el.getBoundingClientRect();
    return {x: r.x, y: r.y, w: r.width, h: r.height, tag: el.tagName,
            visible: r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== 'hidden'
                     && getComputedStyle(el).display !== 'none'};
  }
  function search(doc, ox, oy, depth) {
    if (!doc || depth > 4) return null;
    let el = null;
    try { el = doc.querySelector(sel); } catch (e) { return null; }
    if (el) {
      const r = rectOf(el);
      return {x: r.x + ox, y: r.y + oy, w: r.w, h: r.h, tag: r.tag, visible: r.visible};
    }
    const frames = doc.querySelectorAll('iframe, frame');
    for (const f of frames) {
      let sub = null;
      try { sub = f.contentDocument; } catch (e) { continue; }
      if (!sub) continue;
      const fr = f.getBoundingClientRect();
      const hit = search(sub, ox + fr.x, oy + fr.y, depth + 1);
      if (hit) return hit;
    }
    return null;
  }
  return search(document, 0, 0, 0);
}
"""


def element_rect(page, selector, scroll=True):
    if scroll:
        page.evaluate(
            r"""
            (sel) => {
              function find(doc, depth) {
                if (!doc || depth > 4) return null;
                let el = null;
                try { el = doc.querySelector(sel); } catch (e) { return null; }
                if (el) return el;
                for (const f of doc.querySelectorAll('iframe, frame')) {
                  let sub = null;
                  try { sub = f.contentDocument; } catch (e) { continue; }
                  const hit = find(sub, depth + 1);
                  if (hit) return hit;
                }
                return null;
              }
              const el = find(document, 0);
              if (el) el.scrollIntoView({block: 'center', inline: 'center', behavior: 'instant'});
              return !!el;
            }
            """, selector)
        time.sleep(random.uniform(0.05, 0.12))
    return page.evaluate(_RECT_JS, selector)


# --- mouse ------------------------------------------------------------

def _bezier(p0, p1, p2, p3, t):
    u = 1 - t
    x = u ** 3 * p0[0] + 3 * u ** 2 * t * p1[0] + 3 * u * t ** 2 * p2[0] + t ** 3 * p3[0]
    y = u ** 3 * p0[1] + 3 * u ** 2 * t * p1[1] + 3 * u * t ** 2 * p2[1] + t ** 3 * p3[1]
    return x, y


def move_to(page, x, y, duration=None, steps=None):
    start = getattr(page, "mouse_pos", None) or (10.0, 60.0)
    dist = math.hypot(x - start[0], y - start[1])
    if steps is None:
        steps = max(6, min(38, int(dist / 14) + random.randint(3, 9)))
    if duration is None:
        duration = min(0.85, 0.12 + dist / 2600.0) * random.uniform(0.8, 1.25)
    c1 = (start[0] + (x - start[0]) * random.uniform(0.15, 0.4) + random.uniform(-38, 38),
          start[1] + (y - start[1]) * random.uniform(0.05, 0.3) + random.uniform(-34, 34))
    c2 = (start[0] + (x - start[0]) * random.uniform(0.6, 0.88) + random.uniform(-28, 28),
          start[1] + (y - start[1]) * random.uniform(0.7, 0.95) + random.uniform(-24, 24))
    for i in range(1, steps + 1):
        t = i / float(steps)
        px, py = _bezier(start, c1, c2, (x, y), t)
        page.cdp.call("Input.dispatchMouseEvent", {
            "type": "mouseMoved", "x": px, "y": py, "button": "none",
            "buttons": 0, "clickCount": 0, "timestamp": time.time(),
        }, session=page.session)
        page.mouse_pos = (px, py)
        time.sleep(duration / steps * random.uniform(0.7, 1.3))
    page.mouse_pos = (x, y)


def click_at(page, x, y, button="left", clicks=1, pre_pause=True):
    move_to(page, x, y)
    if pre_pause:
        time.sleep(random.uniform(0.06, 0.24))
    for n in range(1, clicks + 1):
        page.cdp.call("Input.dispatchMouseEvent", {
            "type": "mousePressed", "x": x, "y": y, "button": button,
            "buttons": 1 if button == "left" else 2, "clickCount": n, "timestamp": time.time(),
        }, session=page.session)
        time.sleep(random.uniform(0.04, 0.11))
        page.cdp.call("Input.dispatchMouseEvent", {
            "type": "mouseReleased", "x": x, "y": y, "button": button,
            "buttons": 0, "clickCount": n, "timestamp": time.time(),
        }, session=page.session)
        if n < clicks:
            time.sleep(random.uniform(0.05, 0.13))


def click(page, selector, scroll=True, clicks=1, jitter=True):
    rect = element_rect(page, selector, scroll=scroll)
    if not rect:
        raise LookupError("selector not found: %s" % selector)
    x = rect["x"] + rect["w"] / 2.0
    y = rect["y"] + rect["h"] / 2.0
    if jitter:
        x += random.uniform(-rect["w"] * 0.22, rect["w"] * 0.22)
        y += random.uniform(-rect["h"] * 0.18, rect["h"] * 0.18)
    click_at(page, x, y, clicks=clicks)
    return rect


def hover(page, selector):
    rect = element_rect(page, selector)
    if not rect:
        raise LookupError("selector not found: %s" % selector)
    move_to(page, rect["x"] + rect["w"] / 2.0, rect["y"] + rect["h"] / 2.0)
    return rect


def scroll(page, delta_y=600, x=None, y=None, times=1):
    x = x if x is not None else random.uniform(400, 800)
    y = y if y is not None else random.uniform(300, 600)
    for _ in range(times):
        page.cdp.call("Input.dispatchMouseEvent", {
            "type": "mouseWheel", "x": x, "y": y, "deltaX": 0,
            "deltaY": delta_y * random.uniform(0.85, 1.15),
            "timestamp": time.time(),
        }, session=page.session)
        time.sleep(random.uniform(0.25, 0.65))


def idle_moves(page, seconds=1.0):
    end = time.time() + seconds
    while time.time() < end:
        x = random.uniform(120, 900)
        y = random.uniform(120, 620)
        move_to(page, x, y, duration=random.uniform(0.18, 0.4))
        time.sleep(random.uniform(0.1, 0.35))


# --- keyboard ---------------------------------------------------------

def _dispatch_key(page, key, code, vk, text, modifiers, hold=None):
    base = {
        "key": key, "code": code, "windowsVirtualKeyCode": vk,
        "nativeVirtualKeyCode": vk, "modifiers": modifiers, "timestamp": time.time(),
    }
    if text:
        down = dict(base, type="keyDown", text=text, unmodifiedText=text)
    else:
        down = dict(base, type="rawKeyDown")
    page.cdp.call("Input.dispatchKeyEvent", down, session=page.session)
    time.sleep(hold if hold is not None else random.uniform(0.008, 0.035))
    page.cdp.call("Input.dispatchKeyEvent",
                  dict(base, type="keyUp", timestamp=time.time()), session=page.session)


def press(page, key_name):
    key, code, vk, text, mods = key_payload(key_name)
    _dispatch_key(page, key, code, vk, text, mods)


def type_text(page, text, min_delay=0.055, max_delay=0.19, typo_rate=0.02, tab_burst=False):
    """Character-by-character with human rhythm, occasional slip + backspace."""
    for idx, ch in enumerate(text):
        if not tab_burst and random.random() < typo_rate and ch.isalnum() and len(text) > 3:
            wrong = random.choice("qwertyuiopasdfghjklzxcvbnm")
            if wrong != ch:
                k, c, v, t, m = key_payload(wrong)
                _dispatch_key(page, k, c, v, t, m)
                time.sleep(random.uniform(0.08, 0.22))
                _dispatch_key(page, "Backspace", "Backspace", 8, None, 0)
                time.sleep(random.uniform(0.06, 0.15))
        k, c, v, t, m = key_payload(ch)
        _dispatch_key(page, k, c, v, t, m)
        if idx < len(text) - 1:
            delay = random.uniform(min_delay, max_delay)
            if random.random() < 0.06:
                delay += random.uniform(0.25, 0.7)
            time.sleep(delay)


def type_into(page, selector, text, clear=True, scroll=True):
    click(page, selector, scroll=scroll)
    time.sleep(random.uniform(0.08, 0.2))
    if clear:
        clear_field(page)
    type_text(page, text)


def clear_field(page):
    page.cdp.call("Input.dispatchKeyEvent", {
        "type": "rawKeyDown", "key": "a", "code": "KeyA", "windowsVirtualKeyCode": 65,
        "nativeVirtualKeyCode": 65, "modifiers": 4, "timestamp": time.time(),
        "commands": ["selectAll"],
    }, session=page.session)
    page.cdp.call("Input.dispatchKeyEvent", {
        "type": "keyUp", "key": "a", "code": "KeyA", "windowsVirtualKeyCode": 65,
        "nativeVirtualKeyCode": 65, "modifiers": 4, "timestamp": time.time(),
    }, session=page.session)
    time.sleep(0.08)
    _dispatch_key(page, "Backspace", "Backspace", 8, None, 0)
    time.sleep(0.05)


def scroll_through(page, rounds=3):
    """Read-the-page behaviour before submitting: lets scroll-depth scoring pass."""
    for _ in range(rounds):
        scroll(page, delta_y=random.uniform(320, 700))
        time.sleep(random.uniform(0.4, 1.1))
    scroll(page, delta_y=-random.uniform(200, 520))
