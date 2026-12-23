#!/usr/bin/env python3
"""Job Watch: reads what the owner's timed jobs left behind and files one `tooling` ticket for each job
that keeps failing or misses its goal. Hourly on Sunday, no Claude turn: job_watch.py [--dry-run]."""
import datetime
import json
import os
import re
import socket
import statistics
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [BASE, os.path.expanduser("~/bin")]
import owner_config  # noqa: E402

DRY = "--dry-run" in sys.argv
CONFIG = next((p for p in (os.path.join(BASE, "jobs.json"),
                           os.path.join(BASE, os.pardir, os.pardir, "constants", "jobs", "jobs.json"))
               if os.path.isfile(p)), None)
USER_AGENT = "sunday-job-watch/1.0"  # Cloudflare refuses urllib's own
UTC = datetime.timezone.utc
NOW = datetime.datetime.now(UTC)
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


def gh(*args, timeout=90):
    """GitHub, except that an `issue` call goes to the ticket queue."""
    command = "tickets" if args[0] == "issue" else "gh"
    done = subprocess.run((command,) + args, capture_output=True, text=True, timeout=timeout)
    if done.returncode:
        raise Unreadable("%s %s: %s" % (command, " ".join(args[:2]), (done.stderr or done.stdout).strip()[-300:]))
    return json.loads(done.stdout or "null")


def when(text):
    """An ISO or Postgres timestamp as an aware UTC datetime."""
    text = text.strip().replace(" ", "T", 1).replace("Z", "+00:00")
    text = re.sub(r"([+-]\d\d)$", r"\1:00", text)
    text = re.sub(r"\.(\d{1,6})\d*", lambda m: "." + m.group(1).ljust(6, "0"), text)
    moment = datetime.datetime.fromisoformat(text)
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def local(moment):
    return moment.astimezone().strftime("%-d %b %Y %-I:%M %p %Z")


def tally(number, one, many):
    """A count with the word that fits it: `1 run`, `11 runs`."""
    return "%d %s" % (number, one if number == 1 else many)


