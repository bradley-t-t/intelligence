#!/usr/bin/env python3
"""Takes browser error reports on /report and files one ticket per new fingerprint.
Also serves /status.json and /server.json. A per-IP rate, a cooldown and a global cap guard it."""

import hashlib
import hmac
import json
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import os
import sys

import server_feed
import status_feed
import tickets

# Installed, every module sits beside this file; in a checkout the helpers and the config have folders of their own.
sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "utils", "errors"))
sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "constants", "errors"))
from ErrorReporterConfig import CONFIG  # noqa: E402
from ErrorReporterFilterService import (describes_nothing, extension_only, not_a_reader,  # noqa: E402
                                        origin_allowed, paused_on_purpose)
from ErrorReporterHistoryService import first_visitor, history_note, note_filing, note_report  # noqa: E402
from ErrorReporterMessageUtility import clip, cut_words, lost_file, readable, stable  # noqa: E402
from ErrorReporterVerdictService import held_back, keep_verdicts_current  # noqa: E402

MAX_BODY_BYTES = 32 * 1024
FEED_REBUILD_SECONDS = 120

LOCK = threading.Lock()
PER_IP = {}
DEDUPE = {}
GLOBAL_SENDS = deque()
FILING = set()


def prune(now):
    for ip in [k for k, v in PER_IP.items() if not v or now - v[-1] > 120]:
        del PER_IP[ip]
    for key in [k for k, v in DEDUPE.items() if now - v["last_sent"] > 2 * CONFIG["dedupe_cooldown_seconds"]]:
        del DEDUPE[key]


def dispatch_issue(fingerprint, site, kind, message, stack, page, agent, legacy=None, visitor=""):
    """Files one work ticket per error fingerprint; an open ticket blocks re-dispatch.
    `legacy` is the old hash, checked only against the dismissed ledger, which still uses it."""
    repo = CONFIG["errors_repo"]
    # Counted before anything can turn the report away, so held-back reports are in the total.
    note_report(fingerprint)
    if held_back(fingerprint):
        return
    if legacy and legacy != fingerprint and held_back(legacy):
        return
    if lost_file(message) and first_visitor(fingerprint, visitor):
        print("fp:%s is a lost file only one visitor has met, not dispatching" % fingerprint)
        return
    with LOCK:
        if fingerprint in FILING:
            print("fp:%s is already being filed, not dispatching" % fingerprint)
            return
        FILING.add(fingerprint)
    try:
        open_issues = tickets.request("GET", "/repos/%s/issues?state=open&labels=auto-report&per_page=100" % repo)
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
        issue = tickets.request("POST", "/repos/%s/issues" % repo, {
            "title": "%s: %s (fp:%s)" % (site, cut_words(readable(message), 110), fingerprint),
            "body": body,
            "labels": ["auto-report"],
        })
        number = issue.get("number")
        note_filing(fingerprint, number)
        print("dispatched fp:%s as issue #%s" % (fingerprint, number))
    except Exception as error:
        print("dispatch failed for fp:%s: %s" % (fingerprint, error))
    finally:
        with LOCK:
            FILING.discard(fingerprint)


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
        else:
            self.respond(404, "not found")

    def do_POST(self):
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
            # A lost file waits for a second visitor, so there the cooldown is each visitor's own.
            key = hashlib.sha1(("%s|%s" % (site, message[:300])).encode()).hexdigest()
            sends = "%s|%s" % (key, ip) if lost_file(message) else key
            entry = DEDUPE.get(sends)
            if entry and now - entry["last_sent"] < CONFIG["dedupe_cooldown_seconds"]:
                entry["suppressed"] += 1
                self.respond(202, "deduplicated")
                return

            while GLOBAL_SENDS and now - GLOBAL_SENDS[0] > 300:
                GLOBAL_SENDS.popleft()
            if len(GLOBAL_SENDS) >= CONFIG["global_per_5min"]:
                print("global cap hit, dropping report from %s" % site)
                self.respond(202, "throttled")
                return
            GLOBAL_SENDS.append(now)
            DEDUPE[sends] = {"last_sent": now, "suppressed": 0}

        if CONFIG.get("errors_repo"):
            # Hashed without the rebuilt parts, so a defect keeps one ticket across deploys.
            fingerprint = hashlib.sha1(
                ("%s|%s" % (site, stable(message)[:300])).encode()).hexdigest()[:12]
            threading.Thread(target=dispatch_issue, args=(
                fingerprint, site, report.get("kind"), message,
                clip(report.get("stack"), 4000), report.get("url"), report.get("userAgent"),
                key[:12],
                # Keyed, so the history file holds nothing an address could be read back from.
                hmac.new((CONFIG.get("server_feed_token") or "").encode(), ip.encode(), "sha256").hexdigest()[:16],
            ), daemon=True).start()
        self.respond(200, "reported")


def main():
    if CONFIG.get("errors_repo"):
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
