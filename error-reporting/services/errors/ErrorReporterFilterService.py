"""Which reports are worth a ticket: not from a crawler, an extension, a stranger's site or a paused one."""

import os
import re
import sys
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from ErrorReporterConfig import BASE, CONFIG

# The shared helpers are deployed beside the services rather than inside one.
sys.path.insert(0, os.path.join(BASE, os.pardir, "lib"))
import owner_config  # noqa: E402  the owner's names, from the profile


def extension_only(stack):
    """Whether every stack frame comes from a browser extension, or from the script Facebook and
    Instagram put into pages opened in their Android apps (`iabjs`). Such an error is the visitor's
    browser, not the site; one site frame makes it the site's."""
    schemes = re.findall(r"([a-z][a-z0-9+.\-]*)://", stack or "", re.I)
    if not schemes:
        return False
    return all(scheme.lower().endswith(("extension", "iabjs")) for scheme in schemes)


# A client that is not a reader. Anchored on the punctuation after "bot": CUBOT is a phone.
NOT_A_READER = re.compile("|".join([
    # Googlebot/2.1, Applebot/0.1, PetalBot; - the shape almost all of them share.
    r"bot[/;)]", r"bot$",
    # The ones that never say "bot".
    r"\b(?:slurp|facebookexternalhit|feedfetcher|mediapartners)\b",
    r"crawler|spider",
    # Driven browsers. A Chrome somebody is looking at never says headless.
    r"headlesschrome|phantomjs|puppeteer|playwright|selenium|lighthouse",
    # Not a browser at all.
    r"\b(?:curl|wget|scrapy|okhttp|libwww-perl|python-requests|go-http-client|node-fetch)\b",
]), re.I)


def not_a_reader(user_agent):
    """Whether this report is a crawler's fetch rather than a visit: a crawler's tight budget loses
    assets a reader would get. A missing user agent passes, as sendBeacon sends none."""
    return bool(NOT_A_READER.search(user_agent or ""))


def origin_allowed(origin):
    """Whether a report from this Origin is accepted. A missing Origin passes (sendBeacon sends
    none); previews match `preview_suffix`. A noise filter, not auth: any Origin can be sent."""
    if not origin:
        return True
    if origin in CONFIG["allowed_origins"]:
        return True
    host = origin.split("//", 1)[-1]
    suffix = CONFIG.get("preview_suffix") or owner_config.get("agency.vercel_preview_suffix", "")
    return bool(suffix) and host.endswith(suffix)


# The header a paused client site's hold page carries, and how long one answer per host is reused.
PAUSED_HEADER = "x-site-paused"
PAUSE_PROBE_SECONDS = 6
PAUSE_CACHE_SECONDS = 120
PAUSE_CACHE = {}


def site_hosts():
    """The hosts this service accepts reports for, from `allowed_origins`."""
    return {origin.split("//", 1)[-1].split("/", 1)[0].lower()
            for origin in CONFIG.get("allowed_origins", ())}


def paused_on_purpose(page):
    """Whether this report came off a client site paused over an unpaid invoice (503 plus the
    pause header). Only hosts in config are probed; any other probe result files as before."""
    host = (page or "").split("//", 1)[-1].split("/", 1)[0].split("?", 1)[0].lower()
    if not host or host not in site_hosts():
        return False
    now = time.time()
    seen = PAUSE_CACHE.get(host)
    if seen and now - seen[0] < PAUSE_CACHE_SECONDS:
        return seen[1]
    paused = False
    try:
        urlopen(Request("https://%s/" % host, method="HEAD",
                        headers={"User-Agent": "sunday-error-reporter/1.0"}),
                timeout=PAUSE_PROBE_SECONDS)
    except HTTPError as error:
        paused = error.code == 503 and bool(error.headers.get(PAUSED_HEADER))
    except Exception:
        paused = False
    PAUSE_CACHE[host] = (now, paused)
    return paused


def describes_nothing(message, stack):
    """Whether this report carries neither a message nor a stack. No page sends that, and its ticket
    could not be worked; either field alone is enough to keep."""
    return not (message or "").strip() and not (stack or "").strip()
