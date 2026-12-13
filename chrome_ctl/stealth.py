"""chrome_ctl.stealth -- per-profile fingerprint patch payload.

`payload(cfg)` returns one JS string injected through
Page.addScriptToEvaluateOnNewDocument, so it runs before any page script in
every frame of that profile. Values are derived from a per-profile seed, so
two accounts look like two different machines instead of one machine twice.
"""

import hashlib
import json

_TEMPLATE = r"""
(() => {
  'use strict';
  const CFG = __CFG__;
  const seed = CFG.seed >>> 0;
  if (window.__ic_stealth_installed) return;
  Object.defineProperty(window, '__ic_stealth_installed', {value: true, enumerable: false});

  const nativeToString = Function.prototype.toString;
  const masked = new WeakMap();
  Function.prototype.toString = function toString() {
    if (masked.has(this)) return masked.get(this);
    return nativeToString.call(this);
  };
  mask(Function.prototype.toString, 'toString');
  function mask(fn, name) {
    try { masked.set(fn, 'function ' + (name || fn.name || '') + '() { [native code] }'); } catch (e) {}
    return fn;
  }
  // deterministic per-seed pseudo random
  let st = seed || 0x9e3779b9;
  function rnd() {
    st ^= st << 13; st >>>= 0;
    st ^= st >> 17;
    st ^= st << 5; st >>>= 0;
    return st / 4294967296;
  }
  function def(obj, prop, value) {
    try {
      Object.defineProperty(obj, prop, {
        get: function () { return value; }, enumerable: true, configurable: true
      });
    } catch (e) {}
  }
  function defFn(obj, prop, fn) {
    try {
      Object.defineProperty(obj, prop, {
        get: function () { return fn; }, enumerable: true, configurable: true
      });
      mask(fn, 'get ' + prop);
    } catch (e) {}
  }

  /* ---- webdriver ---------------------------------------------- */
  try { delete Object.getPrototypeOf(navigator).webdriver; } catch (e) {}
  try {
    Object.defineProperty(Object.getPrototypeOf(navigator), 'webdriver', {
      get: function () { return undefined; }, enumerable: true, configurable: true
    });
  } catch (e) {}

  /* ---- chrome runtime object --------------------------------- */
  // window.chrome is installed by Chrome's own bindings after this script runs,
  // so it is latched: whatever Chrome assigns is kept, and the extension-API
  // surface is grafted on at read time instead of being written into a
  // throwaway object.
  const buildRuntime = function () {
    return {
      OnInstalledReason: {INSTALL: 'install', UPDATE: 'update', CHROME_UPDATE: 'chrome_update', SHARED_MODULE_UPDATE: 'shared_module_update'},
      OnRestartRequiredReason: {APP_UPDATE: 'app_update', OS_UPDATE: 'os_update', PERIODIC: 'periodic'},
      PlatformArch: {ARM: 'arm', ARM64: 'arm64', X86_32: 'x86-32', X86_64: 'x86-64', MIPS: 'mips', MIPS64: 'mips64'},
      PlatformOs: {ANDROID: 'android', CROS: 'cros', LINUX: 'linux', MAC: 'mac', OPENBSD: 'openbsd', WIN: 'win'},
      RequestUpdateCheckStatus: {THROTTLED: 'throttled', NO_UPDATE: 'no_update', UPDATE_AVAILABLE: 'update_available'},
      connect: function connect() { throw new Error('Access to extension API denied'); },
      sendMessage: function sendMessage() { throw new Error('Access to extension API denied'); }
    };
  };
  const buildApp = function () {
    return {
      isInstalled: false,
      InstallState: {DISABLED: 'disabled', INSTALLED: 'installed', NOT_INSTALLED: 'not_installed'},
      RunningState: {CANNOT_RUN: 'cannot_run', READY_TO_RUN: 'ready_to_run', RUNNING: 'running'},
      getDetails: function () { return null; },
      getIsInstalled: function () { return false; },
      runningState: function () { return 'cannot_run'; }
    };
  };
  const csiFn = function csi() {
    return {onloadT: Date.now() - 1, startE: Date.now() - 2, pageT: 1.5, tran: 15};
  };
  mask(csiFn, 'csi');
  const loadTimesFn = function loadTimes() {
    const t = Date.now() / 1000;
    return {
      requestTime: t - 0.2, startLoadTime: t - 0.18, commitLoadTime: t - 0.12,
      finishDocumentLoadTime: t - 0.05, finishLoadTime: t, firstPaintTime: t - 0.14,
      firstPaintAfterLoadTime: 0, navigationType: 'Other',
      wasFetchedViaSpdy: true, wasNpnNegotiated: true, npnNegotiatedProtocol: 'h2',
      wasAlternateProtocolAvailable: false, connectionInfo: 'h2'
    };
  };
  mask(loadTimesFn, 'loadTimes');

  let chromeStore = null;
  const graftChrome = function (obj) {
    if (!obj) obj = {};
    try {
      if (!obj.runtime) obj.runtime = buildRuntime();
      if (!obj.app) obj.app = buildApp();
      if (!obj.csi) obj.csi = csiFn;
      if (!obj.loadTimes) obj.loadTimes = loadTimesFn;
    } catch (e) {}
    return obj;
  };
  try {
    chromeStore = window.chrome || null;
    Object.defineProperty(window, 'chrome', {
      configurable: true,
      enumerable: true,
      get: function () { return graftChrome(chromeStore || (chromeStore = {})); },
      set: function (v) { chromeStore = v; }
    });
  } catch (e) {
    chromeStore = graftChrome(chromeStore || {});
  }
  const graftTick = function () {
    try {
      const live = window.chrome;
      chromeStore = graftChrome(live || chromeStore || {});
    } catch (e) {}
  };
  graftTick();
  window.addEventListener('DOMContentLoaded', graftTick);
  window.addEventListener('load', graftTick);
  let graftTries = 0;
  const graftTimer = setInterval(function () {
    graftTick();
    if (++graftTries > 20) clearInterval(graftTimer);
  }, 100);

  /* ---- plugins + mimeTypes ------------------------------------ */
  const pdfMimes = [
    {type: 'application/pdf', suffixes: 'pdf', description: 'Portable Document Format'},
    {type: 'text/pdf', suffixes: 'pdf', description: 'Portable Document Format'}
  ];
  const pluginData = [
    {name: 'PDF Viewer', filename: 'internal-pdf-viewer', description: 'Portable Document Format', mimes: pdfMimes},
    {name: 'Chrome PDF Viewer', filename: 'internal-pdf-viewer', description: 'Portable Document Format', mimes: pdfMimes},
    {name: 'Chromium PDF Viewer', filename: 'internal-pdf-viewer', description: 'Portable Document Format', mimes: pdfMimes},
    {name: 'Microsoft Edge PDF Viewer', filename: 'internal-pdf-viewer', description: 'Portable Document Format', mimes: pdfMimes},
    {name: 'WebKit built-in PDF', filename: 'internal-pdf-viewer', description: 'Portable Document Format', mimes: pdfMimes}
  ];
  function makeArray(items) {
    const arr = [];
    items.forEach(function (it) { arr.push(it); });
    Object.defineProperty(arr, 'item', {value: function (i) { return arr[i] || null; }, enumerable: false});
    Object.defineProperty(arr, 'namedItem', {
      value: function (n) { return arr.find(function (x) { return x.name === n; }) || null; },
      enumerable: false
    });
    return arr;
  }
  const mimeObjs = [];
  const pluginObjs = pluginData.map(function (p) {
    const mimes = makeArray(p.mimes.map(function (m) {
      const mo = {type: m.type, suffixes: m.suffixes, description: m.description, enabledPlugin: null};
      mimeObjs.push(mo);
      return mo;
    }));
    const pl = {
      name: p.name, filename: p.filename, description: p.description, length: mimes.length,
      item: function (i) { return mimes[i] || null; },
      namedItem: function (n) { return mimes.find(function (m) { return m.type === n; }) || null; }
    };
    mimes.forEach(function (m) { m.enabledPlugin = pl; });
    return pl;
  });
  const pluginArr = makeArray(pluginObjs);
  const mimeArr = makeArray(mimeObjs);
  try {
    defFn(Object.getPrototypeOf(navigator), 'plugins', pluginArr);
    defFn(Object.getPrototypeOf(navigator), 'mimeTypes', mimeArr);
    defFn(Object.getPrototypeOf(navigator), 'pdfViewerEnabled', true);
  } catch (e) {}

  /* ---- navigator identity ------------------------------------ */
  const proto = Object.getPrototypeOf(navigator);
  function overrideNav(prop, value) {
    try {
      Object.defineProperty(proto, prop, {
        get: function () { return value; }, enumerable: true, configurable: true
      });
    } catch (e) {}
  }
  overrideNav('platform', CFG.platform);
  overrideNav('vendor', CFG.vendor);
  overrideNav('hardwareConcurrency', CFG.hardwareConcurrency);
  overrideNav('deviceMemory', CFG.deviceMemory);
  overrideNav('maxTouchPoints', 0);
  overrideNav('webdriver', undefined);
  try {
    Object.defineProperty(proto, 'languages', {
      get: function () { return CFG.languages.slice(); }, enumerable: true, configurable: true
    });
  } catch (e) {}
  try {
    Object.defineProperty(proto, 'doNotTrack', {get: function () { return null; }, configurable: true});
  } catch (e) {}

  try {
    if (navigator.connection) {
      Object.defineProperty(proto, 'connection', {
        get: function () {
          const c = {effectiveType: '4g', rtt: 50, downlink: 10, saveData: false,
                     type: 'wifi', onchange: null, addEventListener: function () {},
                     removeEventListener: function () {}, dispatchEvent: function () { return true; }};
          return c;
        }, configurable: true
      });
    }
  } catch (e) {}

  try {
    if (navigator.mediaDevices && navigator.mediaDevices.enumerateDevices) {
      const orig = navigator.mediaDevices.enumerateDevices.bind(navigator.mediaDevices);
      const patched = function enumerateDevices() {
        return orig().then(function (list) {
          if (list.length) return list;
          return [
            {deviceId: 'default', kind: 'audioinput', label: '', groupId: 'g1'},
            {deviceId: 'default', kind: 'audiooutput', label: '', groupId: 'g1'},
            {deviceId: 'default', kind: 'videoinput', label: '', groupId: 'g2'}
          ];
        });
      };
      mask(patched, 'enumerateDevices');
      navigator.mediaDevices.enumerateDevices = patched;
    }
  } catch (e) {}

  /* ---- permissions ------------------------------------------- */
  try {
    const origQuery = navigator.permissions.query.bind(navigator.permissions);
    const patched = function query(params) {
      if (params && params.name === 'notifications') {
        return Promise.resolve({state: Notification.permission, name: 'notifications', onchange: null});
      }
      return origQuery(params);
    };
    mask(patched, 'query');
    navigator.permissions.query = patched;
  } catch (e) {}

  /* ---- WebGL ------------------------------------------------- */
  try {
    const patchGl = function (ctor) {
      if (!ctor) return;
      const getParameter = ctor.prototype.getParameter;
      const patched = function getParameter(p) {
        if (p === 37445) return CFG.glVendor;
        if (p === 37446) return CFG.glRenderer;
        if (p === 7936) return CFG.glVendor;
        if (p === 7937) return CFG.glRenderer;
        return getParameter.apply(this, arguments);
      };
      mask(patched, 'getParameter');
      ctor.prototype.getParameter = patched;
    };
    patchGl(window.WebGLRenderingContext);
    patchGl(window.WebGL2RenderingContext);
  } catch (e) {}

  /* ---- canvas noise ------------------------------------------ */
  try {
    const SEED_AMP = (seed % 11) + 1;
  const noiseFor = function (value) {
      if (typeof value !== 'number') return value;
      return value + (rnd() < 0.5 ? -1 : 1) * (1 / 1000);
    };
    const patchPixel = function (data) {
      for (let i = 0; i < data.length; i += 4) {
        if (rnd() < 0.02) {
          data[i] = (data[i] + (SEED_AMP & 0x0f)) & 0xff;
        }
      }
      return data;
    };
    const getImageDataOrig = CanvasRenderingContext2D.prototype.getImageData;
    const getImageData = function getImageData() {
      const res = getImageDataOrig.apply(this, arguments);
      patchPixel(res.data);
      return res;
    };
    mask(getImageData, 'getImageData');
    CanvasRenderingContext2D.prototype.getImageData = getImageData;

    const toDataURLOrig = HTMLCanvasElement.prototype.toDataURL;
    const toDataURL = function toDataURL() {
      if (this.width || this.height) {
        try {
          const ctx = this.getContext('2d');
          if (ctx) {
            const w = Math.min(4, this.width), h = Math.min(4, this.height);
            const img = getImageDataOrig.call(ctx, 0, 0, w, h);
            img.data[0] = (img.data[0] + SEED_AMP) & 0xff;
            ctx.putImageData(img, 0, 0);
          }
        } catch (e) {}
      }
      return toDataURLOrig.apply(this, arguments);
    };
    mask(toDataURL, 'toDataURL');
    HTMLCanvasElement.prototype.toDataURL = toDataURL;

    const toBlobOrig = HTMLCanvasElement.prototype.toBlob;
    const toBlob = function toBlob(cb) {
      const args = arguments;
      if (this.width || this.height) {
        try {
          const ctx = this.getContext('2d');
          if (ctx) {
            const img = getImageDataOrig.call(ctx, 0, 0, 2, 2);
            img.data[1] = (img.data[1] + SEED_AMP) & 0xff;
            ctx.putImageData(img, 0, 0);
          }
        } catch (e) {}
      }
      return toBlobOrig.apply(this, args);
    };
    mask(toBlob, 'toBlob');
    HTMLCanvasElement.prototype.toBlob = toBlob;
  } catch (e) {}

  /* ---- audio ------------------------------------------------ */
  try {
    const origFloat = AnalyserNode.prototype.getFloatFrequencyData;
    const patched = function getFloatFrequencyData(arr) {
      origFloat.call(this, arr);
      for (let i = 0; i < arr.length; i += 16) {
        arr[i] = noiseForLocal(arr[i]);
      }
      return undefined;
    };
    function noiseForLocal(v) { return v + (rnd() < 0.5 ? -1 : 1) * 1e-7; }
    mask(patched, 'getFloatFrequencyData');
    AnalyserNode.prototype.getFloatFrequencyData = patched;
  } catch (e) {}

  /* ---- screen consistency ----------------------------------- */
  try {
    const screenProto = Object.getPrototypeOf(screen);
    const w = screen.width, h = screen.height;
    defFn(screenProto, 'availWidth', w);
    defFn(screenProto, 'availHeight', h - (CFG.taskbar || 0));
    defFn(screenProto, 'colorDepth', 24);
    defFn(screenProto, 'pixelDepth', 24);
    // outerWidth/outerHeight stay native: a windowed browser reports
    // innerWidth + chrome UI, and faking it full-screen-wide is a tell.
    defFn(window, 'screenX', 0);
    defFn(window, 'screenY', 0);
  } catch (e) {}

  /* ---- WebRTC local ip guard -------------------------------- */
  if (CFG.webrtc === 'relay-only' && window.RTCPeerConnection) {
    const Orig = window.RTCPeerConnection;
    const Patched = function (cfg, ...rest) {
      cfg = cfg || {};
      cfg.iceTransportPolicy = 'relay';
      return new Orig(cfg, ...rest);
    };
    Patched.prototype = Orig.prototype;
    try { Object.setPrototypeOf(Patched, Orig); } catch (e) {}
    mask(Patched, 'RTCPeerConnection');
    window.RTCPeerConnection = Patched;
    window.webkitRTCPeerConnection = Patched;
  }
})();
"""

