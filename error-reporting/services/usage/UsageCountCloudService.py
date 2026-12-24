"""The claude.ai task runs Routine Watch files: stored, checked for passes that filed none, and priced."""
import datetime
import json
import os
import sys

from UsageCountLedgerService import CLOUD, KEEP, LEDGER, STATE, ZONE, local_day

# The run ledger's id for Routine Watch, the daily Mac pass that files the cloud runs.
WATCH = "mac-routine-watch"
# Only Routine Watch passes this recent are read when judging whether its filing step still works.
CLOUD_STALE_HOURS = 48
# This many of its passes going by with no filing of their own is the filing step broken.
CLOUD_UNFILED_PASSES = 2
# When the filing step ran, one line a filing, so a pass that had nothing to file still shows that it ran.
CLOUD_FILED = STATE + "/cloud-filed.jsonl"
# A pass files its runs and writes its ledger line a little later, and either order is possible, so a filing
# this long before a pass's ledger line, or this long after it, is that pass's own filing. A pass is a day
# apart from the next, so neither reach can borrow a neighbour's filing.
CLOUD_PASS_HOURS = 6
CLOUD_FILE_GRACE_MINUTES = 30
# Two ledger lines this close together are one pass noted twice, not two passes.
CLOUD_PASS_GAP_MINUTES = 15
# A claude.ai task's ledger id to the system whose own task it is. Several entries name these tasks in words,
# so the words cannot pick the owner. An id not here falls back to owners() and is raised when nobody owns it.
CLOUD_SYSTEMS = {"morning-reports": "srm-reports", "nightly-routine-review": "nightly-review",
                 "srm-email-manager": "srm-email-manager"}


def cloud_runs():
    """Every claude.ai task run filed so far, by run id."""
    runs = {}
    try:
        for raw in open(CLOUD):
            row = json.loads(raw)
            runs[row["run"]] = row
    except (OSError, ValueError, KeyError):
        pass
    return runs


def filings():
    """When the filing step ran, from its own record, and from the stamps the runs themselves carry for the
    passes that filed before that record was kept."""
    at = set()
    for path, field in ((CLOUD_FILED, "at"), (CLOUD, "filed_at")):
        try:
            handle = open(path)
        except OSError:
            continue
        with handle:
            for raw in handle:
                try:
                    at.add(datetime.datetime.fromisoformat(
                        str((json.loads(raw) or {}).get(field)).replace("Z", "+00:00")))
                except (ValueError, TypeError, AttributeError):
                    continue
    return sorted(a for a in at if a.tzinfo)


