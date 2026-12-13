"""chrome_ctl -- Chrome control + batch account registration toolkit.

Modules
    cdp        dependency-free DevTools Protocol client (RFC6455 + JSON-RPC)
    launcher   real Chrome process per profile, loopback debug port
    page       one tab: navigation, evaluate, waits, capture, stealth report
    humanize   trusted key/mouse events at human cadence
    stealth    per-profile fingerprint patch payload
    proxy      local forwarder that injects Proxy-Authorization
    mailbox    IMAP / mail.tm verification-code pickup
    captcha    anti-captcha compatible solver + in-page token injection
    flow       declarative JSON step engine
    runner     batch orchestration, per-account profile, CSV results
"""

__version__ = "1.0.0"

from .cdp import CDP, CDPError          # noqa: F401
from .launcher import ChromeBrowser    # noqa: F401
from .page import Page, PageError      # noqa: F401
from .runner import Runner             # noqa: F401
