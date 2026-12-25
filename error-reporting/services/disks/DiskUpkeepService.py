#!/usr/bin/env python3
"""Cleans every machine at 02:00 and 14:00, files loose files on the Macs and the PC, and counts caps.json on each run.
Args: --dry-run, --force, --device <name>, show, caps <machine>; only self-rebuilding junk is deleted."""
import fcntl
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from DiskCapCountService import caps_main, read_caps, rows_for
from DiskCapMachineService import caps_for, caps_machine, report_row
from DiskUpkeepCleanService import clean, gb
from DiskUpkeepFilingService import file_loose
from DiskUpkeepMachineService import (
    CONNECT_WAIT, CONNECT_WAIT_MISSED, RUN_HOURS, devices, guard_retired, load)
from DiskUpkeepUnlistedService import UNLISTED_FLOOR, unlisted

BASE = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.expanduser("~")
STATE_PATH = os.path.join(BASE, "state.json")
LOG_PATH = os.path.join(HOME, "routine-logs", "disk-upkeep.log")
UNREACHED_DAYS = 3      # missed this long in a row, a machine is raised every run
UNCOUNTED_HOURS = 6     # a machine that answers but whose caps fail this long is raised every run
UNFILED_DAYS = 3        # a machine that answers but whose files fail to be filed this long is raised
STANDING_DAYS = 1       # any other alert a cleaner reports that still stands this long is raised every run


def save_state(state):
    tmp_path = STATE_PATH + ".tmp"
    with open(tmp_path, "w") as handle:
        json.dump(state, handle, indent=2, sort_keys=True)
    os.replace(tmp_path, STATE_PATH)


def machines_said(names):
    """Machine names for a status line: "the Mac", or "the Desktop, the Mac and the Pi"."""
    named = ["the %s" % name for name in names]
    if len(named) < 3:
        return " and ".join(named)
    return "%s and %s" % (", ".join(named[:-1]), named[-1])


def clean_and_count(device, entry, now, dry, force, rows, caps_dry, saved):
    """Cleans one machine when due, then counts its caps every run. caps_dry alone decides
    whether caps act (caps.json's dry flag, or True under --dry-run)."""
    # misses_since means the machine did not answer last run, so it gets the short connect wait;
    # the 02:00 and 14:00 cleans always give the full wait, so a slow machine is locked out half a day at most.
    missed = entry.get("misses_since") and datetime.fromtimestamp(now).hour not in RUN_HOURS
    device = dict(device, connect_wait=CONNECT_WAIT_MISSED if missed else CONNECT_WAIT)
    line = clean(device, entry, now, dry, force)
    if not entry.get("misses_since"):
        line = "; ".join(filter(None, (line, file_loose(device, entry, now, dry, force)))) or None
    if rows is None:
        return line, None
    if line and (line.startswith(device["name"] + ": not reached") or
                 line.startswith(device["name"] + ": could not be read")):
        mine = rows_for(rows, caps_machine(device))
        return line, ({"error": "asleep", "of": len(mine)} if mine else None)
    return line, caps_for(device, rows, caps_dry, saved, now)


