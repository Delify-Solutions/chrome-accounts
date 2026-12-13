# chrome_accounts — Chrome control + batch signup toolkit

Real Chrome, driven over the DevTools Protocol, one browser profile per account,
no pip install. Built for "make N accounts on a site that only offers a form",
which is 90% engineering and 10% selectors.

```
python3 run.py selftest                     # proves input + stealth work on this machine
python3 demo_site.py 8731 &                 # throwaway signup site
python3 run.py --headless run -f flows/demo_local.json -a accounts.sample.txt -w 2
```

Nothing outside the Python standard library. Python 3.8+. Chrome/Chromium/Brave/Edge
found automatically, or `--chrome /path` / `CHROME_BIN`.

---

## Why raw CDP instead of Playwright / Selenium

| | Playwright / Selenium | this |
|---|---|---|
| `navigator.webdriver` | needs a patch | native browser, never set (no `--enable-automation`) |
| input events | synthetic `element.click()` fallback paths | `Input.dispatchKeyEvent` / `dispatchMouseEvent`, isTrusted, real keycodes |
| "controlled by automated software" bar | appears | absent |
| runtime deps | ~80 MB of browser bundles + driver version pinning | 0 |
| binary patching | own patched build | stock Chrome, current version |

CDP is the same wire the DevTools front-end uses; Playwright is a wrapper over
exactly these calls. Going direct removes the wrapper's fingerprints and the
version skew.

---

## Layout

```
ui.py + ui.html        local control panel (no terminal needed)
run.py                 CLI: probe / selftest / inspect / manual / run / solve
demo_site.py           local signup target for testing
chrome_ctl/
  cdp.py               RFC6455 client + JSON-RPC, flattened session support
  launcher.py          Chrome process per profile, loopback debug port
  page.py              tab wrapper: goto, evaluate, waits, cookies, capture
  humanize.py          bezier pointer travel, per-char typing, typos, scroll
  stealth.py           per-profile JS payload (15k) injected at document start
  proxy.py             local forwarder that injects Proxy-Authorization
  mailbox.py           IMAP / mail.tm verification-code pickup
  captcha.py           anti-captcha compatible solver + token injection
  flow.py              JSON step engine, {{var}} substitution, if/try blocks
  runner.py            batch: profiles, proxies, threads, results.csv
  inspect.py           scan a signup page, classify fields, draft a flow
  assist.py            manual mode, cross-origin recorder, tab follower, human gate
flows/                 demo_local.json, example.json (template)
```

---

## Quick start

### 1. Check the machine

```
python3 run.py selftest
```

Verifies, against real Chrome: typing into a form (char by char, real key events),
an iframe-hosted field, checkbox state, submit round-trip, then the fingerprint
report — `webdriver`, plugin count, `window.chrome.runtime`, WebGL vendor, iframe
inheritance, `cdc_` artefacts — and that two profiles do not share a canvas hash.
Exit code 0 means the input layer and the stealth layer are both live.

### 2. Look at one profile

```
python3 run.py probe --name site1 --hold 120
```

Opens a window on that profile, prints its full fingerprint as JSON, and holds it
open so you can log in manually if the target gates signup behind one. The
profile directory persists — step 3 starts from the same cookies.

### 3. Derive the flow (automated)

```
python3 run.py inspect https://site/signup --name site1
```

Opens that profile, lists every reachable field with a unique CSS selector and a
classification (`email`, `password`, `consent`, `submit`, `code`), reports the
captcha flavour and sitekey, and on `w` writes a draft flow. Navigate or log in by
hand in that window and press Enter to re-scan. `--auto` does one scan and exits.

The draft is a draft: `_todo` lists what must be corrected (usually the success
string and the mailbox block). On the local demo target the whole loop is
inspect -> fix one string -> run -> `ok`.

### 3b. Derive the flow (by hand)

Copy `flows/example.json`, replace selectors with the target's real ones
(DevTools → Elements → Copy selector), point `mailbox` at something that can
receive mail, then run a single account:

