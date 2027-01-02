#!/usr/bin/env python3
"""Counts each day's Claude usage on the Pi, both Macs and the PC, and how much of it routines spent.

    usage-count.py               count the last DAYS days and write usage-daily.jsonl and latest.json
    usage-count.py scan <since>  print this machine's sessions and app tasks since an epoch, as JSON
    usage-count.py cloud         file the claude.ai task runs Routine Watch read, as JSON on stdin

Usage is priced from each turn's tokens at the API prices in prices.json, a stand-in for the plan's limit.
A session is a routine's when its prompt names one (`[SCHEDULED TASK <id>]`, `[ROUTINE REPAIR <id>]` or
`<scheduled-task name="<id>"`), or, for an unmarked `claude -p` session on the Pi, when it started inside
a run in the run ledger. The marker is a claim: a system is asked to own that spending only for an id these
machines really schedule, since a turn testing the routine plumbing by hand carries a marker as well. A
session typed or spoken by the owner is manual. claude.ai cloud runs leave no
transcript on these machines, so Routine Watch files each run it reads (its start, status and, where it
read the run's log, its turns), and each is priced as its turns times what a routine turn cost on these
machines over the counted days: an estimate, kept apart as `cloud_usd`. A run whose log was not read takes
its task's median turns. Prints one ROUTINE-STATUS line; exits 0."""
import datetime
import json
import os
import sys

from UsageCountCloudService import add_cloud, file_cloud
from UsageCountLedgerService import DAILY, KEEP, LATEST, STATE, ZONE, ledger_runs, local_day, run_of
from UsageCountLimitService import limit_week, week_share
from UsageCountLocalModelService import add_local_first, add_local_share, local_model_down, share_falling
from UsageCountOwnerService import jobs_here, keep_register, owners, runs_here
from UsageCountScanService import PRICES, QUICK, gather, print_scan
from routine_ledger import RENAMED

# Each run recounts this many finished days, so a day a machine was asleep for is filled in later.
DAYS = 3
# Recorded cost against priced cost, across the sessions that have both, may differ by this much before
# prices.json is called out of date.
PRICE_SLACK = 0.25
# A folder whose newest session carries no marker is named once its unmarked usage over the counted days
# reaches this, so a scratch worktree one orchestration ran in is not called an unmarked routine.
UNMARKED_USD = 5.00
# A quick-voice prompt sent this many times in the counted days is a test or a loop, not the owner.
REPEATED = 12
# Usage under routine ids nothing schedules is named once a day's worth of it reaches this. A turn testing
# the routine plumbing by hand carries a routine's marker and costs cents; a routine that has really lost its
# schedule keeps spending. The money is counted and kept in the day's `stray` either way.
STRAY_USD = 5.00