_UA_POOL = {
    "mac": [
        "Macintosh; Intel Mac OS X 10_15_7",
        "Macintosh; Intel Mac OS X 14_6_0",
        "Macintosh; Intel Mac OS X 13_6_3",
    ],
    "win": [
        "Windows NT 10.0; Win64; x64",
        "Windows NT 11.0; Win64; x64",
    ],
    "linux": [
        "X11; Linux x86_64",
        "X11; Ubuntu; Linux x86_64",
    ],
}

_GPU_POOL = {
    "mac": [
        ("Google Inc. (Apple)", "ANGLE (Apple, ANGLE Metal Renderer: Apple M2, Unspecified Version)"),
        ("Google Inc. (Apple)", "ANGLE (Apple, ANGLE Metal Renderer: Apple M1 Pro, Unspecified Version)"),
        ("Google Inc. (Apple)", "ANGLE (Apple, ANGLE Metal Renderer: Apple M3, Unspecified Version)"),
        ("Intel Inc.", "ANGLE (Intel, Intel(R) Iris(TM) Plus Graphics 640, OpenGL 4.1)"),
    ],
    "win": [
        ("Google Inc. (NVIDIA)", "ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 (0x00002504) Direct3D11 vs_5_0 ps_5_0, D3D11)"),
        ("Google Inc. (Intel)", "ANGLE (Intel, Intel(R) UHD Graphics 620 (0x00003EA0) Direct3D11 vs_5_0 ps_5_0, D3D11)"),
        ("Google Inc. (AMD)", "ANGLE (AMD, AMD Radeon RX 6600 (0x000073FF) Direct3D11 vs_5_0 ps_5_0, D3D11)"),
    ],
    "linux": [
        ("Google Inc. (Intel)", "ANGLE (Intel, Mesa Intel(R) UHD Graphics 620 (KBL GT2), OpenGL 4.6)"),
        ("Google Inc. (NVIDIA)", "ANGLE (NVIDIA, NVIDIA GeForce GTX 1650/PCIe/SSE2, OpenGL 4.6)"),
    ],
}