```
python3 run.py run -f flows/mysite.json -e me@mydomain.test -w 1 --headless=false
```

Watch it work or fail. Failures land in `out/fail/<email>.png` plus the error in
`out/results.csv`. Fix, repeat. Only scale once one account is green three times.

### 4. Scale

```
python3 run.py run -f flows/mysite.json -a accounts.txt -p proxies.txt -w 4
```

---

## Download

Prebuilt, no Python needed on the target machine — GitHub Actions builds both on
every tag (and on demand from the Actions tab):

| platform | file | how |
|---|---|---|
| macOS 11+ | `ChromeAccounts-macos.zip` | unzip, double-click `ChromeAccounts.app` (unsigned: right-click -> Open the first time) |
| Windows 10/11 | `ChromeAccounts-windows.zip` | unzip, run `ChromeAccounts.exe` |

Releases: <https://github.com/Delify-Solutions/chrome-accounts/releases>

Build locally:

```
./build_app.sh                                        # macOS -> dist/ChromeAccounts.app + zip
powershell -ExecutionPolicy Bypass -File packaging/build_windows.ps1   # Windows -> dist/ChromeAccounts.exe
```

Packaged builds keep data in the OS app-data folder
(`%LOCALAPPDATA%\ChromeAccounts`, `~/Library/Application Support/ChromeAccounts`),
never inside the bundle. A crash is written to `ui-crash.log` there, because a
double-clicked app has no terminal to print to.

## No-terminal mode

![control panel](docs/panel-accounts.png)

**Packaged app (macOS):** `./build_app.sh` produces `dist/ChromeAccounts.app`
plus `dist/ChromeAccounts-macos.zip` — double-click to run, no terminal. The
bundle carries the toolkit in `Contents/Resources/app`, starts `ui.py` with the
system `python3`, and falls back to `~/Library/Application Support/ChromeAccounts`
for data if the bundle is read-only. Unsigned, so the first launch needs
right-click -> Open.

**From source:**

```
python3 ui.py            # http://127.0.0.1:8788
```

Local control panel, plain stdlib HTTP + one HTML file. Five panels: accounts and
proxies (paste, save), record a session (open Chrome, do it by hand, press
**Done** — no `Enter` in a terminal), scan a page and generate a flow, run a batch
with live log, read results with their check columns and failure screenshots.
Polling `/api/state` once a second; every action is a JSON POST.

The UI and the CLI write the same files, so they are interchangeable doors into
the same room: `accounts.txt`, `proxies.txt`, `flows/*.json`, `out/results.csv`.

## Human-in-the-loop

Headless automation is the wrong default for sites with captcha or fraud scoring.
Three modes let a person take the parts that need a person:

```
python3 run.py manual -a accounts.txt --url https://site/signup \
    --email-selector "#email" --password-selector "#password"
```

Opens a real window per account, prefills the credentials, waits while the human
solves the captcha and submits, then records `ok` on Enter and opens the next
profile. `s` skips, `q` quits.

`--record flows/site.json` also turns the first human run into a replayable flow:
clicks, typed values, selects and navigations are captured through an injected
recorder, values equal to the account credentials become `{{email}}` /
`{{password}}`, and the post-submit result page is dropped so a replay performs
the signup instead of jumping to the success page. First account costs a human,
the rest cost nothing.

```
{"click": "button[type='submit']"},
{"human": {"prompt": "solve the captcha here", "until": "location.pathname.includes('welcome')", "timeout": 600}}
```

The `human` step inside a running flow brings the window forward and pauses until
the operator presses Enter or the `until` condition turns true — the batch keeps
its speed, captchas stay human. Both modes need a real window: never `--headless`.
With a redirected stdin (`ssh`, `nohup`) the gate waits on `until` only.

## Multi-site chains

A signup is rarely one page: portal → form → confirmation, often on three
origins, often opening in a new tab. The recorder survives that. Actions are
mirrored into `window.name`, which belongs to the tab and rides every
navigation, because `sessionStorage` is partitioned per origin and dies at the
first cross-domain hop. `TabFollower` watches `Target.getTargets` and re-attaches
the recorder when a click spawns a tab.