def span(seconds):
    seconds = int(seconds)
    if seconds < 3600:
        return "%d min" % max(1, seconds // 60)
    if seconds < 86400:
        return "%dh %dm" % (seconds // 3600, seconds % 3600 // 60)
    return "%dd %dh" % (seconds // 86400, seconds % 86400 // 3600)


def clean_error(text, limit=200):
    """The first line of an error, without page markup, a subject phrase, an address or a token, so a
    ticket never carries a secret, a lead's name or a message's contents."""
    line = (text or "").strip().splitlines()[0] if (text or "").strip() else ""
    line = line.split("<", 1)[0].split("{", 1)[0].strip()
    head, sep, tail = line.partition(": ")
    if sep and " " in head and tail:
        line = tail  # "<what it was working on>: <what went wrong>" keeps only what went wrong
    line = re.sub(r"[\w.+-]+@[\w-]+\.[\w.-]+", "[address]", line)
    line = re.sub(r"\+?\d[\d ().-]{8,}\d", "[number]", line)
    line = re.sub(r"https?://\S+", lambda m: m.group(0).split("?", 1)[0], line)
    line = re.sub(r"\b[A-Za-z0-9_\-]{28,}\b", "[redacted]", line)
    return (line[:limit] + "...") if len(line) > limit else line


class Cron:
    """A five-field cron line, read in UTC as GitHub, Vercel and pg_cron read theirs."""
    NAMES = {n: i for i, n in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
    NAMES.update({n: i for i, n in enumerate("sun mon tue wed thu fri sat".split())})

    def __init__(self, text):
        parts = text.split()
        if len(parts) != 5:
            raise ValueError("not a five-field cron line: %r" % text)
        self.text = text
        self.minute, self.hour, self.dom, self.month, self.dow = (
            self.field(part, low, high) for part, (low, high) in
            zip(parts, ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))))
        self.dow = {d % 7 for d in self.dow}
        self.dom_any, self.dow_any = parts[2] in ("*", "?"), parts[4] in ("*", "?")

    def field(self, text, low, high):
        values = set()
        for part in text.lower().split(","):
            step = 1
            if "/" in part:
                part, step = part.split("/")
                step = int(step)
            if part in ("*", "?"):
                first, last = low, high
            elif "-" in part:
                first, last = (int(self.NAMES.get(x, x)) for x in part.split("-"))
            else:
                first = int(self.NAMES.get(part, part))
                last = high if step > 1 else first
            values.update(range(first, last + 1, step))
        return values

    def matches(self, t):
        if t.minute not in self.minute or t.hour not in self.hour or t.month not in self.month:
            return False
        dom, dow = t.day in self.dom, (t.isoweekday() % 7) in self.dow
        if self.dom_any and self.dow_any:
            return True
        if self.dom_any or self.dow_any:
            return dow if self.dom_any else dom
        return dom or dow

    def fires(self, start, end):
        """Every minute in (start, end] the line fires at."""
        t = start.astimezone(UTC).replace(second=0, microsecond=0) + datetime.timedelta(minutes=1)
        found = []
        while t <= end:
            if t.hour not in self.hour:
                t = t.replace(minute=0) + datetime.timedelta(hours=1)
                continue
            if self.matches(t):
                found.append(t)
            t += datetime.timedelta(minutes=1)
        return found


def finding(key, title, purpose, facts, links, match=()):
    return {"key": key, "title": "%s (job:%s)" % (title, key), "match": [m for m in match if m],
            "body": "\n".join(
                ["Job Watch found this on its hourly read.", "",
                 "**What the job is for:** %s" % purpose, "", "**What it found**"]
                + ["- %s" % f for f in facts] + ["", "**Where to look**"] + ["- %s" % l for l in links])}


# When this queue last closed each job's ticket. A job is judged only on runs since then, or the same
# ticket is refiled; the stopped-running check ignores this floor.
JUDGED_FROM = {}


def judged_from(key):
    """The ticket last closed for this job key, as (the moment it closed, its number), or (None, None)."""
    if key not in JUDGED_FROM:
        tickets = owner_config.get("github.tickets")
        tag, best = "(job:%s)" % key, (None, None)
        closed = gh("issue", "list", "-R", tickets, "--state", "closed", "-L", "20", "--search",
                    '"job:%s" in:title' % key, "--json", "number,title,closedAt") if tickets else []
        for issue in closed or []:
            if tag in (issue.get("title") or "") and issue.get("closedAt"):
                moment = when(issue["closedAt"])
                if best[0] is None or moment > best[0]:
                    best = (moment, issue["number"])
        JUDGED_FROM[key] = best
    return JUDGED_FROM[key]


def judged_since(key, hours):
    """The oldest run a job is judged on: `hours` back, or the close of its last ticket if that is later."""
    floor = NOW - datetime.timedelta(hours=hours)
    fixed, ticket = judged_from(key)
    return (max(floor, fixed) if fixed else floor), fixed, ticket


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


# The (repository, cron path) pairs a source above reads run records for, filled as each one reads.
WATCHED = set()


def jobs(conf, notes):
    """A job in TaylorURL's job_runs (the billing reminders), against the crons in its vercel.json, whose last
    runs all failed, over half of whose runs in 24 h failed, or that stopped starting."""
    ref, repo = conf["project"], conf["repo"]
    owner, name = repo.split("/")
    trees = " ".join('t%d: object(expression: "HEAD:%s") { ... on Tree { entries { name object { ... on Blob '
                     '{ text } } } } }' % (i, path) for i, path in enumerate(conf["routes"]))
    query = ('query { repository(owner: "%s", name: "%s") { vercel: object(expression: "HEAD:vercel.json") '
             '{ ... on Blob { text } } %s } }' % (owner, name, trees))
    found = gh("api", "graphql", "-f", "query=" + query)["data"]["repository"]
    crons = {c["path"].strip("/"): c["schedule"] for c in json.loads(found["vercel"]["text"]).get("crons", [])}
    found_jobs = []
    for i, (path, table) in enumerate(conf["routes"].items()):
        for entry in (found.get("t%d" % i) or {}).get("entries", []):
            text = (entry.get("object") or {}).get("text") or ""
            route = "%s/%s" % (path, entry["name"].rsplit(".", 1)[0])
            job = re.search(r"runJob\(\{[\s\S]{0,200}?job:\s*'([\w-]+)'", text)
            if route in crons and job:
                top = re.match(r"\s*(/\*\*[\s\S]*?\*/|(?://[^\n]*\n)+)", text)
                purpose = re.sub(r"\s+", " ", re.sub(r"^\s*(/\*\*|\*/|\*|//)", "", top.group(1), flags=re.M)
                                 if top else "").replace("*/", "").strip()
                found_jobs.append((table, job.group(1), route, crons[route], purpose or "a TaylorURL cron job"))
                WATCHED.add((repo, route))
    if not found_jobs:
        raise Unreadable("no cron in %s/vercel.json maps to a run table" % repo)

    settle = datetime.timedelta(minutes=conf["unfinished_after_minutes"])
    results = []
    for table, job, route, schedule, purpose in found_jobs:
        key = "taylorurl-%s" % job
        floor, fixed, ticket = judged_since(key, 24)
        since = floor.strftime("%Y-%m-%dT%H:%M:%SZ")
        recent = rest(ref, table, "select=started_at,finished_at,error&job=eq.%s&order=started_at.desc&limit=12" % job)
        day = rest(ref, table, "select=started_at,finished_at,error&job=eq.%s&started_at=gte.%s&limit=2000"
                   % (job, since))

        def failed(run):
            return bool(run["error"]) or (not run["finished_at"] and NOW - when(run["started_at"]) > settle)

        settled = [r for r in recent if r["finished_at"] or NOW - when(r["started_at"]) > settle]
        # Failure is counted only over the runs since this job's last ticket closed, never the ones that
        # ticket was filed about.
        judged = [r for r in settled if when(r["started_at"]) > floor]
        if len(judged) < len(settled) and fixed:
            notes.append("jobs: `%s` is judged from the close of ticket #%d (%s): %s counted, %s before it "
                         "left out" % (job, ticket, local(fixed), tally(len(judged), "run", "runs"),
                                       tally(len(settled) - len(judged), "run", "runs")))
        streak = judged[:conf["failed_in_a_row"]]
        day_settled = [r for r in day if r["finished_at"] or NOW - when(r["started_at"]) > settle]
        day_failed = [r for r in day_settled if failed(r)]
        links = ["Route: https://github.com/%s/blob/main/%s.js (cron `%s`, UTC)" % (repo, route, schedule),
                 "Rows: `%s` where `job = '%s'` in the TaylorURL Supabase project" % (table, job)]
        last_start = when(recent[0]["started_at"]) if recent else None
        missed = Cron(schedule).fires(last_start or NOW - datetime.timedelta(hours=24),
                                      NOW - datetime.timedelta(minutes=conf["slack_minutes"]))
        if len(missed) >= conf["missed_starts"]:
            facts = (["The last run started %s (%s ago)." % (local(last_start), span((NOW - last_start).total_seconds()))]
                     if last_start else ["`%s` holds no run for this job at all." % table])
            facts.append("Its cron should have started it %d times since%s, and no run was recorded."
                         % (len(missed), "" if last_start else " this time yesterday"))
            results.append(finding(key, "TaylorURL job `%s` has stopped running" % job, purpose,
                                   facts, links, ["%s.js" % route]))
            continue
        losing = (len(streak) == conf["failed_in_a_row"] and all(failed(r) for r in streak)) or (
            len(day_settled) >= 3 and len(day_failed) * 2 > len(day_settled))
        if not losing:
            continue
        last = next((r for r in judged if failed(r)), None)
        error = clean_error(last["error"]) if last and last["error"] else "the run never finished"
        window = "since its last ticket closed %s" % local(fixed) if fixed and fixed > NOW - datetime.timedelta(
            hours=24) else "in the last 24 hours"
        facts = ["%d of its %d runs %s failed; the last %d in a row %s."
                 % (len(day_failed), len(day_settled), window, len(streak),
                    "all failed" if all(failed(r) for r in streak) else "did not all fail"),
                 "Last error: `%s`" % error]
        if last and last["error"]:
            prefix = re.sub(r"[*,()\"\\]", "", (last["error"] or "").splitlines()[0])[:60]
            first = rest(ref, table, "select=started_at&job=eq.%s&error=like.%s*&order=started_at.asc&limit=1"
                         % (job, urllib.parse.quote(prefix)))
            if first:
                start = when(first[0]["started_at"])
                total = rest(ref, table, "select=id&job=eq.%s&started_at=gte.%s" % (job, urllib.parse.quote(
                    first[0]["started_at"])), count=True)
                bad = rest(ref, table, "select=id&job=eq.%s&started_at=gte.%s&error=not.is.null" % (
                    job, urllib.parse.quote(first[0]["started_at"])), count=True)
                facts.append("This error first appeared %s; %d of the %d runs since then failed."
                             % (local(start), bad, total))
        results.append(finding(key, "TaylorURL job `%s` keeps failing" % job, purpose, facts, links,
                               ["%s.js" % route]))
    notes.append("jobs: %d scheduled jobs read" % len(found_jobs))
    return results


CALL_URL = re.compile(r"url\s*:=\s*'([^']+)'|'(https?://[^']+)'")
CALL_TIMEOUT = re.compile(r"timeout_milliseconds\s*:=\s*(\d+)")


def read_answers(token, project, conf, fields):
    """The answers pg_net keeps, newest first, with whatever extra fields are asked for. None where the read
    itself was refused, so the caller can ask again for less."""
    try:
        return sql(token, project["ref"], "select id, status_code, timed_out, error_msg, created, "
                                          "left(content, 400) as content%s from net._http_response "
                                          "order by id desc limit %d" % (fields, int(conf["calls_read"])))
    except Unreadable:
        return None


def body_said(response):
    """The top-level `error` an answer's body carries, read in SQL so the length of the body does not matter.
    `content` is selected cut short to keep the read cheap, and a cut body is not JSON, so parsing it here
    loses the error of every answer longer than the cut. Falls back to parsing on a project whose Postgres
    is too old for the SQL reading, where only a body short enough to arrive whole can be read."""
    if "body_error" in response:
        return response["body_error"] or ""
    try:
        return ((json.loads(response["content"] or "") or {}).get("error") or "")
    except (ValueError, AttributeError):
        return ""


def call_failed(response):
    """Whether one pg_net answer is a failure: no answer, a timeout, a status outside 2xx, or a JSON body
    whose top-level `error` is set or whose top-level `ok` is false."""
    if response["timed_out"] or response["error_msg"] or not 200 <= (response["status_code"] or 0) < 300:
        return True
    return bool(body_said(response)) or (response.get("body_ok") or "").lower() == "false"


def call_answer(response):
    if response["timed_out"]:
        return "timed out"
    if response["error_msg"]:
        return clean_error(response["error_msg"])
    said = body_said(response)
    if not said and (response.get("body_ok") or "").lower() == "false":
        said = "the body reports ok false"
    return ("status %s" % response["status_code"]) + (": %s" % clean_error(str(said)) if said else "")


def silent_calls(token, project, runs, conf):
    """A pg_cron job that calls a URL through pg_net counts as succeeded once the call is queued, so a call
    that fails every time never shows in cron.job_run_details. This reads the answers pg_net keeps in
    net._http_response, gives each to the latest run of a calling job that started before it within that
    call's timeout, and finds a URL whose last answers all failed, or whose runs got no answer at all."""
    jobs_calling = sql(token, project["ref"], "select jobid, jobname, schedule, command from cron.job where active "
                                              "and command ~* 'net\\.http_(get|post|delete)'")
    if not jobs_calling:
        return []
    # The whole body is never selected - some are long and this reads every answer in the project - so the two
    # fields a failure hides in are pulled out in SQL, where the length of the body does not matter. `content`
    # stays cut short for the record alone. `is json object` needs Postgres 16, so an older project falls back
    # to the plain read and to parsing whatever arrived whole.
    answers = read_answers(token, project, conf, ", case when content is json object then (content::jsonb)->>'error' "
                                                 "end as body_error, case when content is json object then "
                                                 "(content::jsonb)->>'ok' end as body_ok")
    if answers is None:
        answers = read_answers(token, project, conf, "") or []
    targets = {}
    for job in jobs_calling:
        found = CALL_URL.search(job["command"])
        if not found:
            continue
        url = (found.group(1) or found.group(2)).split("?", 1)[0]
        limit = CALL_TIMEOUT.search(job["command"])
        targets[job["jobid"]] = (url, datetime.timedelta(seconds=(int(limit.group(1)) if limit else 5000) / 1000.0 + 60),
                                 job["jobname"] or "job %s" % job["jobid"], job["schedule"])
    starts = sorted((when(r["start_time"]), r["jobid"]) for r in runs
                    if r["jobid"] in targets and r["status"] == "succeeded")
    oldest = when(answers[-1]["created"]) if answers else NOW - datetime.timedelta(hours=conf["calls_kept_hours"])
    by_url = {}
    for answer in answers:
        moment = when(answer["created"])
        before = [s for s in starts if s[0] <= moment]
        if before and moment - before[-1][0] <= targets[before[-1][1]][1]:
            by_url.setdefault(targets[before[-1][1]][0], []).append(answer)
    results = []
    for url in sorted({t[0] for t in targets.values()}):
        names = sorted({t[2] for t in targets.values() if t[0] == url})
        schedules = sorted({t[3] for t in targets.values() if t[0] == url})
        got = sorted(by_url.get(url, []), key=lambda a: a["id"], reverse=True)
        streak = got[:conf["failed_in_a_row"]]
        # Runs old enough to have been answered and young enough that pg_net still keeps the answer.
        due = [s for s in starts if targets[s[1]][0] == url and oldest < s[0] < NOW - targets[s[1]][1]]
        slug = re.sub(r"[^a-z0-9]+", "-", urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1].lower()).strip("-")
        key = "pgnet-%s-%s" % (re.sub(r"[^a-z0-9]+", "-", project["name"].lower()).strip("-"), slug or "call")
        links = ["`net._http_response` in project `%s` (pg_net keeps answers for a few hours)" % project["ref"],
                 "https://supabase.com/dashboard/project/%s/integrations/cron/jobs" % project["ref"],
                 "https://supabase.com/dashboard/project/%s/functions" % project["ref"]]
        purpose = "a call pg_cron makes to `%s` on `%s` (UTC) in %s, through %s" % (
            url, "`, `".join(schedules), project["name"], ", ".join("`%s`" % n for n in names))
        if not got and len(due) >= conf["failed_in_a_row"]:
            results.append(finding(key, "pg_cron call to `%s` in Supabase project %s gets no answer" % (slug, project["name"]),
                                   purpose, ["%s that called it since %s counted as succeeded, and pg_net holds no answer "
                                             "for any of them." % (tally(len(due), "run", "runs"), local(oldest))], links))
            continue
        if len(streak) < conf["failed_in_a_row"] or not all(call_failed(a) for a in streak):
            continue
        ok = next((a for a in got if not call_failed(a)), None)
        facts = ["Its last %d calls failed, while pg_cron counted every run as succeeded; %d of the %d answers pg_net "
                 "still keeps failed." % (len(streak), sum(call_failed(a) for a in got), len(got)),
                 "Last answer: `%s`" % call_answer(streak[0]),
                 ("The last call that worked was answered %s." % local(when(ok["created"]))) if ok else
                 "None of the answers pg_net keeps, back to %s, worked." % local(oldest)]
        results.append(finding(key, "pg_cron call to `%s` in Supabase project %s keeps failing" % (slug, project["name"]),
                               purpose, facts, links))
    return results


def pg_cron(conf, notes):
    """A pg_cron job whose last runs all failed, in every Supabase project that has pg_cron."""
    token = management_token()
    projects, _ = http_json("https://api.supabase.com/v1/projects", {"Authorization": "Bearer " + token})
    results, unread, with_cron, with_calls = [], [], 0, 0
    # A project whose jobs must be read every run. A sign-in that cannot see one (the Supabase MCP sign-in
    # cannot see Smyrna Tools) would otherwise leave its pruning jobs unwatched with nobody told.
    seen = {p.get("ref") or p.get("id") for p in projects or []}
    for ref, name in conf.get("must_read", {}).items():
        if ref not in seen:
            unread.append("%s (%s is not among the projects this sign-in lists; Job Watch reads it with the "
                          "vault's supabase-access-token)" % (name, ref))
    for project in projects or []:
        if project.get("status") != "ACTIVE_HEALTHY":
            notes.append("pg_cron: %s skipped, status %s" % (project["name"], project.get("status")))
            continue
        try:
            if not sql(token, project["ref"], "select 1 from pg_extension where extname = 'pg_cron'"):
                continue
            with_cron += 1
            # The project's newest runs, and each active job's own newest few beside them: a sweep every 30
            # seconds fills the newest runs within a day, which alone would never hold a nightly job's last
            # three nights.
            rows = sql(token, project["ref"],
                       "select j.jobid, j.jobname, j.schedule, d.status, d.start_time, left(d.return_message, 400) "
                       "as message from ((select runid, jobid, status, start_time, return_message from "
                       "cron.job_run_details order by runid desc limit %d) union (select o.runid, o.jobid, o.status, "
                       "o.start_time, o.return_message from cron.job a cross join lateral (select runid, jobid, "
                       "status, start_time, return_message from cron.job_run_details r where r.jobid = a.jobid "
                       "order by r.runid desc limit %d) o where a.active)) d join cron.job j on j.jobid = d.jobid "
                       "where j.active order by d.start_time desc, d.runid desc"
                       % (int(conf["runs_read"]), int(conf["runs_per_job"])))
            calls = silent_calls(token, project, rows, conf)
        except Unreadable as error:
            unread.append("%s (%s)" % (project["name"], error))
            continue
        results += calls
        with_calls += bool(calls)
        runs = {}
        for row in rows:
            runs.setdefault(row["jobid"], []).append(row)
        for jobid, history in runs.items():
            done = [r for r in history if r["status"] in ("succeeded", "failed")]
            streak = done[:conf["failed_in_a_row"]]
            if len(streak) < conf["failed_in_a_row"] or any(r["status"] != "failed" for r in streak):
                continue
            ok = next((r for r in done if r["status"] == "succeeded"), None)
            day = [r for r in done if when(r["start_time"]) > NOW - datetime.timedelta(hours=24)]
            name = history[0]["jobname"] or "job %s" % jobid
            key = "pgcron-%s-%s" % (re.sub(r"[^a-z0-9]+", "-", project["name"].lower()).strip("-"),
                                    re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-"))
            facts = ["Its last %d runs failed; %d of %d in the last 24 hours failed."
                     % (len(streak), sum(r["status"] == "failed" for r in day), len(day)),
                     "Last error: `%s`" % clean_error(history[0]["message"]),
                     ("The last run that succeeded started %s." % local(when(ok["start_time"]))) if ok else
                     "None of the last %d recorded runs succeeded." % len(done)]
            results.append(finding(key, "pg_cron job `%s` in Supabase project %s keeps failing" % (name, project["name"]),
                                   "a database job pg_cron runs on `%s` (UTC) in %s" % (history[0]["schedule"], project["name"]),
                                   facts, ["`cron.job_run_details` where `jobid = %s` in project `%s`" % (jobid, project["ref"]),
                                           "https://supabase.com/dashboard/project/%s/integrations/cron/jobs" % project["ref"]]))
    notes.append("pg_cron: %d projects, %d with pg_cron, %d with failing pg_net calls"
                 % (len(projects or []), with_cron, with_calls))
    if unread:
        raise Unreadable("pg_cron could not read %s" % "; ".join(unread), results)
    return results


def feeds(conf, notes):
    """A live feed whose newest reading is older than `stale_minutes` inside the hours it must be live. Each
    entry names a Supabase row holding when each part of the feed last wrote, so a feed that stops (a browser
    closed, a tab signed out) is a ticket within the hour rather than something the owner finds."""
    import zoneinfo
    token = management_token()
    results, unread, read = [], [], 0
    for feed in conf:
        zone = zoneinfo.ZoneInfo(feed["zone"])
        here = NOW.astimezone(zone)
        start, end = (datetime.datetime.combine(here.date(), datetime.time.fromisoformat(t), zone)
                      for t in (feed["from"], feed["until"]))
        if not start <= here < end:
            notes.append("feeds: %s not read, outside %s to %s %s" % (feed["name"], feed["from"], feed["until"], feed["zone"]))
            continue
        columns = list(feed["stamps"]) + [c for pair in feed.get("status", {}).items() for c in pair]
        try:
            rows = sql(token, feed["project"], "select %s from %s where %s"
                       % (", ".join(columns), feed["table"], feed["where"]))
        except Unreadable as error:
            unread.append("%s (%s)" % (feed["name"], error))
            continue
        if not rows:
            unread.append("%s (no row in %s where %s)" % (feed["name"], feed["table"], feed["where"]))
            continue
        read += 1
        row, limit = rows[0], datetime.timedelta(minutes=feed["stale_minutes"])
        # A part counts from when the hours began, so a feed that never wrote today reads as stale once
        # `stale_minutes` have passed since the start, not from a reading left over from yesterday.
        stale = []
        for column, part in feed["stamps"].items():
            last = when(row[column]) if row.get(column) else None
            if NOW - max(last or start, start) > limit:
                stale.append((part, column, last))
        if not stale:
            continue
        facts = ["Its %s readings last arrived %s (`%s.%s`), more than %d minutes ago inside the hours it must be live."
                 % (part, ("%s, %s ago" % (local(last), span((NOW - last).total_seconds()))) if last else "never",
                    feed["table"], column, feed["stale_minutes"]) for part, column, last in stale]
        for status, detail in feed.get("status", {}).items():
            facts.append("`%s` reads `%s`%s." % (status, row.get(status),
                                                 (", detail: `%s`" % clean_error(row[detail])) if row.get(detail) else ""))
        results.append(finding(feed["key"], "%s stopped: no %s reading for over %d minutes"
                               % (feed["name"], " or ".join(p for p, _, _ in stale), feed["stale_minutes"]),
                               feed["purpose"], facts, feed["links"]))
    notes.append("feeds: %d read, %d stale" % (read, len(results)))
    if unread:
        raise Unreadable("feeds could not read %s" % "; ".join(unread), results)
    return results


SITE_VERCEL = """query($o: String!, $n: String!) { repository(owner: $o, name: $n) {
  object(expression: "HEAD:vercel.json") { ... on Blob { text } } } }"""


def dotenv_value(blob, key):
    """One value out of a stored .env, for a site whose secret the vault keeps only as the whole file."""
    for line in (blob or "").splitlines():
        name, sep, value = line.strip().partition("=")
        if sep and name.strip() == key:
            return value.strip().strip("'\"")
    return None


def site_rows(entry, token_for, columns):
    """Every run the entry's record holds inside its window, newest first, and the newest of all, from a
    route the site serves itself or from a table in a Supabase project of the owner's."""
    ran_at, hours = entry["ran_at"], entry.get("window_hours", 24)
    # A route serves a site whose database is not Supabase and so cannot be reached from here at all; it
    # answers `{"runs": [...]}` behind the same bearer its crons take, and the vault holds that secret.
    if entry.get("url"):
        secret = entry["secret"]
        held = os.environ.get(secret["env"])
        if not held:
            raise Unreadable("%s is not set; run under with-credential.py with %s"
                             % (secret["env"], secret["credential"]))
        value = dotenv_value(held, secret["key"]) if secret.get("key") else held
        if not value:
            raise Unreadable("%s holds no %s" % (secret["credential"], secret.get("key")))
        since = (NOW - datetime.timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
        joiner = "&" if "?" in entry["url"] else "?"
        # Asked for this job's runs alone, so a job that runs every few minutes cannot crowd a daily one
        # out of the route's row cap; a route that predates `job` ignores it and the filter below holds.
        answer, _ = http_json("%s%ssince=%s&job=%s" % (entry["url"], joiner, urllib.parse.quote(since),
                                                       urllib.parse.quote(entry["job"])),
                              {"Authorization": "Bearer " + value})
        runs = (answer or {}).get("runs")
        if runs is None:
            raise Unreadable("%s answered no runs list" % entry["url"])
        mine = [r for r in runs if r.get("job") == entry["job"]]
        mine.sort(key=lambda r: r[ran_at], reverse=True)
        # The route is asked for the window and nothing before it, so the newest pass it knows of is
        # the newest inside the window; a job that stopped before it reads as a record with none.
        return mine, mine[:1]
    table, ref = entry["table"], entry["project"]
    # The management sign-in, because the service-role key this routine runs under reaches the TaylorURL
    # project and no other.
    token = token_for()
    rows = sql(token, ref, "select %s from %s where %s > now() - interval '%d hours' order by %s desc "
                           "limit %d" % (", ".join(columns), table, ran_at, hours, ran_at,
                                         entry.get("rows_read", 3000)))
    # The newest pass of all, so a job that stopped before the window is read as stopped rather
    # than as a table with nothing in it.
    newest = rows or sql(token, ref, "select %s from %s order by %s desc limit 1"
                         % (", ".join(columns), table, ran_at))
    return rows, newest


def site_runs(conf, notes):
    """A cron on one of the owner's sites other than TaylorURL (`jobs` reads that one), judged from the run
    record the site keeps itself where jobs.json says. Runs before `vercel`, which takes these as watched."""
    if not conf:
        return []
    held = {}

    def token_for():
        # Asked for only by an entry that needs it, so a run with none does not fail on the sign-in.
        if "token" not in held:
            held["token"] = management_token()
        return held["token"]

    results, unread, read = [], [], 0
    for entry in conf:
        repo, route = entry["repo"], entry["route"].strip("/")
        job = entry.get("job") or route.rsplit("/", 1)[-1]
        key = "site-%s-%s" % (repo.split("/")[1].lower(), job)
        site = entry.get("site") or repo.split("/")[1]
        # The entry names the column that says when a pass went and the one that says whether it came out clean.
        ran_at, ok_column = entry["ran_at"], entry.get("ok")
        error_column, done_column = entry.get("error"), entry.get("finished_at")
        hours = entry.get("window_hours", 24)
        settle = datetime.timedelta(minutes=entry.get("unfinished_after_minutes", 60))
        columns = [c for c in (ran_at, ok_column, error_column, done_column) if c]
        try:
            owner, name = repo.split("/")
            # The schedule is read from the repository's own vercel.json, so it is stated in one place only.
            text = ((gh("api", "graphql", "-f", "query=" + SITE_VERCEL, "-f", "o=" + owner, "-f", "n=" + name)
                     ["data"]["repository"] or {}).get("object") or {}).get("text") or ""
            crons = {c["path"].split("?", 1)[0].strip("/"): c["schedule"]
                     for c in json.loads(text).get("crons") or []}
            if route not in crons:
                raise Unreadable("%s/vercel.json has no cron for /%s" % (repo, route))
            schedule = crons[route]
            rows, newest = site_rows(entry, token_for, columns)
        except Unreadable as error:
            unread.append("%s /%s: %s" % (repo, route, error.args[0]))
            continue
        # Read here means judged here: `vercel` must not call a route watched that this entry could not read.
        WATCHED.add((repo, route))
        read += 1

        def failed(row):
            if error_column and row.get(error_column):
                return True
            if ok_column and row.get(ok_column) is False:
                return True
            # A run that opened and never closed is a failure once it is past the time one takes.
            return bool(done_column) and not row.get(done_column) and NOW - when(row[ran_at]) > settle

        def over(row):
            return not done_column or row.get(done_column) or NOW - when(row[ran_at]) > settle

        where = ("Rows: `%s` in Supabase project `%s`" % (entry["table"], entry["project"])
                 if not entry.get("url") else "Rows: `%s` on the site itself" % entry["url"])
        links = ["Route: https://github.com/%s/blob/main/%s" % (repo, entry.get("file") or route), where,
                 "Schedule: https://github.com/%s/blob/HEAD/vercel.json (cron `%s`, UTC)" % (repo, schedule)]
        purpose = entry.get("purpose") or "a timed job on %s, whose record is the only place a failed pass shows" % site
        day = [r for r in rows if over(r)]
        floor, fixed, ticket = judged_since(key, hours)
        judged = [r for r in day if when(r[ran_at]) > floor]
        if len(judged) < len(day) and fixed:
            notes.append("site_runs: `%s` is judged from the close of ticket #%d (%s): %s counted, %s before it "
                         "left out" % (job, ticket, local(fixed), tally(len(judged), "pass", "passes"),
                                       tally(len(day) - len(judged), "pass", "passes")))
        last = when(newest[0][ran_at]) if newest else None
        # With no pass, judge the whole window, but never before `recording_since`: a job whose
        # table began this morning has missed nothing.
        began = when(entry["recording_since"]) if entry.get("recording_since") else None
        from_when = last or max(NOW - datetime.timedelta(hours=hours), began or NOW - datetime.timedelta(hours=hours))
        missed = Cron(schedule).fires(from_when,
                                      NOW - datetime.timedelta(minutes=entry.get("slack_minutes", 30)))
        if len(missed) >= entry.get("missed_starts", 3):
            facts = (["The last pass ran %s (%s ago)." % (local(last), span((NOW - last).total_seconds()))]
                     if last else ["The record holds no pass in the %d hours read." % hours])
            facts.append("Its cron should have started it %d times since%s, and no pass was recorded."
                         % (len(missed), "" if last else " this time yesterday"))
            results.append(finding(key, "%s job `%s` has stopped running" % (site, job), purpose, facts, links))
            continue
        streak = judged[:entry.get("failed_in_a_row", 3)]
        day_failed = [r for r in judged if failed(r)]
        losing = (len(streak) == entry.get("failed_in_a_row", 3) and all(failed(r) for r in streak)) or (
            len(judged) >= 3 and len(day_failed) * 2 > len(judged))
        if not losing:
            continue
        bad = next((r for r in judged if failed(r)), None)
        window = ("since its last ticket closed %s" % local(fixed) if fixed and len(judged) < len(day)
                  else "in the last %d hours" % hours)
        facts = ["%d of its %d passes %s came out bad; the last %d in a row %s."
                 % (len(day_failed), len(judged), window, len(streak),
                    "all did" if all(failed(r) for r in streak) else "did not all")]
        if bad is not None and error_column and bad.get(error_column):
            facts.append("Last error: `%s`" % clean_error(str(bad[error_column])))
        elif bad is not None and done_column and not bad.get(done_column):
            facts.append("The last bad pass opened %s and never closed." % local(when(bad[ran_at])))
        else:
            facts.append("The record says the pass was not clean; the site's own logs say why.")
        results.append(finding(key, "%s job `%s` keeps coming out bad" % (site, job), purpose, facts, links))
    notes.append("site_runs: %d of %d run records read" % (read, len(conf)))
    if unread:
        raise Unreadable("site_runs could not read %s" % "; ".join(unread), results)
    return results


VERCEL_REPOS = """query($o: String!, $after: String) { repositoryOwner(login: $o) { repositories(first: 100,
  after: $after, isArchived: false, ownerAffiliations: OWNER) { pageInfo { hasNextPage endCursor } nodes { nameWithOwner
  object(expression: "HEAD:vercel.json") { ... on Blob { text } } } } } }"""


def vercel(conf, notes):
    """Every cron in an owner repository's vercel.json that leaves no run record a source here reads. Runs
    after `jobs` and `site_runs`, whose watched routes it takes as read."""
    if not WATCHED:
        raise Unreadable("the jobs source read no watched route this run, so no cron can be judged unwatched")
    ignored = conf.get("ignore") or {}
    results, total, left = [], 0, 0
    for owner in owner_config.get("github.owners") or []:
        after = None
        while True:
            args = ["api", "graphql", "-f", "query=" + VERCEL_REPOS, "-f", "o=" + owner]
            if after:
                args += ["-f", "after=" + after]
            page = gh(*args)["data"]["repositoryOwner"]["repositories"]
            for repo in page["nodes"]:
                text = (repo.get("object") or {}).get("text") or ""
                if '"crons"' not in text:
                    continue
                name = repo["nameWithOwner"]
                try:
                    crons = json.loads(text).get("crons") or []
                except ValueError:
                    raise Unreadable("%s/vercel.json is not JSON" % name, results)
                total += len(crons)
                bare_paths = [(c.get("path") or "").split("?", 1)[0].strip("/") for c in crons]
                # Vercel keeps a cron's result only in its own logs: each is named on its repo's ticket until
                # a source reads its run row or `vercel.ignore` in jobs.json says, with why, it needs none.
                unwatched = [(path, c.get("schedule")) for path, c in zip(bare_paths, crons)
                             if (name, path) not in WATCHED and "%s /%s" % (name, path) not in ignored]
                if not unwatched:
                    continue
                left += len(unwatched)
                key = "vercel-unwatched-%s" % name.split("/")[1].lower()
                results.append(finding(
                    key, "%d Vercel cron job%s in %s leave%s no run record" % (
                        len(unwatched), "" if len(unwatched) == 1 else "s", name, "s" if len(unwatched) == 1 else ""),
                    "every timed job on Vercel leaves a run record that Job Watch reads, so one that fails on "
                    "every run is ticketed instead of failing with nobody told",
                    ["`/%s` on `%s` (UTC) writes no run record Job Watch reads." % (p, s) for p, s in unwatched]
                    + ["Vercel keeps a cron's result only in its own logs, which nothing on the Pi reads."],
                    ["Schedule: https://github.com/%s/blob/HEAD/vercel.json" % name,
                     "The pattern: TaylorURL/taylorurl-com `lib/services/jobs/JobRuntimeService.js` "
                     "(`runJob` opens a run row before the work and closes it with the error), read by the "
                     "`jobs` source of Job Watch through `jobs.routes` in `jobs.json`",
                     "A cron that needs no record (one that only keeps a function warm) goes under "
                     "`vercel.ignore` in `jobs.json` as `\"%s /<path>\": \"<why>\"`" % name]))
            if not page["pageInfo"]["hasNextPage"]:
                break
            after = page["pageInfo"]["endCursor"]
    notes.append("vercel: %d crons in vercel.json files, %d with a run record read, %d ignored, %d unwatched"
                 % (total, len(WATCHED), len(ignored), left))
    return results


WORKFLOWS = """query($o: String!, $after: String) { repositoryOwner(login: $o) { repositories(first: 50, after: $after,
  isArchived: false, ownerAffiliations: OWNER) { pageInfo { hasNextPage endCursor } nodes { nameWithOwner
  object(expression: "HEAD:.github/workflows") { ... on Tree { entries { name object { ... on Blob { text } } } } } } } } }"""


# A fix for a failed scheduled run is proved by a run started by hand (`workflow_dispatch`), and `github`
# reads scheduled runs alone: on a daily cron the failed one stays newest most of a day after the repair.
PROOF_EVENTS = ("workflow_dispatch", "schedule")


def clean_since(repo, file, failed, name, notes):
    """Whether this workflow has run clean since `failed`, and the run that says so: a later clean run is
    the job running clean, which is the whole of what the ticket asks for."""
    runs = gh("api", "repos/%s/actions/workflows/%s/runs?per_page=50" % (repo, file))["workflow_runs"]
    # Judging the job by the failed run again asks for work already done that cannot be redone until the
    # schedule next comes round.
    since = when(failed["created_at"])
    # Only a deliberate run counts: a `push` run is incidental, and one in a repository pushed to daily
    # would cover up for good a failure the schedule alone meets.
    clean = next((r for r in runs if r["conclusion"] == "success" and r["event"] in PROOF_EVENTS
                  and when(r["created_at"]) > since), None)
    if clean:
        notes.append("github: %s failed its latest scheduled run but has run clean since (%s), not judged"
                     % (name, clean["html_url"]))
    return clean


def red_on_main(repo, file, text, key, name, notes):
    """A scheduled workflow that also runs on each push: what its newest finished run on main says, when
    that run failed. A red scan on a pull request that merges anyway turns red again on main, so this is
    where a red run is told days before the schedule comes round. None when main is clean."""
    if not re.search(r"^\s*push:", text, re.M):
        return None
    runs = gh("api", "repos/%s/actions/workflows/%s/runs?branch=main&per_page=20" % (repo, file))["workflow_runs"]
    done = [r for r in runs if r["status"] == "completed" and r["conclusion"] not in ("cancelled", "skipped")]
    if not done or done[0]["conclusion"] != "failure" or done[0]["event"] == "schedule":
        # A failed scheduled run is judged above, with its own proof rule.
        return None
    fixed, ticket = judged_from(key + "-main")
    if fixed and when(done[0]["created_at"]) <= fixed:
        notes.append("github: %s failed on main before ticket #%d closed, not judged again" % (name, ticket))
        return None
    jobs = gh("api", "repos/%s/actions/runs/%s/jobs" % (repo, done[0]["id"])).get("jobs") or []
    red = [j["name"] for j in jobs if j.get("conclusion") == "failure"]
    return ["The newest finished run on main, started %s by a %s, failed: %s"
            % (local(when(done[0]["created_at"])), done[0]["event"], done[0]["html_url"]),
            "Failed job%s: %s." % ("" if len(red) == 1 else "s", ", ".join("`%s`" % j for j in red) or "none named"),
            "A merge waits only on the shared `check`, so this run did not hold anything back; until main runs "
            "clean, what it found is live."]


def github(conf, notes):
    """A scheduled workflow whose latest scheduled run failed and that has not run clean since, whose newest
    run on main failed, that GitHub switched off, or whose schedule keeps not starting."""
    scheduled = []
    for owner in owner_config.get("github.owners") or []:
        after = None
        while True:
            args = ["api", "graphql", "-f", "query=" + WORKFLOWS, "-f", "o=" + owner]
            if after:
                args += ["-f", "after=" + after]
            page = gh(*args)["data"]["repositoryOwner"]["repositories"]
            for repo in page["nodes"]:
                for entry in ((repo.get("object") or {}).get("entries") or []):
                    text = (entry.get("object") or {}).get("text") or ""
                    if entry["name"].endswith((".yml", ".yaml")) and re.search(r"^\s*schedule:", text, re.M):
                        lines = re.findall(r"""^\s*-?\s*cron:\s*["']?([^"'#\n]+?)["']?\s*(?:#.*)?$""", text, re.M)
                        if lines:
                            scheduled.append((repo["nameWithOwner"], entry["name"], lines, text))
            if not page["pageInfo"]["hasNextPage"]:
                break
            after = page["pageInfo"]["endCursor"]
    results = []
    slack = datetime.timedelta(minutes=conf["slack_minutes"])
    for repo, file, lines, text in scheduled:
        workflow = gh("api", "repos/%s/actions/workflows/%s" % (repo, file))
        runs = gh("api", "repos/%s/actions/workflows/%s/runs?event=schedule&per_page=50" % (repo, file))["workflow_runs"]
        crons = [Cron(line) for line in lines]
        top = re.findall(r"^#\s?(.*)$", text.split("\non:", 1)[0], re.M)
        purpose = " ".join(t.strip() for t in top if t.strip()) or "the scheduled workflow `%s`" % workflow["name"]
        key = "gha-%s-%s" % (repo.split("/")[1].lower(), file.rsplit(".", 1)[0].lower())
        name = "`%s` in %s" % (file, repo)
        links = ["Workflow: %s" % workflow["html_url"],
                 "Scheduled runs: https://github.com/%s/actions/workflows/%s?query=event%%3Aschedule" % (repo, file)]
        schedule = "Schedule (UTC): %s." % ", ".join("`%s`" % c.text for c in crons)
        if workflow["state"] == "disabled_manually":
            notes.append("github: %s is switched off by hand, not judged" % name)
            continue
        if workflow["state"] == "disabled_inactivity":
            results.append(finding(key, "GitHub switched off the schedule of %s for inactivity" % name, purpose,
                                   [schedule, "GitHub disables a schedule after 60 days with no repository activity; "
                                    "nothing runs until it is enabled again."], links))
            continue
        done = [r for r in runs if r["status"] == "completed" and r["conclusion"] not in ("cancelled", "skipped")]
        if done and done[0]["conclusion"] == "failure" and not clean_since(repo, file, done[0], name, notes):
            results.append(finding(key, "Scheduled workflow %s failed its latest scheduled run" % name, purpose,
                                   [schedule, "The latest scheduled run, started %s, failed: %s"
                                    % (local(when(done[0]["created_at"])), done[0]["html_url"])], links))
            continue
        main_red = red_on_main(repo, file, text, key, name, notes)
        if main_red:
            results.append(finding(key + "-main", "Workflow %s failed its latest run on main" % name, purpose,
                                   main_red, links + ["Runs on main: https://github.com/%s/actions/workflows/%s"
                                                      "?query=branch%%3Amain" % (repo, file)]))
        created = when(workflow["created_at"])
        start = max(created, NOW - datetime.timedelta(hours=conf["window_hours"]))
        expected = sorted({t for c in crons for t in c.fires(start, NOW - slack)})
        started = [r for r in runs if when(r["created_at"]) > start]
        last = when(runs[0]["created_at"]) if runs else None
        missed = sorted({t for c in crons for t in c.fires(last or max(created, NOW - datetime.timedelta(days=30)),
                                                           NOW - slack)})
        if len(expected) >= conf["min_expected"] and len(started) * 2 < len(expected):
            facts = [schedule, "Since %s it should have started %d times and started %d."
                     % (local(start), len(expected), len(started))]
        elif len(missed) >= conf["missed_starts"]:
            facts = [schedule, "It last started on its schedule %s; %d scheduled starts have been missed since."
                     % (local(last), len(missed)) if last else
                     "It has never started on its schedule; %d scheduled starts have passed." % len(missed)]
        else:
            continue
        facts.append("GitHub can start a scheduled run up to about an hour late; starts in the last %d minutes "
                     "are not counted." % conf["slack_minutes"])
        results.append(finding(key, "Scheduled workflow %s is not starting on its schedule" % name, purpose,
                               facts, links))
    notes.append("github: %d scheduled workflows read" % len(scheduled))
    return results


def outages(conf, notes):
    """A site or server the uptime monitor has had down for longer than `down_minutes`."""
    folder = os.path.expanduser(conf["dir"])
    try:
        with open(os.path.join(folder, "state.json")) as handle:
            state = json.load(handle)
        with open(os.path.join(folder, "config.json")) as handle:
            sites = {s["url"]: s for s in json.load(handle)["sites"]}
        age = time.time() - os.path.getmtime(os.path.join(folder, "state.json"))
    except (OSError, ValueError, KeyError) as error:
        raise Unreadable("the uptime monitor's records: %s" % error)
    details = {}
    try:
        with open(os.path.join(folder, "failures.jsonl"), "rb") as handle:
            handle.seek(max(0, os.path.getsize(handle.name) - 262144))
            for line in handle.read().decode("utf-8", "replace").splitlines()[1:]:
                try:
                    row = json.loads(line)
                    details[row["url"]] = row.get("detail", "")
                except (ValueError, KeyError):
                    continue
    except OSError:
        pass
    results = []
    if age > conf["stale_minutes"] * 60:
        results.append(finding("uptime-monitor-stopped", "The uptime monitor has stopped recording",
                               "checks every site and server from outside once a minute; the status page reads it",
                               ["Its state file was last written %s ago." % span(age)],
                               ["`systemctl status uptime-monitor.timer` on the Pi", "`%s/state.json`" % conf["dir"]]))
    by_host = {}
    for url, entry in state.items():
        if not entry.get("down") or entry.get("paused") or url not in sites:
            continue
        since = entry.get("down_since") or time.time()
        if time.time() - since < conf["down_minutes"] * 60:
            continue
        by_host.setdefault(urllib.parse.urlsplit(url).hostname, []).append((url, entry, since))
    for host, down in by_host.items():
        try:
            addresses = socket.gethostbyname_ex(host)[2]
        except OSError:
            addresses = []
        since = min(s for _, _, s in down)
        facts = ["%s (%s) has failed every check since %s, %s ago; last answer: `%s`."
                 % (sites[url]["name"], url, local(datetime.datetime.fromtimestamp(s, UTC)), span(time.time() - s),
                    clean_error(details.get(url, "unknown"))) for url, _, s in down]
        if addresses:
            facts.append("%s resolves to %s." % (host, ", ".join(addresses)))
        names = " and ".join(sites[url]["name"] for url, _, _ in down)
        results.append(finding("outage-%s" % host.replace(".", "-"), "%s down for %s" % (names, span(time.time() - since)),
                               "a site or server the uptime monitor checks every minute",
                               facts, ["`%s/failures.jsonl` and `history.jsonl` on the Pi" % conf["dir"]],
                               [host] + addresses))
    notes.append("outages: %d sites, %d hosts down over %d min" % (len(sites), len(by_host), conf["down_minutes"]))
    return results


# One line per spoken turn, from its stopwatch. A turn's first sound can be a waiting line ("Looking that up."),
# so a slow answer would pass as fast; the answer field is when the answer itself was ready to be said.
TIMED = re.compile(rb"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+ INFO stopwatch \S+: text \S+ ms, first sound (\d+) ms"
                   rb"(?:, answer (\d+) ms \((\w+)\)(, said first: )?)?", re.M)


def answer_seconds(first, answer, by, waited):
    """When the answer itself began: its first sound, or, when a waiting line may have been that sound, no
    sooner than the answer was ready."""
    first = int(first)
    # A split or quick answer is said in parts as they come, so its first sound is already the answer
    # unless a waiting line went first.
    if answer and (waited or by not in (b"split", b"quick")):
        return max(first, int(answer)) / 1000
    return first / 1000


# The car gateway's seconds from the end of an iPhone question to the first sound back (the first streamed
# piece, or the whole WAV of a plain /phone call).
PHONE_TIMED = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)\S*  (?:stream first piece|phone .* -> \S+) in ([\d.]+)s$",
                         re.M)
PHONE_HOW = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)\S*  (?:stream|phone) .* -> ([^\s:]+)\S* in [\d.]+s", re.M)


