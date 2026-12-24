"""How Job Watch reads the outside: HTTPS, GitHub, the ticket queue and Supabase."""
import json
import os
import socket
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request

from JobWatchConfig import DRY

USER_AGENT = "sunday-job-watch/1.0"  # Cloudflare refuses urllib's own
CLAUDE_CREDENTIALS = os.path.expanduser("~/.claude/.credentials.json")
REFRESH = os.path.expanduser("~/bin/supabase-mcp-refresh.py")

# The answers worth asking again for: a gateway with no origin behind it for a moment, and a far side
# asking for a slower pace. Anything else is an answer, and asking again would only repeat it.
AGAIN_CODES = (429, 500, 502, 503, 504)
TRIES = 3
PAUSE = 4  # seconds before the second try, doubled before the third

# Seconds of waiting the whole run may spend asking again. A far side that is down for the length of
# the run spends this once and is then read as unreadable, so the hourly tick cannot be stretched.
WAIT_BUDGET = 60.0
waited = 0.0


class Unreadable(RuntimeError):
    """A source, or part of one, that could not be read. Raised to the summary, never a ticket."""


def http_json(url, headers=None, body=None, timeout=45):
    """One read, asked again when the far side drops it or answers with a gateway fault. Every call this
    routine makes is a read, so asking again can only repeat work nobody sees."""
    global waited
    host = urllib.parse.urlsplit(url).netloc
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method="POST" if data else "GET",
                                     headers=dict({"User-Agent": USER_AGENT, "Accept": "application/json",
                                                   "Content-Type": "application/json"}, **(headers or {})))
    for attempt in range(1, TRIES + 1):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode() or "null"), response.headers
        except urllib.error.HTTPError as error:
            said = error.read().decode("utf-8", "replace")[:200]
            fault = Unreadable("%s answered %d %s" % (host, error.code, said.strip()))
            # api.supabase.com sits behind Cloudflare, which answers 502 for a few seconds whenever its
            # origin restarts; unasked, one such second costs sources and reports attention for nothing.
            again = error.code in AGAIN_CODES
        except (urllib.error.URLError, socket.timeout, TimeoutError, ValueError) as error:
            fault = Unreadable("%s: %s" % (host, getattr(error, "reason", error)))
            again = True
        pause = PAUSE * attempt
        if not again or attempt == TRIES or waited + pause > WAIT_BUDGET:
            raise fault
        waited += pause
        time.sleep(pause)


# GitHub's answer when every routine on this machine shares one token and the burst between them trips its
# per-minute limit: HTTP 403 or 429 saying "rate limit". It lifts within a minute or so, and GitHub asks
# for at least that long between tries, so it gets a longer pause than a gateway fault.
GH_LIMIT_PAUSE = 30


def gh(*args, timeout=90):
    """GitHub, except that an `issue` call goes to the ticket queue."""
    return json.loads(gh_text(*args, timeout=timeout) or "null")


def gh_text(*args, timeout=90):
    """What a `gh` (or `tickets`) call prints. Asked again, within the run's waiting budget, when GitHub
    answers that the token is going too fast; any other failure is an answer."""
    global waited
    command = "tickets" if args[0] == "issue" else "gh"
    for attempt in range(1, TRIES + 1):
        done = subprocess.run((command,) + args, capture_output=True, text=True, timeout=timeout)
        if not done.returncode:
            return done.stdout
        said = (done.stderr or done.stdout).strip()
        fault = Unreadable("%s %s: %s" % (command, " ".join(args[:2]), said[-300:]))
        limited = "rate limit" in said.lower() and ("HTTP 403" in said or "HTTP 429" in said)
        if not limited or attempt == TRIES or waited + GH_LIMIT_PAUSE > WAIT_BUDGET:
            raise fault
        waited += GH_LIMIT_PAUSE
        time.sleep(GH_LIMIT_PAUSE)


def stored_signins():
    try:
        with open(CLAUDE_CREDENTIALS) as handle:
            stored = json.load(handle).get("mcpOAuth") or {}
    except (OSError, ValueError):
        stored = {}
    return [v for k, v in stored.items() if "supabase" in k and isinstance(v, dict) and v.get("accessToken")
            and (v.get("expiresAt") or 0) / 1000 > time.time() + 60]


def management_token():
    # SUPABASE_ACCESS_TOKEN comes from with-credential.py when the vault holds one, else the Supabase sign-in
    # Claude Code keeps on this machine, renewed by ~/bin/supabase-mcp-refresh.py when it has run out.
    token = os.environ.get("SUPABASE_ACCESS_TOKEN")
    if token:
        return token
    usable = stored_signins()
    if not usable and os.path.isfile(REFRESH) and not DRY:
        # The sign-in lives a day. Claude Code renews it in use; on a quiet day the machine's own
        # refresher renews it, the same way the routines that deploy edge functions do.
        subprocess.run(["python3", REFRESH], capture_output=True, timeout=90)
        usable = stored_signins()
    if not usable:
        raise Unreadable("no Supabase management sign-in: the vault holds no supabase-access-token and the "
                         "Supabase sign-in Claude Code keeps here has expired (python3 ~/bin/supabase-mcp-refresh.py)")
    return max(usable, key=lambda v: v.get("expiresAt") or 0)["accessToken"]


def sql(token, ref, query, timeout=60):
    rows, _ = http_json("https://api.supabase.com/v1/projects/%s/database/query" % ref,
                        {"Authorization": "Bearer " + token}, {"query": query}, timeout)
    return rows or []


def rest(ref, table, query, count=False):
    key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
    if not key:
        raise Unreadable("SUPABASE_SERVICE_ROLE_KEY is not set; run under with-credential.py")
    headers = {"apikey": key, "Authorization": "Bearer " + key}
    if count:
        headers.update({"Prefer": "count=exact", "Range": "0-0"})
    rows, answer = http_json("https://%s.supabase.co/rest/v1/%s?%s" % (ref, table, query), headers)
    if count:
        return int((answer.get("Content-Range") or "*/0").rsplit("/", 1)[-1] or 0)
    return rows
