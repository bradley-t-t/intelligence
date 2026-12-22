#!/usr/bin/env python3
"""Takes browser error reports on /report and files one ticket per new fingerprint.
Also serves /status.json and /server.json. A per-IP rate, a cooldown and a global cap guard it."""

import hashlib
import hmac
import json
import re
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import os
import sys

import server_feed
import status_feed

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE, "config.json")
MAX_BODY_BYTES = 32 * 1024
FEED_REBUILD_SECONDS = 120

with open(CONFIG_PATH) as handle:
    CONFIG = json.load(handle)

# The shared helpers are deployed beside the services rather than inside one.
sys.path.insert(0, os.path.join(BASE, os.pardir, "lib"))
import owner_config  # noqa: E402  the owner's names, from the profile

LOCK = threading.Lock()
PER_IP = {}
DEDUPE = {}
GLOBAL_SENDS = deque()


def prune(now):
    for ip in [k for k, v in PER_IP.items() if not v or now - v[-1] > 120]:
        del PER_IP[ip]
    for key in [k for k, v in DEDUPE.items() if now - v["last_sent"] > 2 * CONFIG["dedupe_cooldown_seconds"]]:
        del DEDUPE[key]


REWRITES = [
    ("Failed to load img:", "Image failed to load:"),
    ("Failed to load link:", "Linked file failed to load:"),
    ("Failed to load source:", "Media file failed to load:"),
    ("Failed to load script:", "Script failed to load:"),
    ("TypeError: Failed to fetch fetching", "Request failed to reach"),
    ("Failed to fetch fetching", "Request failed to reach"),
    ("Fetch is aborted fetching", "Request aborted while reaching"),
    ("Load failed fetching", "Request failed to reach"),
]


# Strips the per-build hash from asset names, so a fault keeps one fingerprint across deploys.
# A hash is Vite's 8-10 mixed-case token; the lookahead skips HASH, so stable() is idempotent.
HASHED_ASSET = re.compile(
    r"-(?![A-Za-z0-9_-]*HASH\.)"
    r"(?=[A-Za-z0-9_-]{8,10}\.)(?=[A-Za-z0-9_-]*[a-z])(?=[A-Za-z0-9_-]*[A-Z])"
    r"[A-Za-z0-9_-]+(\.(?:m?js|css|woff2?|mp4|webm|webp|avif|png|jpe?g|gif|svg|map))"
)

# Query strings fork a fault the same way (the chunk retry adds ?retry=2), so they go too.
QUERY_STRING = re.compile(r"\?[^\s\"')\]]*")

# A build id or a cache key, which moves for the same reason and looks like
# nothing else in a message.
LONG_HEX = re.compile(r"\b[0-9a-f]{16,}\b")


def stable(message):
    """The message with everything a rebuild changes taken out.
    Host, path, error class and site stay: they are what tell two faults apart."""
    text = QUERY_STRING.sub("", message)
    text = HASHED_ASSET.sub(r"-HASH\1", text)
    return LONG_HEX.sub("HEX", text)


def short_url(url):
    """The most readable piece of a URL: the file name when the path ends in one, the host otherwise."""
    parts = re.match(r"https?://([^/\s]+)(/\S*)?", url)
    host = parts.group(1)
    segment = (parts.group(2) or "").rstrip("/").rsplit("/", 1)[-1]
    return segment if segment and "." in segment and len(segment) <= 45 else host


def readable(message):
    """Turns a raw error message into a sentence a person can scan: short URLs, plain phrasing."""
    text = re.sub(r"https?://\S+", lambda m: short_url(m.group(0)), message).strip()
    for raw, plain in REWRITES:
        text = text.replace(raw, plain)
    return text