def phone_speed(conf, notes):
    """The median time from an iPhone question reaching the car gateway to the first sound the phone gets back,
    over `phone_window_hours`."""
    # The voice server's stopwatch times only the house speakers and the Mac, so without this a phone or
    # truck answer can take many times the goal with no ticket.
    path = os.path.expanduser(conf["phone_log"])
    cutoff = datetime.datetime.now() - datetime.timedelta(hours=conf["phone_window_hours"])
    try:
        with open(path, "rb") as handle:
            handle.seek(max(0, os.path.getsize(path) - (8 << 20)))
            text = handle.read().decode("utf-8", "replace")
    except OSError as error:
        raise Unreadable("the car gateway's log: %s" % error)
    recent = lambda at: datetime.datetime.strptime(at, "%Y-%m-%dT%H:%M:%S") >= cutoff   # noqa: E731
    times = [float(sec) for at, sec in PHONE_TIMED.findall(text) if recent(at)]
    hows = [how for at, how in PHONE_HOW.findall(text) if recent(at)]
    window, goal = conf["phone_window_hours"], conf["goal_seconds"]
    if len(times) < conf["phone_min_answers"]:
        notes.append("phone speed: %d timed answers in %d h, too few to judge" % (len(times), window))
        return []
    median = statistics.median(times)
    notes.append("phone speed: %d timed answers in %d h, median %.1f s" % (len(times), window, median))
    if median <= goal:
        return []
    over = sum(t > goal for t in times)
    truck = sum(h == "truck" for h in hows)
    facts = ["%d iPhone answers were timed in the last %d hours; the median took %.1f seconds to its first sound "
             "against a goal of %d." % (len(times), window, median, goal),
             "%d of %d took longer than %d seconds; the fastest took %.1f s and the slowest %.1f s."
             % (over, len(times), goal, min(times), max(times))]
    if truck:
        facts.append("%d of the %d were truck commands, which wait on the truck's own service before they answer."
                     % (truck, len(hows)))
    return [finding("sunday-phone-answer-speed",
                    "Sunday takes %.0f seconds to start answering on the iPhone, over the %d-second goal"
                    % (median, goal), "Sunday should start a spoken answer on the iPhone or in the truck within %d "
                    "seconds of the question reaching it" % goal, facts,
                    ["The timings: `log(\"stream first piece in ...\")` and `log(\"phone ... -> ... in ...\")` in "
                     "`car/CarGateway.py` of bradley-t-t/sunday, which answers through `phone_answer` in "
                     "`server/VoiceServer.py`",
                     "The log: `%s` on the Pi" % conf["phone_log"]])]


