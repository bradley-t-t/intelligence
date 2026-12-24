"""Job Watch's source for pg_cron jobs in every Supabase project, and the pg_net calls they make."""
import datetime
import json
import re
import urllib.parse

from JobWatchConfig import NOW
from JobWatchReadService import Unreadable, http_json, management_token, sql
from JobWatchTextUtility import clean_error, local, tally, when
from JobWatchTicketService import finding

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