Replay rules that make a recorded chain usable:

- a navigation that follows a **submit** is the result page — dropped, otherwise
  the replay would teleport to "Welcome" and register nothing;
- a navigation that follows a **link click** is a real hop — kept;
- values equal to the account credentials become `{{email}}` / `{{password}}`,
  so a recorded flow never contains a real password.

## Conditional checks

```
{"expect": {"name": "on_done_page", "js": "location.href.includes('/done')", "required": true}},
{"expect": {"name": "welcome_text", "text": "Welcome"}},
{"wait_any": {"selectors": ["#done", ".error", "#captcha"], "timeout": 30, "save": "matched"}}
```

`expect` records named booleans into the `checks` column of `results.csv`;
`required: true` turns a false one into a failed account with the check name in
`note`. `wait_any` races several selectors and stores which one won — the clean
way to branch on success / error / captcha.

Several flows in one command: repeat `-f`. Every (flow, account) pair becomes a
row, `flow` names the file, and a re-run skips pairs already `ok`.

## Accounts, proxies, results

`accounts.txt` — one per line, `email:password` (also `email----password`, `email|password`).
`accounts.csv` — header `email,password`, extra columns ignored.

`proxies.txt` — one URL per line:

```
http://user:pass@gate.provider.test:8000
socks5://10.0.0.5:1080
```

HTTP proxies with credentials are handled by `chrome_ctl/proxy.py`: a local
forwarder listens on loopback, Chrome sees a credential-free proxy, the forwarder
adds `Proxy-Authorization` and relays. Verified end to end — see the test log at
the bottom. SOCKS5 with auth cannot be configured through Chrome's
`--proxy-server`, so it needs an HTTP endpoint.

Proxy is sticky per account (`proxy_mode: "sticky"`, index-based) or random
(`"random"`). Sticky is correct: one account, one IP, forever.

`out/results.csv` streams as rows land — `email,password,status,note,profile,proxy,ts,elapsed`.
`status` is `ok` / `check` (flow finished, verify said no) / `fail`. Re-running
skips emails already `ok` unless `--force`, so a crash costs nothing.

---

## Flow spec

A flow is JSON: `steps` (list), plus optional `window`, `language`, `os`,
`vars`, `mailbox`, `captcha_key`, `captcha_provider`, `verify`, `proxy_mode`.

`{{email}}`, `{{password}}`, `{{index}}`, `{{ts}}` and anything in `vars` are
substituted into every string, including nested ones.

| step | shape | does |
|---|---|---|
| `goto` | `"url"` or `{url,wait,timeout}` | navigate, wait for readyState |
| `wait` | `"#sel"` or `{selector,timeout,visible}` | poll until present (walks same-origin iframes) |
| `wait_gone` | `"#sel"` | poll until detached |
| `wait_text` | `{text,selector,timeout}` | poll body content |
| `click` | `"#sel"` | scroll into view, bezier move, press/release |
| `fill` | `{selector,value}` | click, select-all, per-char typing with pauses |
| `fill_fast` | `{selector,value}` | same but one `insertText` (for latency-sensitive sites) |
| `press` | `"Enter"` | single key with keyup |
| `select` / `check` | `{selector,value}` / `{selector,checked}` | set value or checkbox + events |
| `scroll` / `scroll_through` | `{delta,times}` / `2` | wheel events, then scroll back up |
| `sleep` / `idle` | `1.5` or `[1,3]` | wait / random pointer activity |
| `eval` | `{js,save}` | evaluate, optionally store result as a variable |
| `assert` / `assert_text` / `assert_url` | `{js,text,contains}` | hard check, raises |
| `mail_code` | `{timeout,pattern,save}` | pull the newest matching code from the mailbox |
| `mail_link` | `{pattern,contains,save}` | pull a confirmation link |
| `captcha` | `{kind,sitekey,url,action}` | solve and inject the token |
| `screenshot` | `"name.png"` | save to `out/shots/` |
| `expect` | `{name,js/text/url/exists,required}` | named boolean check, lands in `checks` |
| `wait_any` | `{selectors,timeout,save}` | race selectors, keep the winner |
| `if` | `{exists/js/text, then, else}` | branch |
| `try` | `[steps]` | swallow failures, keep going |
| `set` / `log` / `stop` | — | variables, output, abort |

