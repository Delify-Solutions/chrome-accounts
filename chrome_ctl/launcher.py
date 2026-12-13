"""chrome_ctl.launcher -- real Chrome, real profile, real debugger port.

One profile dir per account. Chrome is launched as a normal browser (no
--enable-automation, so no "controlled by automated software" bar and no
navigator.webdriver), with DevTools bound to loopback, then attached over
CDP. Nothing here talks to a headless shim or a patched build.
"""

import os
import platform
import shutil
import signal
import socket
import subprocess
import sys
import time

from . import cdp as cdp_mod

_CHROME_CANDIDATES = {
    "Darwin": [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        os.path.expanduser("~/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
    ],
    "Linux": [
        "/usr/bin/google-chrome",
        "/usr/bin/google-chrome-stable",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
        "/snap/bin/chromium",
        "/opt/google/chrome/chrome",
    ],
    "Windows": [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ],
}


def find_chrome(explicit=None):
    if explicit:
        if not os.path.exists(explicit):
            raise FileNotFoundError("chrome binary not found: %s" % explicit)
        return explicit
    env = os.environ.get("CHROME_BIN")
    if env and os.path.exists(env):
        return env
    for path in _CHROME_CANDIDATES.get(platform.system(), []):
        if os.path.exists(path):
            return path
    found = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chrome")
    if found:
        return found
    raise FileNotFoundError(
        "no Chrome/Chromium found. set CHROME_BIN or pass --chrome /path/to/chrome")


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class LaunchError(RuntimeError):
    pass


class ChromeBrowser(object):
    def __init__(self, profile_dir, chrome=None, headless=False, proxy=None,
                 lang="en-US", window=(1280, 860), user_agent=None,
                 extra_args=(), start_url="about:blank", verbose=False,
                 port=None, timeout=40.0):
        self.profile_dir = os.path.abspath(profile_dir)
        self.chrome = find_chrome(chrome)
        self.headless = headless
        self.proxy = proxy
        self.lang = lang
        self.window = window
        self.user_agent = user_agent
        self.extra_args = list(extra_args)
        self.start_url = start_url
        self.verbose = verbose
        self.port = port or 0
        self.timeout = timeout
        self.proc = None
        self.cdp = None
        self._ws_url = None
        self._log_handle = None

    # -- argv ------------------------------------------------------------
    def _argv(self):
        w, h = self.window
        args = [
            self.chrome,
            "--user-data-dir=%s" % self.profile_dir,
            "--profile-directory=Default",
            "--remote-debugging-port=%d" % self.port,
            "--remote-allow-origins=*",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-search-engine-choice-screen",
            "--disable-blink-features=AutomationControlled",
            "--disable-component-update",
            "--disable-background-networking",
            "--disable-backgrounding-occluded-windows",
            "--disable-renderer-backgrounding",
            "--disable-sync",
            "--disable-default-apps",
            "--disable-hang-monitor",
            "--password-store=basic",
            "--use-mock-keychain",
            "--metrics-recording-only",
            "--no-service-autorun",
            "--disable-features=Translate,MediaRouter,OptimizationHints,InterestFeedContentSuggestions,"
            "CalculateNativeWinOcclusion,AcceptCHFrame",
            "--window-size=%d,%d" % (w, h),
            "--lang=%s" % self.lang,
            "--force-color-profile=srgb",
            self.start_url,
        ]
        if self.headless:
            args.insert(1, "--headless=new")
            args.insert(2, "--hide-scrollbars")
            args.insert(3, "--mute-audio")
        if self.proxy:
            args.insert(1, "--proxy-server=%s" % self.proxy)
        if self.user_agent:
            args.insert(1, "--user-agent=%s" % self.user_agent)
        args.extend(self.extra_args)
        return args

    # -- lifecycle -------------------------------------------------------
    def _clear_stale_lock(self):
        lock = os.path.join(self.profile_dir, "SingletonLock")
        if os.path.islink(lock) or os.path.exists(lock):
            try:
                if os.path.islink(lock):
                    os.unlink(lock)
            except OSError:
                pass
        for stale in ("DevToolsActivePort",):
            p = os.path.join(self.profile_dir, stale)
            if os.path.exists(p):
                try:
                    os.unlink(p)
                except OSError:
                    pass

    def start(self):
        os.makedirs(self.profile_dir, exist_ok=True)
        self._clear_stale_lock()
        argv = self._argv()
        if self.verbose:
            sys.stderr.write("[chrome] launch: %s\n" % " ".join(argv[:8]))
        log_path = os.path.join(self.profile_dir, "chrome.log")
        self._log_handle = open(log_path, "ab")
        kwargs = {}
        if platform.system() != "Windows":
            kwargs["start_new_session"] = True
        self.proc = subprocess.Popen(
            argv, stdout=self._log_handle, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, **kwargs)
        self.port = self._await_port()
        self._ws_url = cdp_mod.browser_ws(self.port, timeout=self.timeout)
        self.cdp = cdp_mod.CDP(self._ws_url, timeout=self.timeout)
        if self.verbose:
            ver = self.cdp.version()
            sys.stderr.write("[chrome] %s on port %d\n" % (ver.get("product"), self.port))
        return self

    def _await_port(self):
        port_file = os.path.join(self.profile_dir, "DevToolsActivePort")
        deadline = time.time() + self.timeout
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise LaunchError("chrome exited with code %s (see %s/chrome.log)"
                                  % (self.proc.returncode, self.profile_dir))
            if os.path.exists(port_file):
                try:
                    with open(port_file, "r") as fh:
                        first = fh.read().strip().splitlines()
                    if first and first[0].strip().isdigit():
                        port = int(first[0].strip())
                        if self._ping(port):
                            return port
                except (OSError, ValueError):
                    pass
            else:
                for cand in ({self.port} if self.port else set()):
                    if self._ping(cand):
                        return cand
            time.sleep(0.15)
        raise LaunchError("chrome did not open a debug port within %.0fs" % self.timeout)

    @staticmethod
    def _ping(port):
        try:
            cdp_mod.http_version(port, timeout=1.5)
            return True
        except Exception:
            return False

    def new_page(self, url="about:blank", stealth_cfg=None, timezone=None,
                 locale=None, user_agent=None, viewport=None, browser_major=158):
        from .page import Page
        return Page.create(
            self.cdp, url=url, profile=self.profile_dir,
            window=self.window, stealth_cfg=stealth_cfg,
            timezone=timezone, locale=locale, user_agent=user_agent,
            viewport=viewport, browser_major=browser_major)

    def stop(self, hard=False):
        try:
            if self.cdp:
                self.cdp.close()
        except Exception:
            pass
        self.cdp = None
        if not self.proc:
            return
        if self.proc.poll() is None:
            try:
                if platform.system() == "Windows":
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.proc.pid)],
                                   capture_output=True)
                else:
                    os.killpg(os.getpgid(self.proc.pid), signal.SIGTERM)
            except Exception:
                try:
                    self.proc.terminate()
                except Exception:
                    pass
            try:
                self.proc.wait(timeout=6)
            except subprocess.TimeoutExpired:
                try:
                    if platform.system() != "Windows":
                        os.killpg(os.getpgid(self.proc.pid), signal.SIGKILL)
                    else:
                        self.proc.kill()
                except Exception:
                    pass
        self.proc = None
        if self._log_handle:
            try:
                self._log_handle.close()
            except Exception:
                pass

    def __enter__(self):
        return self.start()

    def __exit__(self, exc_type, exc, tb):
        self.stop()
        return False