def speed(conf, notes):
    """The median time from the end of a question to the start of Sunday's answer, over the last day, on the
    house speakers and the Mac (the voice server's log) and then on the iPhone (phone_speed)."""
    # A waiting line said first is not the answer, so it does not stop the clock.
    house = house_speed(conf, notes)
    try:
        return house + phone_speed(conf, notes)
    except Unreadable as error:
        raise Unreadable(error.args[0], house)


def house_speed(conf, notes):
    path = os.path.expanduser(conf["log"])
    now = datetime.datetime.now()
    cutoff = now - datetime.timedelta(hours=conf["window_hours"])
    # A quiet day has too few answers for a median, so it is judged on the newest `min_answers` answers back to
    # `lookback_hours` instead; otherwise a slow answer on a quiet day is never judged at all.
    reach = now - datetime.timedelta(hours=max(conf["window_hours"], conf.get("lookback_hours", 0)))
    try:
        size = os.path.getsize(path)
        chunk = 4 << 20
        while True:
            with open(path, "rb") as handle:
                handle.seek(max(0, size - chunk))
                text = handle.read()
            first = re.search(rb"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)", text, re.M)
            if chunk >= size or (first and datetime.datetime.strptime(first.group(1).decode(), "%Y-%m-%d %H:%M:%S") < reach):
                break
            chunk *= 4
    except OSError as error:
        raise Unreadable("the voice server's log: %s" % error)
    timed = [(datetime.datetime.strptime(at.decode(), "%Y-%m-%d %H:%M:%S"), answer_seconds(first, answer, by, waited))
             for at, first, answer, by, waited in TIMED.findall(text)]
    timed = [(at, sec) for at, sec in timed if at >= reach]
    times = [sec for at, sec in timed if at >= cutoff]
    span = "the last %d hours" % conf["window_hours"]
    if len(times) < conf["min_answers"]:
        if len(timed) < conf["min_answers"]:
            notes.append("speed: %d timed answers in %d h and %d in %d h, too few to judge"
                         % (len(times), conf["window_hours"], len(timed), conf.get("lookback_hours", 0)))
            return []
        newest = timed[-conf["min_answers"]:]
        span = "the time back to %s, as the last %d hours held only %d" % (
            newest[0][0].strftime("%Y-%m-%d %H:%M"), conf["window_hours"], len(times))
        times = [sec for at, sec in newest]
    median, goal = statistics.median(times), conf["goal_seconds"]
    notes.append("speed: %d timed answers in %s, median %.1f s" % (len(times), span, median))
    if median <= goal:
        return []
    over = sum(t > goal for t in times)
    facts = ["%d answers were timed in %s; the median took %.1f seconds against a goal of %d."
             % (len(times), span, median, goal),
             "%d of %d took longer than %d seconds; the fastest took %.1f s and the slowest %.1f s."
             % (over, len(times), goal, min(times), max(times))]
    if len(times) >= 10:
        facts.append("Nine in ten took %.1f s or less." % statistics.quantiles(times, n=10)[-1])
    return [finding("sunday-answer-speed", "Sunday takes %.0f seconds to start answering, over the %d-second goal"
                    % (median, goal), "Sunday should start a spoken answer within %d seconds of the question ending"
                    % goal, facts,
                    ["The stopwatch: `stopwatch` in `server/VoiceServer.py` of bradley-t-t/sunday, logged as "
                     "`stopwatch <id>: ... first sound <n> ms, answer <n> ms`; a turn is timed to its answer, "
                     "not to a waiting line said before it",
                     "The log: `%s` on the Pi" % conf["log"]])]