def run_all(dry, force, only):
    machines = [d for d in devices() if not only or d["name"].lower() == only.lower()]
    if not machines:
        print("disk upkeep: no machines to clean", file=sys.stderr)
        return 1
    state = load(STATE_PATH, {})
    # A state file of the wrong shape counts as empty, the same as a cut-off one.
    if not isinstance(state, dict) or not all(isinstance(state.get(k, {}), dict) for k in ("devices", "caps")):
        state = {}
    entries = state.setdefault("devices", {})
    # A machine the guard has retired keeps no record here either: a finding nothing can clear and a miss
    # that only grows would go on being reported long after the machine stopped being cleaned.
    for name in sorted(guard_retired()):
        print("disk upkeep: %s skipped, the device guard has retired it" % name)
        if entries.get(name):
            entries[name] = {}
    for name, entry in list(entries.items()):
        numbers = [entry.get(k, 0) for k in ("misses_since", "last_ok")] if isinstance(entry, dict) else [""]
        if not all(isinstance(n, (int, float)) and not isinstance(n, bool) for n in numbers):
            entries[name] = {}
    now = time.time()
    # caps.json is read once, here. A broken one skips the caps and never touches a clean. Its dry
    # flag is remembered, so a broken file during the dry period files no ticket and after it does.
    caps_dry, skipped = state.get("caps_dry", True), None
    try:
        caps_rows, caps_dry = read_caps()
        caps_dry = caps_dry or dry
        if not dry:
            state["caps_dry"] = caps_dry
    except ValueError as error:
        caps_rows, skipped = None, str(error)
    # Each machine's last good count is kept, so a run that cannot reach a machine still prints
    # its last count (marked with its time) instead of nothing, and a slow row is carried.
    saved = dict(state.get("caps", {}))
    with ThreadPoolExecutor(max_workers=len(machines)) as pool:
        jobs = {d["name"]: pool.submit(clean_and_count, d, entries.setdefault(d["name"], {}), now, dry,
                                       force, caps_rows, caps_dry, saved.get(d["name"]))
                for d in machines}
    lines, counted, crashed = [], {}, []
    for name, job in jobs.items():
        try:
            line, caps = job.result()
            if caps:
                counted[name] = caps
        except Exception as error:
            if dry:
                line = "%s: the cleaner failed: %s" % (name, error)
            else:
                entries[name].setdefault("findings", {})["upkeep-error"] = {
                    "text": "Disk upkeep failed on it: %s" % error, "since": now}
                line = "%s: failed: %s" % (name, error)
                crashed.append("disk upkeep failed on %s" % name)
        if line:
            lines.append(line)
    failed, notes = {}, []
    for name, caps in counted.items():
        if "error" in caps:
            failed[name] = caps
        else:
            notes += ["%s (%s)" % (note, name) for note in caps.pop("notes")]
            saved[name] = dict(caps, at=now)
    # Never time a clause below: a reworded line reads as a new failure to routine-deliver.py. Its
    # repeat hold and MAX_REPORTS already limit repeats; never limit them again here.
    attention = list(crashed)
    if not dry:
        for device in machines:
            since = entries[device["name"]].get("misses_since")
            if since and now - since >= UNREACHED_DAYS * 86400:
                attention.append("%s not reached since %s" % (
                    device["name"], datetime.fromtimestamp(since).strftime("%Y-%m-%d")))
        for device in machines:
            since = entries[device["name"]].get("unfiled_since")
            if since and now - since >= UNFILED_DAYS * 86400:
                attention.append("loose files not filed on %s since %s" % (
                    device["name"], datetime.fromtimestamp(since).strftime("%Y-%m-%d")))
        # A disk short of room is raised every run until a clean finds room again.
        for device in machines:
            findings = entries[device["name"]].get("findings")
            if isinstance(findings, dict) and "low-space" in findings:
                attention.append("%s is low on space" % device["name"])
        # Any other alert a cleaner reports is raised once it has stood a day, so one that nothing
        # clears by itself reaches someone instead of only the log and the state file.
        for device in machines:
            findings = entries[device["name"]].get("findings")
            for key, finding in sorted(findings.items() if isinstance(findings, dict) else []):
                since = finding.get("since") if isinstance(finding, dict) else None
                if key not in ("low-space", "upkeep-error") and isinstance(since, (int, float)) \
                        and now - since >= STANDING_DAYS * 86400:
                    attention.append("%s: %s" % (device["name"], finding.get("text") or key))
        # A machine that answered the clean but whose caps could not be counted keeps its last
        # count. Past UNCOUNTED_HOURS in a row it is raised every run until it is counted again.
        uncounted = state.get("uncounted") if isinstance(state.get("uncounted"), dict) else {}
        for device in machines:
            name = device["name"]
            if name in failed and failed[name]["error"] != "asleep" and not entries[name].get("misses_since"):
                uncounted.setdefault(name, now)
            else:
                uncounted.pop(name, None)
        for name, since in sorted(uncounted.items()):
            if isinstance(since, (int, float)) and now - since >= UNCOUNTED_HOURS * 3600:
                attention.append("caps not counted on %s since %s" % (
                    name, datetime.fromtimestamp(since).strftime("%Y-%m-%d %H:%M")))
        state["uncounted"] = uncounted
        state["caps"] = saved
        known = {d["name"] for d in devices()}
        for table in (entries, state["caps"], state["uncounted"]):
            for name in list(table):
                if name not in known:
                    del table[name]
        state["checked_at"] = now
        save_state(state)
        if lines:
            os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
            stamp = datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M")
            with open(LOG_PATH, "a") as log:
                for line in lines:
                    log.write("%s %s\n" % (stamp, line))
    print("disk upkeep%s: %s" % (" (dry run)" if dry else "", "; ".join(lines) or "every machine is done for now"))
    for name, entry in sorted(entries.items()):
        for finding in entry.get("findings", {}).values():
            print("  %s: %s" % (name, finding["text"]))
    if skipped:
        print("@caps skipped: %s" % skipped)
        if not (dry or caps_dry):
            attention.append("caps skipped: %s" % skipped)
    elif saved or failed:
        for note in notes:
            print(note)
        over = rows = unfixed = 0
        for name, caps in sorted(saved.items()):
            for line in caps["lines"]:
                line, _, when = line.partition("\t")
                print("%s (%s%s)" % (line, name, ", " + when if when else ""))
            over, rows, unfixed = over + caps["over"], rows + caps["of"], unfixed + caps["unfixed"]
        gaps = []
        for name, caps in sorted(saved.items()):
            carried = caps.get("carried") if name not in failed and caps.get("at") == now else None
            if carried:
                gaps.append("%s %d slow rows carried from %s" % (
                    name, len(carried), datetime.fromtimestamp(carried[0]).strftime("%Y-%m-%d %H:%M")))
        for name, caps in sorted(failed.items()):
            why = "asleep" if caps["error"] == "asleep" else "not counted"
            if caps["error"] != "asleep":
                print("@note caps could not be counted on %s: %s" % (name, caps["error"]))
            if name in saved:
                gaps.append("%s %s, its count from %s used" % (
                    name, why, datetime.fromtimestamp(saved[name]["at"]).strftime("%Y-%m-%d %H:%M")))
            else:
                gaps.append("%s %s, %d rows not counted" % (name, why, caps["of"]))
        print("@caps over=%d of=%d unfixed=%d%s" % (over, rows, unfixed,
                                                    " (%s)" % "; ".join(gaps) if gaps else ""))
        # This machine only: the Mac's and the PC's homes aren't this routine's to walk. The
        # wording keeps while any folder is unlisted, so a standing complaint stays one complaint.
        door, unlisted_count = unlisted(caps_rows)
        for line in door:
            print(line)
        print("@unlisted folders=%d floor=%d bytes" % (unlisted_count, UNLISTED_FLOOR))
        if unlisted_count and not dry:
            attention.append("%d folder(s) this machine writes have no caps.json row, so nothing "
                             "caps them (each named in the log)" % unlisted_count)
        # While caps.json is dry nothing is acted on and unfixed stays 0, so no ticket is filed.
        if unfixed and not caps_dry:
            whys = ["%s on %s" % (entry["why"], name) for name, caps in sorted(saved.items())
                    for entry in (caps.get("rows") or {}).values()
                    if isinstance(entry, dict) and entry.get("unfixed") and isinstance(entry.get("why"), str)
                    and entry["why"]]
            said = "caps over=%d%s" % (unfixed, ": " + "; ".join(whys) if whys else "")
            attention.append(said if len(said) < 200 else said[:196] + "...")
        # Name machines, not paths (those are in the @over lines): routine-deliver.py holds a
        # standing complaint only while its wording keeps, counters aside.
        if not caps_dry:
            reported = {}
            for name, caps in saved.items():
                over = sum(1 for key, entry in (caps.get("rows") or {}).items()
                           if report_row(key) and isinstance(entry, dict) and entry.get("over"))
                if over:
                    reported[name] = over
            if reported:
                said = "report rows over cap: %d on %s (each named in the log)" % (
                    sum(reported.values()), machines_said(sorted(reported)))
                attention.append(said if len(said) < 200 else said[:196] + "...")
    # One status line: whoever reads it takes the last ROUTINE-STATUS line only.
    if attention:
        print("ROUTINE-STATUS: attention %s" % "; ".join(attention))
    else:
        counts = [c for c in saved.values() if isinstance(c, dict)]
        caps = "caps skipped" if skipped else "caps over=%d of=%d" % (
            sum(c.get("over", 0) for c in counts), sum(c.get("of", 0) for c in counts))
        # Each machine line up to its first bracket, so no ssh error or address goes in.
        said = "%s; %s" % (caps, "; ".join(line.split(" (")[0] for line in lines)
                           or "every machine is done for now")
        print("ROUTINE-STATUS: ok %s" % (said if len(said) < 140 else said[:136] + "..."))
    return 0


def show():
    state = load(STATE_PATH, {})
    for name, entry in sorted(state.get("devices", {}).items()):
        last = entry.get("last")
        if last:
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(last["at"]))
            print("%s: cleaned %s, freed %s, %s free of %s" % (name, when, gb(last["freed"]), gb(last["free"]),
                                                              gb(last["total"])))
            for what, size in sorted(last["items"].items(), key=lambda kv: -kv[1]):
                print("    %8s  %s" % (gb(size), what))
            for what, size in sorted(last.get("leftovers", {}).items(), key=lambda kv: -kv[1]):
                print("    %8s  %s (in the Trash)" % (gb(size), what))
        else:
            print("%s: never cleaned" % name)
        if entry.get("last_error"):
            print("  last try failed: %s" % entry["last_error"])
        for finding in entry.get("findings", {}).values():
            print("  - %s" % finding["text"])
    return 0


def main(argv):
    if argv[:1] == ["show"]:
        return show()
    if argv[:1] == ["caps"]:
        return caps_main(argv[1:])
    only = None
    if "--device" in argv:
        at = argv.index("--device")
        only = argv[at + 1] if at + 1 < len(argv) else None
    with open(os.path.join(BASE, ".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return run_all("--dry-run" in argv, "--force" in argv, only)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