`verify` runs after the last step: either a JS string, or `{"js": [cond, cond]}`.
All must be truthy for `status: ok`.

---

## Fingerprints

`stealth.derive(profile_name)` hashes the profile name and produces a stable
persona: platform, hardware concurrency, device memory, GPU vendor/renderer,
locale list, canvas/audio noise amplitude, WebRTC policy, timezone. Same profile
name → same machine forever; different name → different machine.

Injected before any page script in every frame:

- `navigator.webdriver` deleted from the prototype
- plugin + mimeType arrays rebuilt as real `PluginArray`-shaped objects
- `window.chrome.{runtime,app,csi,loadTimes}` grafted through a latch, because
  Chrome installs `window.chrome` *after* document-start scripts run
- WebGL `UNMASKED_VENDOR/RENDERER`, canvas `getImageData/toDataURL/toBlob`,
  `AnalyserNode` noise — seeded, so two profiles never collide
- `navigator.permissions.query('notifications')` consistent with `Notification.permission`
- media device enumeration, `navigator.connection`, screen/availHeight consistency
- `Function.prototype.toString` masked so patched getters read as `[native code]`

`Page.enable` is required before `addScriptToEvaluateOnNewDocument` — without it
Chrome accepts the script and never runs it. That failure mode is silent; the
`selftest` exists to catch exactly that class of bug.

---

## What actually gets you banned (in order)

1. **Email domain.** Disposable throwaway domains are scored at signup. A catch-all
   on a domain with history beats `@mail.tm` ten to one.
2. **IP reputation.** Datacenter ASN = instant captcha; residential/mobile = usually
   none. This matters more than every fingerprint patch combined.
3. **Velocity.** Per-IP and per-subnet account-per-hour. `-w 4` with one IP is a
   self-inflicted block; `-w 4` with 4 IPs is normal traffic.
4. **Behavioural timing.** Form filled in 180 ms, no scrolling, straight to submit.
   The flow defaults (bezier moves, per-char delays, `scroll_through`, `idle`)
   exist for this.
5. **Fingerprint inconsistency.** UA saying Windows with a Mac GPU, 32 cores and
   4 GB RAM. `stealth.derive` keeps one coherent persona per profile; don't
   hand-edit half of it.
6. **TLS/HTTP2 stack.** Real Chrome is real Chrome — this is the one advantage
   bought by driving the browser instead of posting the form over `requests`.

Each site is different; the order above holds for most consumer signups.

---

## Verified on this machine (2026-12-13, Chrome 158.0.8127.109, macOS arm64)

- `run.py selftest` — form typing, iframe typing, checkbox, submit round-trip,
  fingerprint report clean, two profiles produce different canvas hashes.
- `run.py --headless run -f flows/demo_local.json -a accounts.sample.txt -w 2` —
  two profiles in parallel, both `ok`, ~13 s each, screenshots + `results.csv` written.
- `proxy.AuthProxy` — request relayed to an echo upstream with
  `Proxy-Authorization: Basic ...` present and the original request line intact.
- CDP client — handshake, masked framing, flattened sessions, `Target.createTarget`.

Not exercised without keys/credentials: captcha solver (needs an API key),
IMAP pickup (needs a mailbox), real-target flows (need selectors).

---

## Notes

- Profiles live in `out/profiles/<email>/` and persist cookies, storage, history.
  Delete to reset an identity; keep to reuse it.
- `--keep-open` leaves browsers running after the batch (debugging).
- One Chrome = one debug port = one CDP connection, sessions multiplexed on it.
- `<email>` in paths is sanitised to `[A-Za-z0-9_.@-]`.