def live_chat(conf, notes):
    """A taylorurl.com chat turn whose messages were never stored. The site's caps per caller and per day count
    the visitor rows in `live_chat_messages`, so a turn that is not stored is a turn the caps never count."""
    # The site raises a chat's `last_at` just before it inserts that turn's two messages, so each chat touched
    # since the floor should hold a visitor row from that moment on.
    key = "live-chat-unrecorded"
    floor, _, _ = judged_since(key, conf["window_hours"])
    slack = datetime.timedelta(seconds=conf["slack_seconds"])
    stamp = lambda moment: moment.strftime("%Y-%m-%dT%H:%M:%SZ")   # noqa: E731
    chats = rest(conf["project"], "live_chat_sessions", "select=id,last_at&last_at=gte.%s&limit=1000" % stamp(floor))
    rows = rest(conf["project"], "live_chat_messages", "select=session_id,created_at&role=eq.visitor"
                "&created_at=gte.%s&limit=5000" % stamp(floor - slack))
    newest = {}
    for row in rows or []:
        moment = when(row["created_at"])
        newest[row["session_id"]] = max(moment, newest.get(row["session_id"], moment))
    settled = [c for c in chats or [] if when(c["last_at"]) < NOW - slack]
    lost = [c for c in settled if c["id"] not in newest or newest[c["id"]] < when(c["last_at"]) - slack]
    notes.append("live chat: %d chats since %s, %d with their last turn unstored"
                 % (len(settled), local(floor), len(lost)))
    if not lost:
        return []
    last = max(when(c["last_at"]) for c in lost)
    return [finding(key, "%s on taylorurl.com %s no stored messages, so the chat caps never counted %s"
                    % (tally(len(lost), "chat turn", "chat turns"), "has" if len(lost) == 1 else "have",
                       "it" if len(lost) == 1 else "them"),
                    "the live chat stores every turn's visitor and assistant messages, and its caps of messages "
                    "per caller and per day count those rows", [
                        "%s touched since %s, whose `last_at` was raised for a turn, %s no visitor row in "
                        "`live_chat_messages` from that turn on." % (tally(len(lost), "chat", "chats"), local(floor),
                                                                    "holds" if len(lost) == 1 else "hold"),
                        "The newest was at %s; chats: %s." % (local(last), ", ".join("`%s`" % c["id"] for c in lost[:5])),
                        "The site logs the refused insert as `live-chat: recording: <error>` in its Vercel function "
                        "log."],
                    ["`record()` in `api/live-chat.js` of TaylorURL/taylorurl-com, which writes the session and "
                     "then the two message rows",
                     "`countSince()` in the same file and `LIMITS` in `lib/utils/live-chat/LiveChatLimitUtility.js`",
                     "Tables `live_chat_sessions` and `live_chat_messages` in Supabase project `%s`" % conf["project"]])]


