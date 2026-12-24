"""The plan's weekly limit as Claude Code reads it, and routines' part of it."""
import datetime
import json
import shutil
import subprocess

from UsageCountLedgerService import HOME, STATE, ZONE

# One short turn whose stream carries the plan's weekly limit as Claude Code reads it. The marker makes its
# cost this routine's own.
METER = ["-p", "[SCHEDULED TASK usage-count] Reply with the word ok.", "--model", "haiku",
         "--output-format", "stream-json", "--verbose"]


def week_share(rows):
    """Routines' share of the last 7 counted days together."""
    week = rows[-7:]
    total = sum(r["total"] for r in week)
    return round(sum(r["routines_total"] for r in week) / total, 4) if total else None


def limit_week(rows):
    """How much of the plan's weekly limit is used, and routines' part of it: the limit used times routines'
    share of the counted spending since the limit's week began. Usage on claude.ai outside these machines and
    cloud tasks counts against the limit but not in the spending, so routines' part reads a little high."""
    from zoneinfo import ZoneInfo
    claude = shutil.which("claude") or HOME + "/.local/bin/claude"
    try:
        out = subprocess.run([claude] + METER, capture_output=True, text=True, timeout=180, cwd=STATE).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    window = None
    for raw in out.splitlines():
        try:
            event = json.loads(raw)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "rate_limit_event":
            found = ((event.get("rate_limit_info") or {}).get("unifiedWindows") or {}).get("seven_day") or {}
            if isinstance(found.get("utilization"), (int, float)) and found.get("resetsAt"):
                window = found
    if not window:
        return None
    zone = ZoneInfo(ZONE)
    # Counted days are whole days, so the week starts on the day nearest its real start, held back to the
    # newest counted day. Only finished days are counted, so a week that began after midday on the newest of
    # them rounds forward to a day no run has counted yet, and every counted day falls outside the week: the
    # limit was read and would then be dropped for the whole of that week, reported as a limit that could not
    # be read. Routines' share moves little day to day, so taking it from the newest counted day holds.
    since = datetime.datetime.fromtimestamp(window["resetsAt"] - 7 * 86400 + 43200, zone).date().isoformat()
    if rows:
        since = min(since, rows[-1]["day"])
    week = [r for r in rows if r["day"] >= since]
    total = sum(r["total"] for r in week)
    if not total:
        return None
    share = sum(r["routines_total"] for r in week) / total
    return {"used": round(100 * window["utilization"], 1), "routines": round(100 * window["utilization"] * share, 1),
            "share": round(share, 4), "since": since,
            "resets": datetime.datetime.fromtimestamp(window["resetsAt"], zone).isoformat(timespec="minutes")}