def derive(seed_text, os_family="mac"):
    """Deterministic fingerprint for a profile name -> stealth config dict."""
    digest = hashlib.sha256(seed_text.encode("utf-8")).digest()
    h = [digest[i] for i in range(0, 16)]

    def pick(pool, idx):
        return pool[h[idx] % len(pool)]

    platform_map = {"mac": "MacIntel", "win": "Win32", "linux": "Linux x86_64"}
    vendor, renderer = pick(_GPU_POOL.get(os_family, _GPU_POOL["mac"]), 1)
    return {
        "seed": int.from_bytes(digest[:4], "big"),
        "platform": platform_map.get(os_family, "MacIntel"),
        "vendor": "Google Inc.",
        "uaPlatform": pick(_UA_POOL.get(os_family, _UA_POOL["mac"]), 2),
        "hardwareConcurrency": pick([4, 8, 8, 10, 12, 16], 3),
        "deviceMemory": pick([8, 8, 16], 4),
        "languages": ["en-US", "en"],
        "glVendor": vendor,
        "glRenderer": renderer,
        "webrtc": "default",
        "taskbar": pick([0, 25, 40], 5),
        "timezone": pick(["", "America/New_York", "Europe/Berlin", "Asia/Singapore"], 6),
    }


def user_agent(cfg, major=158):
    return (
        "Mozilla/5.0 (%s) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/%d.0.0.0 Safari/537.36" % (cfg["uaPlatform"], major)
    )


def payload(cfg):
    body = _TEMPLATE.replace("__CFG__", json.dumps(cfg, separators=(",", ":")))
    return body


def profile_config(profile_name, os_family="mac", timezone=None, webrtc=None, language=None):
    cfg = derive(profile_name, os_family)
    if timezone is not None:
        cfg["timezone"] = timezone
    if webrtc:
        cfg["webrtc"] = webrtc
    if language:
        cfg["languages"] = [language, language.split("-")[0]]
    return cfg