def live_sites(conf, notes):
    """A tracked site whose minute count of live visitors stays at zero for days, so the console's Live view
    reads a broken tracker as no visitors: people's page views logged while the count stayed zero, or nothing
    at all. A bot never pings presence, so bots count only toward the tracker sending anything."""
    seen, quiet = int(conf["events_days"]), int(conf["silent_days"])
    rows = sql(management_token(), conf["project"],
               "select s.name, s.id, (select max(at) from public.analytics_live_samples x where x.site_id = s.id "
               "and x.live > 0) as last_live, (select max(created_at) from public.analytics_events e where "
               "e.site_id = s.id and e.device_type is distinct from 'bot') as last_event, (select count(*) from "
               "public.analytics_events e where e.site_id = s.id and e.device_type is distinct from 'bot' and "
               "e.created_at > now() - interval '%d days') as events, (select max(created_at) from public.analytics_events e "
               "where e.site_id = s.id) as last_any from public.analytics_sites s where "
               "s.tracker_since is not null and s.tracker_since < now() - interval '%d days'" % (seen, quiet))
    results = []
    for row in rows:
        live = when(row["last_live"]) if row["last_live"] else None
        event = when(row["last_event"]) if row["last_event"] else None
        stale = lambda moment, days: moment is None or moment < NOW - datetime.timedelta(days=days)  # noqa: E731
        if int(row["events"]) >= int(conf["min_events"]) and stale(live, seen):
            why = ("%s logged in the last %d days while the live count stayed at zero"
                   % (tally(int(row["events"]), "page view by a person was", "page views by people were"), seen))
        elif stale(live, quiet) and stale(when(row["last_any"]) if row["last_any"] else None, quiet):
            why = "no page view at all, not even a bot's, and no live visitor in the last %d days" % quiet
        else:
            continue
        name = row["name"]
        key = "live-silent-%s" % re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
        results.append(finding(key, "The console's live count for %s has stayed at zero: %s" % (name, why),
                               "a database job counts each tracked site's live visitors every minute for the "
                               "console's Live view", [
                                   "%s: %s." % (name, why[0].upper() + why[1:]),
                                   "Last minute with a live visitor: %s." % (local(live) if live else "never"),
                                   "Last page view by a person: %s." % (local(event) if event else "never"),
                                   "Either the site's tracker stopped sending, or its presence pings stopped while "
                                   "page views still arrive."],
                               ["Tables `analytics_events`, `analytics_presence` and `analytics_live_samples` "
                                "where `site_id = '%s'` in Supabase project `%s`" % (row["id"], conf["project"]),
                                "Function `analytics_live_people` and `api/analytics.js` of TaylorURL/taylorurl-com"]))
    notes.append("live sites: %d tracked, %d with the live count stuck at zero" % (len(rows), len(results)))
    return results