def file_cloud():
    """Store the claude.ai task runs Routine Watch read, sent as {"runs": [{"task", "run", "start", "status",
    "turns"}]} on stdin. A run filed again replaces its earlier line, so turns read later fill it in."""
    sent = json.load(sys.stdin).get("runs") or []
    runs = cloud_runs()
    now = datetime.datetime.now(datetime.timezone.utc)
    stamp = now.isoformat(timespec="seconds")
    taken = 0
    for run in sent:
        if not isinstance(run, dict) or not run.get("run") or not run.get("task") or not run.get("start"):
            continue
        try:
            datetime.datetime.fromisoformat(str(run["start"]).replace("Z", "+00:00"))
        except ValueError:
            continue
        turns = run.get("turns")
        turns = int(turns) if isinstance(turns, (int, float)) or str(turns).isdigit() else None
        kept = runs.get(run["run"], {})
        runs[run["run"]] = {"task": str(run["task"]), "run": str(run["run"]), "start": str(run["start"]),
                            "status": str(run.get("status") or kept.get("status") or ""),
                            "turns": turns if turns is not None else kept.get("turns"), "filed_at": stamp}
        taken += 1
    cut = (now - datetime.timedelta(days=KEEP)).isoformat()
    rows = sorted((r for r in runs.values() if r["start"].replace("Z", "+00:00") >= cut), key=lambda r: r["start"])
    os.makedirs(STATE, exist_ok=True)
    with open(CLOUD + ".tmp", "w") as handle:
        handle.write("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows))
    os.replace(CLOUD + ".tmp", CLOUD)
    marks = []
    try:
        with open(CLOUD_FILED) as handle:
            for raw in handle:
                try:
                    mark = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(mark, dict) and str(mark.get("at") or "") >= cut:
                    marks.append(mark)
    except OSError:
        pass
    marks.append({"at": stamp, "runs": taken})
    with open(CLOUD_FILED + ".tmp", "w") as handle:
        handle.write("".join(json.dumps(m, sort_keys=True) + "\n" for m in marks))
    os.replace(CLOUD_FILED + ".tmp", CLOUD_FILED)
    print("filed %d cloud runs; %d kept" % (taken, len(rows)))


def watch_passes(since):
    """When Routine Watch, which files the claude.ai task runs, finished each pass since an epoch. A pass
    that wrote its ledger line twice counts once."""
    at = []
    try:
        for line in open(LEDGER, errors="replace"):
            fields = line.split("\t")
            if len(fields) < 3 or fields[1] != WATCH:
                continue
            try:
                stamp = datetime.datetime.fromisoformat(fields[0].replace("Z", "+00:00"))
            except ValueError:
                continue
            if stamp.timestamp() >= since:
                at.append(stamp)
    except OSError:
        pass
    gap = datetime.timedelta(minutes=CLOUD_PASS_GAP_MINUTES)
    passes = []
    for stamp in sorted(at):
        if not passes or stamp - passes[-1] >= gap:
            passes.append(stamp)
    return passes


def add_cloud(lines, sessions, owner):
    """Add each counted day's claude.ai task runs to its line, priced at a routine turn's cost on these
    machines, and return what keeps the cloud count from being whole."""
    from zoneinfo import ZoneInfo
    problems = []
    runs = cloud_runs()
    now = datetime.datetime.now(datetime.timezone.utc)
    # Routine Watch files these runs during its pass and writes its ledger line seconds later, so each pass
    # is judged on whether a filing of its own falls inside it, and never on whether the newest filing is
    # older than the newest ledger line, which is true of every healthy pass and of a broken step alike.
    # CLOUD_UNFILED_PASSES passes with no filing of their own is the filing step broken, because by then
    # it has had its chance. Routine Watch going silent altogether is the offbox watcher's to raise, so
    # that is not repeated here.
    when = filings()
    early = datetime.timedelta(hours=CLOUD_PASS_HOURS)
    late = datetime.timedelta(minutes=CLOUD_FILE_GRACE_MINUTES)
    unfiled = [at for at in watch_passes(now.timestamp() - CLOUD_STALE_HOURS * 3600)
               if not any(at - early <= f <= at + late for f in when)]
    if len(unfiled) >= CLOUD_UNFILED_PASSES:
        problems.append("%d Routine Watch passes since %s filed no claude.ai task runs, so what those tasks "
                        "spend is uncounted" % (len(unfiled), unfiled[0].astimezone(
                            ZoneInfo(ZONE)).strftime("%b %d %I:%M %p").replace(" 0", " ")))
    spent = sum(s["priced"] for s in sessions if s["who"] == "routine" and s.get("turns"))
    turns = sum(s["turns"] for s in sessions if s["who"] == "routine" and s.get("turns"))
    if not turns:
        return problems + ["no routine turns counted, so claude.ai task runs cannot be priced"]
    rate = spent / turns
    known = {}
    for run in runs.values():
        if run.get("turns"):
            known.setdefault(run["task"], []).append(run["turns"])
    unknown = set()
    for run in runs.values():
        line = lines.get(local_day(run["start"]))
        if not line:
            continue
        seen = sorted(known.get(run["task"], []))
        used = run.get("turns") or (seen[len(seen) // 2] if seen else None)
        if not used:
            unknown.add(run["task"])
            continue
        cost = used * rate
        line["total"] += cost
        line["routines_total"] += cost
        line["cloud_usd"] += cost
        line["cloud_runs"] += 1
        r = line["routines"].setdefault(run["task"], {
            "usd": 0.0, "sessions": 0, "repair_usd": 0.0, "failed_usd": 0.0, "cloud": True,
            "system": CLOUD_SYSTEMS.get(run["task"]) or owner.get(run["task"])})
        r["usd"] += cost
        r["sessions"] += 1
        if run.get("status") and run["status"] not in ("ok", "success", "succeeded", "completed"):
            r["failed_usd"] += cost
    if unknown:
        problems.append("claude.ai task runs with no turns read yet, left uncounted: " + ", ".join(sorted(unknown)))
    return problems
