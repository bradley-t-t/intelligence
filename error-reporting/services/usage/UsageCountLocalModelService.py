"""How much work the PC's local model did: local-first routine turns and Local Model Swarm hand-overs."""
import datetime
import json
import os
import re
import subprocess

from UsageCountLedgerService import HOME, STATE, ZONE, local_day

# One line per routine turn from the local-first `claude` (RoutineLocalFirstService.py): whether the PC's local
# model did it, handed it to Claude, did not answer, or was off because the owner was using the PC.
LOCAL_FIRST = STATE + "/local-first.jsonl"
# A local-first line older than this is no reading of the local model now: no routine turn has tried since.
LOCAL_STALE_HOURS = 6
# Each machine's Local Model Swarm ledgers (asks.jsonl for reads, history.jsonl for task runs), one JSON line per
# hand-over with how many pieces went to the local model (`tasks`) and how many it finished (`through`), stamped
# in the machine's own time, which is Chicago on all four.
SWARM = {"pi": None,
         "mac": ["ssh", "-o", "ConnectTimeout=20", "trenton-mac", "cat ~/Locust/asks.jsonl ~/Locust/history.jsonl 2>/dev/null; true"],
         "mini": ["ssh", "-o", "ConnectTimeout=20", "trenton-mini", "cat ~/Locust/asks.jsonl ~/Locust/history.jsonl 2>/dev/null; true"],
         "pc": ["ssh", "-o", "ConnectTimeout=20", "trentons-desktop",
                r"type %USERPROFILE%\Locust\asks.jsonl %USERPROFILE%\Locust\history.jsonl 2>nul & exit /b 0"]}
# The newest day's share of handed-over work the local model finished is called falling when it sits this far
# under the mean of the seven days before it, on at least SHARE_MIN_HANDED pieces handed over that day.
SHARE_DROP, SHARE_MIN_HANDED = 0.15, 5


def add_local_first(lines):
    """Each day's local-first turns: how many the local model did, handed to Claude, or missed, and why."""
    try:
        rows = [json.loads(raw) for raw in open(LOCAL_FIRST) if raw.strip()]
    except (OSError, ValueError):
        return
    for row in rows:
        line = lines.get(local_day(row.get("at") or "1970-01-01T00:00:00Z"))
        if not line or row.get("outcome") not in line["local_first"]:
            continue
        line["local_first"][row["outcome"]] += 1
        r = line["routines"].setdefault(row.get("routine") or "unknown", {
            "usd": 0.0, "sessions": 0, "repair_usd": 0.0, "failed_usd": 0.0, "system": None})
        r[row["outcome"]] = r.get(row["outcome"], 0) + 1
        if row["outcome"] == "handed_over":
            why = re.sub(r":.*", "", row.get("why") or "")
            line["local_first"]["why"][why] = line["local_first"]["why"].get(why, 0) + 1


def add_local_share(lines):
    """Each day's hand-overs to the Local Model Swarm on all four machines: pieces handed over, pieces the local
    model finished, its share, per machine, and the machines that could not be read."""
    seen, missing = {}, []
    for machine, command in SWARM.items():
        try:
            if command is None:
                text = "".join(open(os.path.join(HOME, "Locust", name)).read()
                               for name in ("asks.jsonl", "history.jsonl")
                               if os.path.exists(os.path.join(HOME, "Locust", name)))
            else:
                done = subprocess.run(command, capture_output=True, text=True, timeout=60)
                if done.returncode != 0:
                    raise RuntimeError((done.stderr.strip().splitlines() or ["exit %d" % done.returncode])[-1])
                text = done.stdout
        except Exception as error:  # noqa: BLE001  the other machines still count
            missing.append("%s (%s)" % (machine, str(error)[:120]))
            continue
        for raw in text.splitlines():
            try:
                row = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(row, dict) or not row.get("run") or not isinstance(row.get("tasks"), int):
                continue
            # What the model left because the owner was using the PC was never its to finish, so it is not counted.
            tasks = int(row.get("through") or 0) if row.get("in_use") else row["tasks"]
            # A run is written once on finishing, so the same run id read twice is one hand-over.
            seen[(machine, row["run"])] = (str(row.get("at") or "")[:10], tasks, int(row.get("through") or 0))
    for line in lines.values():
        line["local_share"] = {"handed": 0, "local": 0, "share": None, "machines": {},
                               "missing": [m.split(" ")[0] for m in missing]}
    for (machine, _), (day, tasks, through) in seen.items():
        line = lines.get(day)
        if not line:
            continue
        ls = line["local_share"]
        ls["handed"] += tasks
        ls["local"] += through
        m = ls["machines"].setdefault(machine, {"handed": 0, "local": 0})
        m["handed"] += tasks
        m["local"] += through
    for line in lines.values():
        ls = line["local_share"]
        ls["share"] = round(ls["local"] / ls["handed"], 4) if ls["handed"] else None
    return missing


def share_falling(rows):
    """A sentence when the newest day's local share sits SHARE_DROP under the mean of the seven days before it."""
    days = [r for r in rows if (r.get("local_share") or {}).get("share") is not None]
    if len(days) < 2:
        return None
    newest, before = days[-1], days[-8:-1]
    mean = sum(r["local_share"]["share"] for r in before) / len(before)
    ls = newest["local_share"]
    if ls["handed"] >= SHARE_MIN_HANDED and ls["share"] < mean - SHARE_DROP:
        return "the local model finished %.0f%% of the %d pieces handed to it on %s, down from %.0f%% the week " \
               "before, so Claude took back work the PC was meant to do" % (
                   100 * ls["share"], ls["handed"], newest["day"], 100 * mean)
    return None


def local_model_down():
    """(when the local model stopped answering, how many routine turns have run on Claude since) while it is
    still not answering, or None. An outage takes every turn that tries, so it is the unbroken run of lines
    the local model did not answer at the end of the local-first ledger, and it is a reading of the model now
    only while a routine turn has tried inside LOCAL_STALE_HOURS."""
    from zoneinfo import ZoneInfo
    try:
        rows = [json.loads(raw) for raw in open(LOCAL_FIRST) if raw.strip()]
    except (OSError, ValueError):
        return None
    rows = [r for r in rows if isinstance(r, dict) and r.get("at") and r.get("outcome")]
    if not rows or rows[-1]["outcome"] != "unavailable":
        return None
    when = []
    for row in reversed(rows):
        if row["outcome"] != "unavailable":
            break
        try:
            when.append(datetime.datetime.fromisoformat(str(row["at"]).replace("Z", "+00:00")))
        except ValueError:
            return None
    if (datetime.datetime.now(datetime.timezone.utc) - when[0]).total_seconds() > LOCAL_STALE_HOURS * 3600:
        return None
    since = when[-1].astimezone(ZoneInfo(ZONE)).strftime("%b %d %I:%M %p").replace(" 0", " ")
    return since, len(when)