SITE_REPOS = """query($o: String!, $after: String) { repositoryOwner(login: $o) { repositories(first: 100,
  after: $after, isArchived: false, ownerAffiliations: OWNER) { pageInfo { hasNextPage endCursor }
  nodes { nameWithOwner homepageUrl deployments { totalCount } } } } }"""


def bare(url):
    host = urllib.parse.urlsplit(url if "//" in url else "https://" + url).hostname or ""
    return host.lower()[4:] if host.lower().startswith("www.") else host.lower()


def site_lists(conf):
    """Each check's own hand list of sites, as bare hosts."""
    lists = {}
    try:
        with open(os.path.expanduser(conf["uptime"])) as handle:
            lists["the uptime monitor (`%s`)" % conf["uptime"]] = {bare(s["url"]) for s in json.load(handle)["sites"]}
        with open(os.path.expanduser(conf["reporter"])) as handle:
            lists["the error reporter's allowed origins (`%s`)" % conf["reporter"]] = {
                bare(o) for o in json.load(handle)["allowed_origins"]}
        with open(os.path.expanduser(conf["roster"])) as handle:
            roster = {bare(v.get("origin") or k) for k, v in json.load(handle)["sites"].items()}
    except (OSError, ValueError, KeyError, AttributeError) as error:
        raise Unreadable("a site list: %s" % error)
    repo, path = conf["portfolio"]["repo"], conf["portfolio"]["path"]
    done = subprocess.run(["gh", "api", "-H", "Accept: application/vnd.github.raw",
                           "repos/%s/contents/%s" % (repo, path)], capture_output=True, text=True, timeout=90)
    if done.returncode:
        raise Unreadable("the portfolio rows in %s: %s" % (repo, (done.stderr or done.stdout).strip()[-200:]))
    portfolio = {bare(u) for u in re.findall(r"""url:\s*['"]([^'"]+)""", done.stdout)}
    lists["Daily Maintenance (the roster `%s` and the portfolio rows in %s)" % (conf["roster"], repo)] = roster | portfolio
    return lists


def sites(conf, notes):
    """A live site missing from a check's hand list or leaving GitHub no deployment record (so the live check
    passes it without loading it after a merge), and Supabase edge functions the uptime monitor never loads."""
    lists = site_lists(conf)
    ignored = conf.get("ignore_hosts") or {}
    served = {}
    for owner in owner_config.get("github.owners") or []:
        after = None
        while True:
            args = ["api", "graphql", "-f", "query=" + SITE_REPOS, "-f", "o=" + owner]
            if after:
                args += ["-f", "after=" + after]
            page = gh(*args)["data"]["repositoryOwner"]["repositories"]
            for repo in page["nodes"]:
                host = bare(repo.get("homepageUrl") or "")
                if host and not any(host == i or host.endswith("." + i) for i in ignored):
                    served.setdefault(host, []).append((repo["nameWithOwner"], repo["deployments"]["totalCount"]))
            if not page["pageInfo"]["hasNextPage"]:
                break
            after = page["pageInfo"]["endCursor"]
    results = []
    links = ["The lists: %s" % "; ".join(lists), "Live sites are read from each repository's website field on GitHub; "
             "a host that is not one of the owner's sites goes under `sites.ignore_hosts` in `jobs.json`, with why"]
    for host, repos in sorted(served.items()):
        names = ", ".join(r for r, _ in repos)
        missing = [name for name, hosts in lists.items() if host not in hosts]
        if missing:
            results.append(finding("site-unlisted-%s" % host.replace(".", "-"),
                                   "Live site %s is missing from %d of the site lists" % (host, len(missing)),
                                   "every live site is on each check's list, so its errors, outages and slow "
                                   "pages are seen", ["%s (the website of %s) is not on: %s." % (host, names, "; ".join(missing))],
                                   links))
        # A host with no deployment record is only counted: Ship Watch loads these after each
        # green push and files its own `ship:` ticket (SHIP.md step 7).
    uptime = next(hosts for name, hosts in lists.items() if name.startswith("the uptime monitor"))
    notes.append("sites: %d live, %d lists, %d hosts with no deployment record" % (
        len(served), len(lists), sum(1 for r in served.values() if not any(c for _, c in r))))
    try:
        token = management_token()
        projects, _ = http_json("https://api.supabase.com/v1/projects", {"Authorization": "Bearer " + token})
        served_functions = 0
        for project in projects or []:
            functions, _ = http_json("https://api.supabase.com/v1/projects/%s/functions" % project["id"],
                                     {"Authorization": "Bearer " + token})
            active = [f["slug"] for f in functions or [] if f.get("status") == "ACTIVE"]
            if not active:
                continue
            served_functions += 1
            host = "%s.supabase.co" % project["id"]
            if host not in uptime:
                results.append(finding("functions-unwatched-%s" % project["id"],
                                       "Edge functions of %s are loaded by no check" % project["name"],
                                       "an edge function deploys with no deployment record, so only the uptime "
                                       "monitor loading its project shows it is answering",
                                       ["Supabase project %s (%s) serves %d active edge functions, and the uptime "
                                        "monitor has no row on %s." % (project["name"], project["id"], len(active), host)],
                                       ["`%s` on the Pi" % conf["uptime"]]))
        notes.append("sites: %d Supabase projects serve edge functions" % served_functions)
    except Unreadable as error:
        raise Unreadable("edge functions: %s" % error.args[0], results)
    return results


# A line routine-install.sh's log writes when a file did not reach the Pi: a copy or a mode change that
# failed, or a listed source main no longer has.
INSTALL_FAILED = re.compile(r"could not install|could not set|is in the list but not in the repository|"
                            r"could not reach the repository|could not clone")