def cut_words(text, limit):
    """Shortens to `limit` with an ellipsis, at the last word boundary unless that falls in the
    first half (one long token would otherwise lose most of the text)."""
    if len(text) <= limit:
        return text
    head = text[:limit].rsplit(" ", 1)[0]
    return (head if len(head) > limit // 2 else text[:limit]) + "..."


def clip(value, limit):
    return str(value)[:limit] if value else ""


DISMISSED_PATH = os.path.join(BASE, "dismissed.json")
DISMISSED_LOCK = threading.Lock()
# Errors already judged not the site's fault are held back, and let through again only if they
# recur often enough to deserve another look.
RECUR_THRESHOLD = 10
RECUR_WINDOW = 86400
# An entry only ever leaves when its ticket is reopened or relabelled, so without this the ledger
# only grows, and the whole of it is read on every report. A verdict on an error nobody has met for
# three months is holding nothing back: it goes, and the error files fresh if it ever returns. The
# verdicts themselves are not lost with it - history.json keeps every one, and that is what writes
# the `## Previously` block. Disk Upkeep's caps.json carries the matching row for this file.
DISMISSED_MAX_AGE = 90 * 86400


# Every verdict a fingerprint's tickets reached, kept while it keeps arriving and written into the
# ticket body: the count is what tells a real defect from a one-off network blip.
HISTORY_PATH = os.path.join(BASE, "history.json")
HISTORY_LOCK = threading.Lock()
# How many prior tickets to name before the list stops being worth reading.
HISTORY_LIST_CAP = 12


def read_history():
    try:
        with open(HISTORY_PATH) as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def write_history(history):
    tmp_path = HISTORY_PATH + ".tmp"
    with open(tmp_path, "w") as handle:
        json.dump(history, handle, indent=2)
    os.replace(tmp_path, HISTORY_PATH)


def note_report(fingerprint):
    """Counts one arrival of this error, filed or held back. Call once per report on the dispatch
    path, so the total is how often visitors really meet it."""
    with HISTORY_LOCK:
        history = read_history()
        entry = history.setdefault(fingerprint, {})
        entry["reports"] = entry.get("reports", 0) + 1
        entry["last_seen"] = time.time()
        entry.setdefault("first_seen", entry["last_seen"])
        entry.setdefault("filings", [])
        write_history(history)


def note_filing(fingerprint, issue_number):
    """Records that this fingerprint produced a ticket."""
    if not issue_number:
        return
    with HISTORY_LOCK:
        history = read_history()
        entry = history.setdefault(fingerprint, {})
        filings = entry.setdefault("filings", [])
        if not any(filing.get("issue") == issue_number for filing in filings):
            filings.append({"issue": issue_number, "at": time.time(), "verdict": None})
        # Restart the report count, so the next ticket carries reports since the last verdict.
        entry["reports_at_filing"] = entry.get("reports", 0)
        write_history(history)


def note_verdict(fingerprint, issue_number, verdict):
    """Records what a ticket concluded, creating the fingerprint's history if it has none, so the
    verdict sweep can backfill from the tickets alone."""
    if not issue_number:
        return
    with HISTORY_LOCK:
        history = read_history()
        entry = history.setdefault(fingerprint, {})
        filings = entry.setdefault("filings", [])
        for filing in filings:
            if filing.get("issue") == issue_number:
                if filing.get("verdict") != verdict:
                    filing["verdict"] = verdict
                    write_history(history)
                return
        filings.append({"issue": issue_number, "at": time.time(), "verdict": verdict})
        filings.sort(key=lambda filing: filing.get("issue") or 0)
        write_history(history)


def note_release(fingerprint):
    """Records that the recurrence threshold let this error file again."""
    with HISTORY_LOCK:
        history = read_history()
        entry = history.setdefault(fingerprint, {})
        entry["released"] = entry.get("released", 0) + 1
        write_history(history)


def history_note(fingerprint):
    """The prior tickets on this fingerprint, as a block for the ticket body.
    Empty for a first sighting."""
    with HISTORY_LOCK:
        entry = read_history().get(fingerprint) or {}
    filings = [filing for filing in entry.get("filings", []) if filing.get("issue")]
    if not filings:
        return ""

    numbers = [filing["issue"] for filing in filings]
    shown = numbers[-HISTORY_LIST_CAP:]
    listed = ", ".join("#%d" % number for number in shown)
    if len(numbers) > len(shown):
        listed = "%s, and %d older" % (listed, len(numbers) - len(shown))

    lines = ["## Previously",
             "",
             "This error has been filed %d time%s before: %s."
             % (len(numbers), "" if len(numbers) == 1 else "s", listed)]

    tally = {}
    for filing in filings:
        verdict = filing.get("verdict") or "still open"
        tally[verdict] = tally.get(verdict, 0) + 1
    counted = ", ".join("%d %s" % (count, verdict)
                        for verdict, count in sorted(tally.items(), key=lambda item: -item[1]))
    lines.append("Those closed: %s." % counted)

    since = entry.get("reports", 0) - entry.get("reports_at_filing", 0)
    if since > 0:
        # A floor: the rate limit, cooldown and cap turn reports away before they are counted.
        lines.append("Reports of it since the last of those was filed: %d, and that is a floor "
                     "- a burst from one visitor counts once and the rate limits drop the rest."
                     % since)

    fixed = [filing["issue"] for filing in filings if filing.get("verdict") == "resolved"]
    if fixed:
        lines.append("")
        if len(fixed) == 1:
            shipped = "A fix shipped in #%d and was verified live" % fixed[0]
            read = "its conclusion"
        else:
            shipped = ("%d separate tickets shipped a fix and verified it live, most recently #%d"
                       % (len(fixed), fixed[-1]))
            read = "their conclusions"
        lines.append("This has been fixed before and has come back. %s. Whatever is wrong now, "
                     "the answer is not that fix again: read %s and find out why it did not "
                     "hold." % (shipped, read))

    dismissed = [filing for filing in filings if filing.get("verdict") == "no-defect"]
    if dismissed:
        lines.append("")
        lines.append("%d earlier ticket%s closed no-defect, so the transient explanation has "
                     "already been tried and the error came back anyway. Repeats are the "
                     "evidence a single report cannot carry: these are separate visitors on "
                     "separate connections meeting the same file, and a blip does not choose "
                     "one file and stay on it. Closing this no-defect again needs an "
                     "explanation of why this asset in particular keeps failing while the site "
                     "is correct - not that it answers when you fetch it now."
                     % (len(dismissed), "" if len(dismissed) == 1 else "s"))

    return "\n".join(lines) + "\n"


def read_dismissed():
    try:
        with open(DISMISSED_PATH) as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def prune_dismissed(ledger):
    """Drops the verdict on every error nobody has met in DISMISSED_MAX_AGE, in place. Returns how
    many went. An entry's age is the later of its ruling and its last recurrence, so one that keeps
    arriving is never dropped while it does."""
    cutoff = time.time() - DISMISSED_MAX_AGE
    stale = [fingerprint for fingerprint, entry in ledger.items()
             if max(entry.get("at") or 0, entry.get("first_recurrence") or 0) < cutoff]
    for fingerprint in stale:
        del ledger[fingerprint]
    return len(stale)


def write_dismissed(ledger):
    # Every change to the ledger comes through here, so this is the one place the pruning has to be
    # for the file to shrink at all: a cap row on a file nothing prunes is half a fix.
    dropped = prune_dismissed(ledger)
    tmp_path = DISMISSED_PATH + ".tmp"
    with open(tmp_path, "w") as handle:
        json.dump(ledger, handle, indent=2)
    os.replace(tmp_path, DISMISSED_PATH)
    if dropped:
        print("dropped %d hold-back verdict(s) on errors not seen in %d days"
              % (dropped, DISMISSED_MAX_AGE // 86400))


def fingerprint_of(title):
    match = re.search(r"\(fp:([0-9a-f]+)\)", title or "")
    return match.group(1) if match else None


def record_verdict(issue):
    """Keeps the ledger in step with the tickets: a no-defect close adds the fingerprint, and a
    reopen, fix or relabel takes it back out."""
    fingerprint = fingerprint_of(issue.get("title"))
    if not fingerprint:
        return
    labels = {label.get("name") for label in issue.get("labels", [])}

    # Keep every verdict: a fix that did not hold matters as much as a wrong dismissal.
    for name in ("resolved", "no-defect", "unresolved"):
        if name in labels:
            note_verdict(fingerprint, issue.get("number"), name)
            break
    else:
        note_verdict(fingerprint, issue.get("number"), None)

    dismissed = issue.get("state") == "closed" and "no-defect" in labels
    with DISMISSED_LOCK:
        ledger = read_dismissed()
        if dismissed:
            entry = ledger.get(fingerprint, {})
            if entry.get("issue") == issue.get("number"):
                # Already recorded; rewriting it every sweep would bury the verdicts that changed.
                return
            entry.update({"issue": issue.get("number"), "at": time.time()})
            entry.setdefault("recurrences", 0)
            ledger[fingerprint] = entry
            write_dismissed(ledger)
            print("fp:%s ruled out by issue #%s" % (fingerprint, issue.get("number")))
        elif fingerprint in ledger:
            del ledger[fingerprint]
            write_dismissed(ledger)
            print("fp:%s no longer ruled out" % fingerprint)


# The webhook is a hand-made repo setting no rebuild restores, so verdicts are also read on a timer;
# the hook is only the fast path.
VERDICT_SWEEP_SECONDS = 300
VERDICT_SWEEP_LOOKBACK = 14 * 86400


def sweep_verdicts(since):
    """Records the verdict on every ticket touched since `since`; returns how many it read."""
    repo = CONFIG["errors_repo"]
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(since))
    read = 0
    for page in range(1, 6):
        # Oldest first, so where one fingerprint carries several tickets the
        # newest verdict is the one that ends up on the ledger.
        batch = github_request("GET", "/repos/%s/issues?state=all&since=%s&sort=updated"
                               "&direction=asc&per_page=100&page=%d" % (repo, stamp, page))
        for issue in batch:
            if "pull_request" in issue:
                continue
            record_verdict(issue)
            read += 1
        if len(batch) < 100:
            break
    return read


def keep_verdicts_current():
    """Walks the ticket repository for closures the hook never delivered."""
    since = time.time() - VERDICT_SWEEP_LOOKBACK
    while True:
        started = time.time()
        try:
            read = sweep_verdicts(since)
            # The next window overlaps this one, so a ticket closed while the
            # sweep was running is read again rather than stepped over.
            since = started - VERDICT_SWEEP_SECONDS
            print("verdict sweep read %d ticket(s)" % read)
            # A quiet stretch writes the ledger at no other point, so the sweep compacts it too and
            # the file cannot sit over its cap waiting for the next no-defect close.
            with DISMISSED_LOCK:
                ledger = read_dismissed()
                if prune_dismissed(ledger):
                    write_dismissed(ledger)
        except Exception as error:
            print("verdict sweep failed: %s" % error)
        time.sleep(VERDICT_SWEEP_SECONDS)


def held_back(fingerprint):
    """True when this error was ruled out and has not earned a second look. It writes: each call
    counts a recurrence, and RECUR_THRESHOLD in RECUR_WINDOW drops the entry. Call once per report."""
    released = False
    with DISMISSED_LOCK:
        ledger = read_dismissed()
        entry = ledger.get(fingerprint)
        if not entry:
            return False
        now = time.time()
        first = entry.get("first_recurrence")
        if not first or now - first > RECUR_WINDOW:
            entry["first_recurrence"] = now
            entry["recurrences"] = 1
        else:
            entry["recurrences"] = entry.get("recurrences", 0) + 1
        if entry["recurrences"] >= RECUR_THRESHOLD:
            # Often enough for another look: let it through once and restart the count.
            # Only the hold-back entry goes; the history stays for the new ticket.
            del ledger[fingerprint]
            released = True
        else:
            ledger[fingerprint] = entry
        write_dismissed(ledger)

    # Outside the ledger lock, so the two files are never held at once and the
    # order they are taken in cannot matter.
    if released:
        note_release(fingerprint)
        print("fp:%s recurred %d times since it was ruled out; filing again"
              % (fingerprint, RECUR_THRESHOLD))
        return False
    print("fp:%s held back (ruled out in #%s, %d recurrence(s) since)"
          % (fingerprint, entry.get("issue"), entry["recurrences"]))
    return True


AI_FOOTER = re.compile(r"\n*-{3}\n*_?Generated (?:by|with) \[?Claude[^\n]*\n*")


def strip_footer(comment_url, body):
    """Rewrites a just-posted issue comment without the footer a harness appends server-side.
    An edit through the API does not trigger the append again."""
    prefix = "https://api.github.com/"
    if not (comment_url or "").startswith(prefix):
        print("footer strip skipped: %s is not a GitHub API URL" % comment_url)
        return
    try:
        cleaned = AI_FOOTER.sub("", body).rstrip()
        github_request("PATCH", comment_url[len(prefix) - 1:], {"body": cleaned})
        print("stripped attribution footer from %s" % comment_url.rsplit("/", 1)[-1])
    except Exception as error:
        print("footer strip failed: %s" % error)


def github_request(method, path, payload=None):
    body = json.dumps(payload).encode() if payload is not None else None
    request = Request("https://api.github.com" + path, data=body, method=method, headers={
        "Authorization": "Bearer %s" % CONFIG["github_token"],
        "Accept": "application/vnd.github+json",
        "User-Agent": "sunday-error-reporter/1.0",
    })
    with urlopen(request, timeout=20) as response:
        return json.loads(response.read() or "{}")


def dispatch_issue(fingerprint, site, kind, message, stack, page, agent, legacy=None):
    """Files one work ticket per error fingerprint; an open ticket blocks re-dispatch.
    `legacy` is the old hash, checked only against the dismissed ledger, which still uses it."""
    repo = CONFIG["errors_repo"]
    # Counted before anything can turn the report away, so held-back reports are in the total.
    note_report(fingerprint)
    if held_back(fingerprint):
        return
    if legacy and legacy != fingerprint and held_back(legacy):
        return
    try:
        open_issues = github_request("GET", "/repos/%s/issues?state=open&labels=auto-report&per_page=100" % repo)
        if any("fp:%s" % fingerprint in issue.get("title", "") for issue in open_issues):
            print("fp:%s already has an open issue, not dispatching" % fingerprint)
            return
        if len(open_issues) >= CONFIG.get("max_open_issues", 20):
            print("open issue cap reached, not dispatching fp:%s" % fingerprint)
            return
        site_repo = CONFIG["repo_map"].get(site, "")
        body = "Site: %s\nRepo: %s\nKind: %s\nPage: %s\nBrowser: %s\n\nMessage:\n```\n%s\n```\n" % (
            site, site_repo or "unknown", kind or "unknown", page or "unknown", agent or "unknown", message)
        if stack:
            body += "\nStack:\n```\n%s\n```\n" % stack[:4000]
        # Earlier verdicts go in the body, not a comment: the body is what a run reads first.
        previously = history_note(fingerprint)
        if previously:
            body += "\n" + previously
        issue = github_request("POST", "/repos/%s/issues" % repo, {
            "title": "%s: %s (fp:%s)" % (site, cut_words(readable(message), 110), fingerprint),
            "body": body,
            "labels": ["auto-report"],
        })
        number = issue.get("number")
        note_filing(fingerprint, number)
        print("dispatched fp:%s as issue #%s" % (fingerprint, number))
    except Exception as error:
        print("dispatch failed for fp:%s: %s" % (fingerprint, error))


def extension_only(stack):
    """Whether every stack frame comes from a browser extension. Such an error is the visitor's
    browser, not the site; one site frame makes it the site's."""
    schemes = re.findall(r"([a-z][a-z0-9+.\-]*)://", stack or "", re.I)
    if not schemes:
        return False
    return all(scheme.lower().endswith("extension") for scheme in schemes)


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


class Handler(BaseHTTPRequestHandler):
    server_version = "sunday-error-reporter/1.0"

    def log_message(self, format, *args):
        print("%s %s" % (self.client_ip(), format % args))

    def client_ip(self):
        forwarded = self.headers.get("X-Forwarded-For", "")
        return forwarded.split(",")[0].strip() or self.client_address[0]

    def send_cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def respond(self, code, text, content_type="text/plain"):
        body = text.encode()
        self.send_response(code)
        self.send_cors()
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.respond(204, "")

    def bearer(self):
        """The token the caller presented, if it presented one."""
        header = self.headers.get("Authorization", "")
        return header[len("Bearer "):].strip() if header.startswith("Bearer ") else ""

    def do_GET(self):
        if self.path == "/healthz":
            self.respond(200, "ok")
        elif self.path.split("?")[0] == "/status.json":
            self.respond(200, status_feed.feed(CONFIG), "application/json")
        elif self.path.split("?")[0] == "/server.json":
            # Private data behind a public Funnel, so a shared secret guards it;
            # with no secret configured the route stays shut.
            wanted = CONFIG.get("server_feed_token") or ""
            if not wanted or not hmac.compare_digest(self.bearer(), wanted):
                self.respond(404, "not found")
                return
            self.respond(200, server_feed.feed(), "application/json")
        elif CONFIG.get("board_refresh_token") and self.path == "/hook/%s" % CONFIG["board_refresh_token"]:
            # Nothing is refreshed on a GET any more; it still answers so an old
            # caller of the hook is not met with a 404.
            self.respond(204, "")
        else:
            self.respond(404, "not found")

    def do_POST(self):
        if CONFIG.get("board_refresh_token") and self.path == "/hook/%s" % CONFIG["board_refresh_token"]:
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            try:
                event = json.loads(raw)
            except ValueError:
                event = {}
            comment = event.get("comment") or {}
            if AI_FOOTER.search(comment.get("body") or ""):
                threading.Thread(target=strip_footer, args=(comment["url"], comment["body"]), daemon=True).start()
            issue = event.get("issue")
            if issue:
                threading.Thread(target=record_verdict, args=(issue,), daemon=True).start()
            self.respond(204, "")
            return
        if self.path != "/report":
            self.respond(404, "not found")
            return
        if not origin_allowed(self.headers.get("Origin")):
            self.respond(403, "origin not allowed")
            return
        length = int(self.headers.get("Content-Length") or 0)
        if not 0 < length <= MAX_BODY_BYTES:
            self.respond(413, "bad length")
            return
        try:
            report = json.loads(self.rfile.read(length))
        except ValueError:
            self.respond(400, "bad json")
            return

        site = clip(report.get("site"), 100) or "unknown site"
        message = clip(report.get("message"), 1500) or "(no message)"
        now = time.time()
        ip = self.client_ip()

        if describes_nothing(report.get("message"), report.get("stack")):
            print("dropped contentless report from %s" % ip)
            self.respond(202, "ignored")
            return

        if extension_only(report.get("stack")):
            print("dropped extension-only report from %s: %s" % (site, message[:120]))
            self.respond(202, "ignored")
            return

        if not_a_reader(report.get("userAgent")):
            print("dropped crawler report from %s: %s" % (site, message[:120]))
            self.respond(202, "ignored")
            return

        # Before the rate limits: a paused site's reports would otherwise spend the global cap.
        if paused_on_purpose(report.get("url") or self.headers.get("Origin")):
            print("dropped report from paused site %s: %s" % (site, message[:120]))
            self.respond(202, "ignored")
            return

        with LOCK:
            prune(now)
            bucket = PER_IP.setdefault(ip, deque())
            while bucket and now - bucket[0] > 60:
                bucket.popleft()
            if len(bucket) >= CONFIG["per_ip_per_minute"]:
                self.respond(429, "rate limited")
                return
            bucket.append(now)

            # The cooldown keys on the raw message (three broken images are three reports);
            # the ticket fingerprint uses stable() at dispatch instead.
            key = hashlib.sha1(("%s|%s" % (site, message[:300])).encode()).hexdigest()
            entry = DEDUPE.get(key)
            if entry and now - entry["last_sent"] < CONFIG["dedupe_cooldown_seconds"]:
                entry["suppressed"] += 1
                self.respond(202, "deduplicated")
                return
            DEDUPE[key] = {"last_sent": now, "suppressed": 0}

            while GLOBAL_SENDS and now - GLOBAL_SENDS[0] > 300:
                GLOBAL_SENDS.popleft()
            if len(GLOBAL_SENDS) >= CONFIG["global_per_5min"]:
                print("global cap hit, dropping report from %s" % site)
                self.respond(202, "throttled")
                return
            GLOBAL_SENDS.append(now)

        if CONFIG.get("github_token"):
            # Hashed without the rebuilt parts, so a defect keeps one ticket across deploys.
            fingerprint = hashlib.sha1(
                ("%s|%s" % (site, stable(message)[:300])).encode()).hexdigest()[:12]
            threading.Thread(target=dispatch_issue, args=(
                fingerprint, site, report.get("kind"), message,
                clip(report.get("stack"), 4000), report.get("url"), report.get("userAgent"),
                key[:12],
            ), daemon=True).start()
        self.respond(200, "reported")


def main():
    if CONFIG.get("github_token"):
        threading.Thread(target=keep_verdicts_current, daemon=True).start()
    # Builds otherwise only follow /status.json requests; a rebuild every two minutes keeps the
    # feed inside the heartbeat's fifteen with no visitor.
    threading.Thread(target=status_feed.keep_published, args=(CONFIG, FEED_REBUILD_SECONDS), daemon=True).start()
    # Loopback unless config.json says otherwise: on the Pi a proxy in front of it
    # is the only way in, and in a container the port is published instead.
    listen = CONFIG.get("listen_host", "127.0.0.1")
    server = ThreadingHTTPServer((listen, CONFIG["listen_port"]), Handler)
    print("listening on %s:%d" % (listen, CONFIG["listen_port"]))
    server.serve_forever()


if __name__ == "__main__":
    main()