def count():
    os.makedirs(STATE, exist_ok=True)
    from zoneinfo import ZoneInfo
    today = datetime.datetime.now(ZoneInfo(ZONE)).date()
    days = [(today - datetime.timedelta(days=n)).isoformat() for n in range(DAYS, 0, -1)]
    since = datetime.datetime.combine(datetime.date.fromisoformat(days[0]), datetime.time(),
                                      ZoneInfo(ZONE)).timestamp()
    sessions, app_tasks, missing = gather(since)
    # A renamed routine's older sessions and ledger rows still carry its old id; both count as the new id,
    # as routine_ledger reads them, so the old id is not called a routine no system names.
    for s in sessions:
        if s["routine"]:
            s["routine"] = RENAMED.get(s["routine"], s["routine"])
    runs = [(start, end, RENAMED.get(routine, routine), outcome)
            for start, end, routine, outcome in ledger_runs(since - 86400)]
    # The day the status line reports is the one a routine retired today or yesterday last spent on, so its
    # owner is read from the registers filed up to that day as well as from today's.
    owner = owners(days[-1])
    keep_register(today.isoformat(), DAYS + 1)
    jobs = jobs_here(since) | app_tasks
    lines = {}
    for day in days:
        lines[day] = {"day": day, "total": 0.0, "routines_total": 0.0, "manual": 0.0, "unmatched": 0.0,
                      "unmatched_by_folder": {}, "routines": {}, "machines_missing": [m.split(" ")[0] for m in missing],
                      "cloud_usd": 0.0, "cloud_runs": 0,
                      "local_first": {"local": 0, "handed_over": 0, "unavailable": 0, "in_use": 0, "why": {}}}
    repeats = {}
    for s in sessions:
        if s["folder"] in QUICK:
            repeats[s["first"][:300]] = repeats.get(s["first"][:300], 0) + 1
    priced_sum = recorded_sum = 0.0
    unpriced, folders = set(), {}
    for s in sessions:
        unpriced.update(s["unpriced"])
        if s["recorded"] and s["priced"] and not s["unpriced"]:
            priced_sum, recorded_sum = priced_sum + s["priced"], recorded_sum + s["recorded"]
        outcome = None
        # A quick-voice turn is the owner speaking, unless the same words came many times that day.
        if s["who"] == "unmarked" and s["machine"] == "pi" and s["folder"] in QUICK:
            s["who"] = "repeated" if repeats.get(s["first"][:300], 0) >= REPEATED else "manual"
        where = "%s %s" % (s["machine"], s["folder"])
        # An id nothing schedules is not a routine, whatever its prompt claims, so no system owns its
        # spending and the word matching in owners() must not hand it one: `trial` is not the tiretracker
        # trial warnings because a test turn called itself that.
        scheduled = runs_here(s["routine"], jobs)
        # Whether a folder's prompt still needs marking is read from its newest session alone. A finished
        # day's transcripts cannot be marked after the fact, so a run marked this morning clears the folder
        # at once instead of it being named again for every day still being recounted. `on` holds the days
        # its unmarked sessions started: a routine runs again and again, a worktree runs once. A quick-voice
        # folder is left out, since a spoken prompt sent many times has no prompt file to mark.
        if s["folder"] not in QUICK:
            folder = folders.setdefault(where, {"newest": "", "marked": True, "usd": 0.0, "on": set()})
            if s["who"] in ("unmarked", "repeated"):
                folder["usd"] += sum(s["days"].values())
                folder["on"].add((s["start"] or "")[:10])
            if s["start"] and s["start"] > folder["newest"]:
                folder["newest"], folder["marked"] = s["start"], s["who"] not in ("unmarked", "repeated")
        if s["machine"] == "pi" and s["who"] == "routine":
            matched = run_of(s, runs)
            if matched:
                outcome = matched[1]
        for hour, cost in s["days"].items():
            line = lines.get(local_day(hour + ":00:00Z"))
            if not line:
                continue
            line["total"] += cost
            if s["who"] == "manual":
                line["manual"] += cost
                continue
            if s["who"] in ("unmarked", "repeated"):
                line["unmatched"] += cost
                line["unmatched_by_folder"][where] = line["unmatched_by_folder"].get(where, 0.0) + cost
                line["routines_total"] += cost
                continue
            line["routines_total"] += cost
            r = line["routines"].setdefault(s["routine"], {
                "usd": 0.0, "sessions": 0, "repair_usd": 0.0, "failed_usd": 0.0, "scheduled": scheduled,
                "system": owner.get(s["routine"]) if scheduled else None})
            r["usd"] += cost
            r["sessions"] += 1
            if s["repair"]:
                r["repair_usd"] += cost
            if outcome and outcome not in ("ok", "skip"):
                r["failed_usd"] += cost
    cloud_problems = add_cloud(lines, sessions, owner)
    add_local_first(lines)
    swarm_missing = add_local_share(lines)
    old = {}
    try:
        for raw in open(DAILY):
            row = json.loads(raw)
            old[row["day"]] = row
    except (OSError, ValueError):
        pass
    for day, line in lines.items():
        line["cloud_usd"] = round(line["cloud_usd"], 2)
        line["share"] = round(line["routines_total"] / line["total"], 4) if line["total"] else None
        systems = {}
        counted = old.get(day, {}).get("routines", {})
        for routine, r in line["routines"].items():
            # A recount keeps the owner the day was first counted under, once no register names it.
            if r.get("scheduled", True) and not r["system"]:
                r["system"] = counted.get(routine, {}).get("system")
            for key in ("usd", "repair_usd", "failed_usd"):
                r[key] = round(r[key], 2)
            if r["system"]:
                systems[r["system"]] = systems.get(r["system"], 0.0) + r["usd"]
        line["systems"] = {slug: {"usd": round(usd, 2), "share": round(usd / line["total"], 4)}
                           for slug, usd in systems.items() if line["total"]}
        line["unmatched_by_folder"] = {k: round(v, 2) for k, v in sorted(
            line["unmatched_by_folder"].items(), key=lambda kv: -kv[1])[:10] if v >= 0.01}
        # A routine these machines run that no system entry names is a gap in the register at any price.
        # An id nothing schedules is a different thing, since there is no system to name it: it is kept
        # apart in `stray` and raised on its cost alone.
        line["unowned"] = sorted(r for r, v in line["routines"].items()
                                 if not v["system"] and v["usd"] >= 0.01 and v.get("scheduled", True))
        line["stray"] = {r: v["usd"] for r, v in sorted(line["routines"].items())
                         if not v.get("scheduled", True) and v["usd"] >= 0.01}
        for key in ("total", "routines_total", "manual", "unmatched"):
            line[key] = round(line[key], 2)
        kept = old.get(day)
        # The swarm count is kept apart: a recount that read more machines' ledgers than the kept line wins.
        if kept and kept.get("local_share") and len(line["local_share"]["missing"]) > len(
                kept["local_share"].get("missing", [])):
            line["local_share"] = kept["local_share"]
        # A recount that read fewer machines than the line already kept leaves that line alone.
        if not kept or len(line["machines_missing"]) <= len(kept.get("machines_missing", [])):
            old[day] = line
    rows = [old[d] for d in sorted(old)][-KEEP:]
    with open(DAILY + ".tmp", "w") as handle:
        handle.write("".join(json.dumps(row, sort_keys=True) + "\n" for row in rows))
    os.replace(DAILY + ".tmp", DAILY)
    latest = dict(old[days[-1]], counted_at=datetime.datetime.now(ZoneInfo(ZONE)).isoformat(timespec="minutes"),
                  week_share=week_share(rows), limit_week=limit_week(rows))
    with open(LATEST + ".tmp", "w") as handle:
        json.dump(latest, handle, sort_keys=True)
    os.replace(LATEST + ".tmp", LATEST)
    problems = []
    # A machine missed now is only a gap when no run has read it for the oldest counted day either:
    # a recount keeps the fuller line, so a Mac asleep at this run but read earlier lost nothing, and
    # a newer day is recounted on the next runs. The oldest day is this run's last chance, so a
    # machine none of these runs could read for it is usage lost for good.
    # A MacBook that stayed closed through every one of those runs had no sessions to count.
    gaps = set(old.get(days[0], {}).get("machines_missing", [])) - {"mac"}
    unread = [m for m in missing if m.split(" ")[0] in gaps]
    unread += sorted(m for m in gaps if m not in {u.split(" ")[0] for u in missing})
    if unread:
        problems.append("could not read " + ", ".join(unread))
    if recorded_sum and abs(priced_sum / recorded_sum - 1) > PRICE_SLACK:
        problems.append("prices.json is off: priced $%.2f against $%.2f recorded" % (priced_sum, recorded_sum))
    if unpriced:
        problems.append("no price for " + ", ".join(sorted(unpriced)))
    problems += cloud_problems
    falling = share_falling(rows)
    if falling:
        problems.append(falling)
    # A machine's swarm ledger unread is raised only when it was unread for the oldest counted day too.
    swarm_gaps = set(old.get(days[0], {}).get("local_share", {}).get("missing", [])) - {"mac"}
    unread_swarm = [m for m in swarm_missing if m.split(" ")[0] in swarm_gaps]
    if unread_swarm:
        problems.append("could not read the local model's ledger on " + ", ".join(unread_swarm))
    if not latest["limit_week"]:
        problems.append("could not read the plan's weekly limit from Claude Code")
    # Routine turns run on Claude whenever the PC's local model does not answer, which is usage it was there
    # to save. That is raised while it is still not answering, when switching the PC back on saves the turns
    # still to come, and the day's count of missed turns rides along with it. A spell that has already ended
    # is in the day's spending, where the share figures carry it, and no run can recover it.
    down = local_model_down()
    if down:
        since, running = down
        problems.append("the local model has not answered since %s, so %d routine turns have run on Claude; "
                        "%d did on the counted day" % (
                            since, running, latest.get("local_first", {}).get("unavailable", 0)))
    unmarked = sorted((where for where, f in folders.items()
                       if not f["marked"] and f["usd"] >= UNMARKED_USD and len(f["on"]) > 1),
                      key=lambda where: -folders[where]["usd"])
    if unmarked:
        problems.append("$%.2f of routine usage names no routine; mark its prompt with [SCHEDULED TASK <id>]: %s" % (
            sum(folders[where]["usd"] for where in unmarked), ", ".join(unmarked[:3])))
    if latest["unowned"]:
        problems.append("routines no system names: " + ", ".join(latest["unowned"]))
    stray = latest.get("stray") or {}
    if sum(stray.values()) >= STRAY_USD:
        problems.append("$%.2f under routine ids nothing schedules, so either a test turn borrowed a "
                        "routine's marker or a routine has lost its schedule: %s" % (
                            sum(stray.values()), ", ".join(sorted(stray))))
    # A routine still pinned to a model prices.json marks as replaced spends more for the same work.
    # Graded on each routine's newest session, and only one started after the move in superseded_at,
    # so a routine already moved, or one that has not run since the move, is not called behind.
    table = json.load(open(PRICES))
    newer, moved = table.get("superseded", {}), table.get("superseded_at", {})
    newest = {}
    for s in sessions:
        if s["who"] == "routine" and s["start"] and s["start"] > newest.get(s["routine"], {}).get("start", ""):
            newest[s["routine"]] = s
    behind = sorted("%s (%s)" % (r, m) for r, s in newest.items() if (s["start"] or "") >= days[-1]
                    for m in s.get("models", []) if m in newer and (s["start"] or "") >= moved.get(m, ""))
    if behind:
        problems.append("routines on a replaced model, move them to its successor in superseded: " + ", ".join(behind))
    share = "%.0f%%" % (100 * latest["share"]) if latest["share"] is not None else "unknown"
    said = "%s: routines spent $%.2f of $%.2f (%s)" % (days[-1], latest["routines_total"], latest["total"], share)
    ls = latest.get("local_share") or {}
    if ls.get("handed"):
        said += ", the local model finished %d of %d pieces handed to it" % (ls["local"], ls["handed"])
    if latest["limit_week"]:
        said += ", %.0f%% of the weekly limit" % latest["limit_week"]["routines"]
    print("ROUTINE-STATUS: %s" % ("attention %s; %s" % (said, "; ".join(problems)) if problems else "ok " + said))


if __name__ == "__main__":
    if sys.argv[1:2] == ["cloud"]:
        file_cloud()
    elif sys.argv[1:2] == ["scan"]:
        print_scan(sys.argv[2])
    else:
        count()