def installs(conf, notes):
    """A file installed.tsv puts on Sunday that is still not what main holds after the installer ran: by now
    every file should match the checkout the installer copies from, so one that does not is a failed install."""
    script = os.path.expanduser(conf["script"])
    try:
        # routine-run.py runs the installer at the start of every routine, this one included; an install that
        # fails only writes a line to its log and lets the routine go on with its old copy.
        done = subprocess.run([script, "check", "--no-fetch"], capture_output=True, text=True, timeout=180)
    except OSError as error:
        raise Unreadable("routine-install.sh: %s" % error)
    summary = re.search(r"^(\d+) file\(s\) differ from the repository$", done.stdout, re.M)
    if not summary or done.returncode not in (0, 1):
        raise Unreadable("routine-install.sh check gave no count (exit %d): %s"
                         % (done.returncode, clean_error(done.stderr or done.stdout or "no output")))
    # Covers every line of installed.tsv, the whole list routine-install.sh copies from, so nothing installed goes unchecked.
    differ = int(summary.group(1))
    out = [line.split(None, 1)[1] for line in done.stdout.splitlines() if line.startswith(("differs ", "mode "))]
    base = os.path.expanduser(conf["base"])
    try:
        fetched = float(open(os.path.join(base, "last-fetch")).read().strip())
    except (OSError, ValueError):
        fetched = None
    log = os.path.expanduser(conf["log"])
    failed = []
    since = (NOW - datetime.timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        with open(log, "rb") as handle:
            handle.seek(max(0, os.path.getsize(log) - 131072))
            failed = [line for line in handle.read().decode("utf-8", "replace").splitlines()[1:]
                      if INSTALL_FAILED.search(line) and line[:20] >= since][-8:]
    except OSError:
        pass
    links = ["`%s show` on the Pi lists every pair and whether it is in step" % conf["script"],
             "`%s` on the Pi, the installer's log" % conf["log"],
             "error-reporting/constants/routines/installed.tsv and error-reporting/services/routines/routine-install.sh"]
    results = []
    if differ:
        facts = ["%s still %s from main after the installer ran at the start of this run, so the routine "
                 "reading %s runs its old copy." % (tally(differ, "file", "files"), "differs" if differ == 1
                                                    else "differ", "it" if differ == 1 else "them")]
        facts += ["`%s`" % one for one in out[:20]]
        if differ > len(out):
            facts.append("%d listed in installed.tsv but missing from main." % (differ - len(out)))
        facts += ["Installer log: `%s`" % clean_error(line, 300) for line in failed]
        results.append(finding("pi-install", "%s on the Pi did not install from main" % tally(differ, "file", "files"),
                               "puts every file installed.tsv lists on the Pi as main holds it, before each "
                               "routine starts", facts, links))
    # A checkout not refreshed for `stale_hours` is found too, since then every file can match a main that
    # has moved on.
    if fetched is not None and time.time() - fetched > conf["stale_hours"] * 3600:
        results.append(finding("pi-install-fetch", "The Pi's installer has not fetched main for %s"
                               % span(time.time() - fetched),
                               "fetches main at most every few minutes so each routine runs what main holds",
                               ["`%s/last-fetch` was written %s ago, so every installed file is compared with a "
                                "main that old." % (conf["base"], span(time.time() - fetched))]
                               + ["Installer log: `%s`" % clean_error(line, 300) for line in failed], links))
    notes.append("installs: %d files out of step with main, last fetch %s ago"
                 % (differ, span(time.time() - fetched) if fetched else "never"))
    return results


# Only a ticket in these lanes that mentions a host holds its finding back; others (a repair log quoting
# the address, a ship ticket) close on their own complaint, not when the host answers.
QUEUE_LABELS = ("auto-report", "maintenance", "tooling")


def in_queue(issue):
    """Whether an open issue is one of the queue's own, by its labels."""
    return any((label.get("name") or "") in QUEUE_LABELS for label in issue.get("labels") or [])


FOUND_HEAD, WHERE_HEAD = "**What it found**", "**Where to look**"


def refresh(tickets, issue, item):
    """Rewrite an open ticket of this job's own key to this read's title and facts, so the queue and its
    re-check never work from the measurement it was filed with. Everything outside the facts is kept."""
    body = issue.get("body") or ""
    start, end = body.find(FOUND_HEAD), body.find(WHERE_HEAD)
    fresh = item["body"]
    facts = fresh[fresh.find(FOUND_HEAD):fresh.find(WHERE_HEAD)].rstrip()
    if start < 0 or end < start:
        return False
    old = re.sub(r"\n_Facts as of [^\n]*_$", "", body[start:end].rstrip())
    if old == facts and issue["title"] == item["title"]:
        return False
    stamp = "_Facts as of %s UTC, Job Watch's latest hourly read._" % NOW.strftime("%Y-%m-%d %H:%M")
    body = body[:start] + facts + "\n" + stamp + "\n\n" + body[end:]
    if DRY:
        print("would refresh #%d: %s" % (issue["number"], item["title"]))
        return True
    done = subprocess.run(["tickets", "issue", "edit", str(issue["number"]), "-R", tickets, "--title", item["title"],
                           "--body", body], capture_output=True, text=True, timeout=90)
    if done.returncode:
        raise Unreadable("tickets issue edit: %s" % (done.stderr or done.stdout).strip()[-300:])
    print("refreshed #%d: %s" % (issue["number"], item["title"]))
    return True


def file_tickets(found, conf, notes):
    tickets = owner_config.get("github.tickets")
    if not tickets:
        raise Unreadable("github.tickets is not set in the profile")
    open_issues = gh("issue", "list", "-R", tickets, "--state", "open", "-L", "1000",
                     "--json", "number,title,body,labels")
    filed = held = refreshed = 0
    stuck = []
    for item in found:
        tag = "(job:%s)" % item["key"]
        # Only this job's own key covers it outright. A mention of the host covers it only from a
        # ticket in the queue's own lanes, so a finding is never held back by a ticket nobody works.
        cover = next((i for i in open_issues if tag in i["title"]), None) or next(
            (i for i in open_issues if in_queue(i) for m in item["match"]
             if re.search(r"(?<![\w.-])%s(?![\w-])" % re.escape(m), (i["title"] or "") + "\n" + (i["body"] or ""))),
            None)
        if cover:
            print("already open: %s as #%d" % (tag, cover["number"]))
            try:
                if tag in (cover["title"] or "") and refresh(tickets, cover, item):
                    refreshed += 1
            except (Unreadable, subprocess.TimeoutExpired) as error:
                stuck.append("#%d %s" % (cover["number"], error))
            continue
        if filed >= conf["ticket_cap"]:
            held += 1
            print("held back by the cap of %d: %s" % (conf["ticket_cap"], item["title"]))
            continue
        closed = [i for i in gh("issue", "list", "-R", tickets, "--state", "closed", "-L", "20", "--search",
                                '"job:%s" in:title' % item["key"], "--json", "number,title")
                  if tag in i["title"]]
        body = item["body"]
        if closed:
            body += "\n\nThis came back: #%d about the same job was closed earlier." % max(i["number"] for i in closed)
        body += ("\n\nJob Watch files one ticket per job and holds a new one back while this one is open. "
                 "Close it once the job runs clean.")
        filed += 1
        if DRY:
            print("would file in %s [%s]: %s" % (tickets, conf["label"], item["title"]))
            print("    " + body.replace("\n", "\n    "))
            continue
        done = subprocess.run(["tickets", "issue", "create", "-R", tickets, "--label", conf["label"], "--title",
                               item["title"], "--body", body], capture_output=True, text=True, timeout=90)
        if done.returncode:
            raise Unreadable("tickets issue create: %s" % (done.stderr or done.stdout).strip()[-300:])
        print("filed %s" % done.stdout.strip())
    notes.append("tickets: %d %s, %d held back by the cap, %d open %s with this read's facts"
                 % (filed, "would be filed" if DRY else "filed", held, refreshed,
                    "would be refreshed" if DRY else "refreshed"))
    if stuck:
        raise Unreadable("could not refresh " + "; ".join(stuck))


def main():
    try:
        with open(CONFIG) as handle:
            conf = json.load(handle)
    except (OSError, TypeError, ValueError) as error:
        print("job watch: no readable jobs.json beside the script (%s)" % error)
        print("ROUTINE-STATUS: attention Job Watch has no readable jobs.json")
        return 0
    found, notes, unread = [], [], []
    # Each source is read on its own, so one that cannot be read does not stop the rest.
    for name, source in (("jobs", jobs), ("site_runs", site_runs), ("vercel", vercel),
                         ("pg_cron", pg_cron), ("github", github), ("outages", outages), ("speed", speed),
                         ("live_chat", live_chat), ("live_sites", live_sites), ("feeds", feeds),
                         ("sites", sites), ("installs", installs)):
        try:
            got = source(conf[name], notes)
            found += got
        except Unreadable as error:
            if len(error.args) > 1:
                found += error.args[1]
            unread.append("%s: %s" % (name, error.args[0]))
        except (subprocess.TimeoutExpired, KeyError, ValueError, TypeError, OSError) as error:
            unread.append("%s: %s" % (name, error or type(error).__name__))
    try:
        file_tickets(found, conf, notes)
    except (Unreadable, subprocess.TimeoutExpired) as error:
        unread.append("tickets: %s" % error)
    print("job watch%s: %d findings" % (" (dry run)" if DRY else "", len(found)))
    for line in notes:
        print("  " + line)
    for item in found:
        print("  found: " + item["title"])
    for line in unread:
        print("  could not read " + line)
    # Attention when a source could not be read; a finding is not attention.
    if unread:
        print("ROUTINE-STATUS: attention Job Watch could not read %s" % ", ".join(u.split(":", 1)[0] for u in unread))
    else:
        print("ROUTINE-STATUS: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
