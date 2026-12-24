"""Counts a machine's caps.json rows where they live and prints the lines the Pi parses.
Sent to the Macs and the PC by DiskCapMachineService.py, after the two modules it imports."""
import base64
import hashlib
import json
import os
import sys
import time
from datetime import datetime

from DiskCapActionService import DEFERRED, enforce
from DiskCapMeasureService import measure

BASE = os.path.dirname(os.path.abspath(__file__))
CAPS_PATH = os.path.join(BASE, "caps.json")
DEFER_HOURS = 24        # an item a row cannot act on yet (open, too young) is unfixed only after this long
DEFER_KEEP = 20         # first-deferred times kept per row; the oldest are kept, so their clocks run on
SKIP_WORDS = {"link": "a link", "outside": "outside home", "git": "in a git folder with work"}


def unfixed_why(skipped, expired):
    """Why a row is still over, in a few words for the ticket: each skip reason with its count.
    A waiting reason is named only once it has waited DEFER_HOURS (expired)."""
    parts = []
    for why, n in sorted(skipped.items()):
        if why == "gone" or (why in DEFERRED and not expired):
            continue
        if why in DEFERRED:
            word = "%s for %d hours" % ("open" if why == "open" else "too new", DEFER_HOURS)
        elif why.startswith("error"):
            word = "not allowed" if "denied" in why or "not permitted" in why else "error (%s)" % why[7:47]
        else:
            word = SKIP_WORDS.get(why, why)
        parts.append("%d %s" % (n, word))
    return ", ".join(parts) or "still over after acting"


def clean_deferred(value):
    """A row's saved first-deferred times ({path: epoch}), with anything damaged left out."""
    if not isinstance(value, dict):
        return {}
    return {p: t for p, t in value.items()
            if isinstance(p, str) and isinstance(t, (int, float)) and not isinstance(t, bool)}


def count_caps(rows, dry, deferred=None):
    """Counts and, unless dry, enforces this machine's rows; prints @over, @row and @defer lines
    the Pi parses. Returns the lines and the @caps numbers."""
    now = time.time()
    lines, over, unfixed = [], 0, 0
    for index, row in enumerate(rows):
        acts = not dry and row.get("action") != "report"
        started, over_before, unfixed_before, ok = time.time(), over, unfixed, "ok"
        try:
            unit, cap, overs = measure(row, now)
            if acts and overs:
                if row["action"] == "trim" and unit != "lines":
                    raise ValueError("trim needs a lines cap")
                note, waiting, skipped = enforce(row, overs, now)
                # A file that vanished needs nobody: the count after acting says whether the row is under.
                stuck = any(why not in DEFERRED + ("gone",) for why in skipped)
                lines.append(note)
                unit, cap, overs = measure(row, now)
                before = clean_deferred((deferred or [])[index] if index < len(deferred or []) else {})
                since = {p: min(before.get(p, now), now) for p in waiting}
                kept = sorted(since, key=since.get)[:DEFER_KEEP]
                for path in kept:
                    lines.append("@defer %d %.0f %s" % (index, since[path], path))
                if waiting:
                    first = min(since.values())
                    lines.append("@note caps deferred %d of %s, waiting since %s" % (
                        len(waiting), row["path"], datetime.fromtimestamp(first).strftime("%Y-%m-%d %H:%M")))
                # Still over is unfixed unless all it waits on passes by itself and has not waited
                # DEFER_HOURS yet. An item dropped past DEFER_KEEP restarts its clock.
                expired = bool(waiting) and min(since.values()) <= now - DEFER_HOURS * 3600
                young = waiting and not stuck and not expired
                if overs and not young:
                    unfixed += 1
                    lines.append("@why %d %s: %s" % (index, row["path"], unfixed_why(skipped, expired)))
            for path, count, _ in overs:
                lines.append("@over %s %d %d %s" % (path, count, cap, unit))
            over += len(overs)
        except Exception as error:
            if acts:
                unfixed += 1
                lines.append("@why %d %s: failed (%s)" % (index, row.get("path", "?"), str(error)[-60:]))
            ok = "failed"
            lines.append("@note caps row %d (%s) failed: %s" % (index + 1, row.get("path", "?"),
                                                                str(error)[-200:]))
        lines.append("@row %d %.2f %d %d %s" % (index, time.time() - started, over - over_before,
                                                unfixed - unfixed_before, ok))
    lines.append("@caps over=%d of=%d unfixed=%d" % (over, len(rows), unfixed))
    return lines, over


def rows_for(rows, machine):
    """The caps.json rows one machine takes: its own, and the ones for "all"."""
    return [r for r in rows if r.get("machine") in (machine, "all")]


def unique_keys(pairs):
    """A JSON object as a dict, refusing a key given twice (json would keep the last one silently)."""
    seen = {}
    for key, value in pairs:
        if key in seen:
            raise ValueError("duplicate key %r" % key)
        seen[key] = value
    return seen


def read_caps():
    """caps.json as (rows, dry). No file means no rows. Raises ValueError saying what is wrong
    with a file that is there but badly shaped."""
    if not os.path.exists(CAPS_PATH):
        return [], True
    try:
        with open(CAPS_PATH) as handle:
            caps = json.load(handle, object_pairs_hook=unique_keys)
    except (OSError, ValueError) as error:
        raise ValueError("caps.json cannot be read (%s)" % str(error)[-120:])
    if not isinstance(caps, dict):
        raise ValueError("caps.json is not an object")
    rows, dry = caps.get("caps"), caps.get("dry", True)
    if not isinstance(rows, list):
        raise ValueError('"caps" in caps.json is not a list')
    if not all(isinstance(r, dict) for r in rows):
        raise ValueError("a row in caps.json is not an object")
    if not isinstance(dry, bool):
        raise ValueError('"dry" in caps.json is not true or false')
    return rows, dry


def caps_main(argv):
    """`caps <machine>` reads caps.json beside this file; `caps --rows <base64>` is how ssh calls it,
    with - for base64 on stdin."""
    if argv[:1] == ["--rows"] and len(argv) > 1:
        if argv[2:3] == ["--expect"]:
            with open(os.path.abspath(__file__), "rb") as handle:
                mine = hashlib.sha256(handle.read()).hexdigest()
            if argv[3:4] != [mine]:
                print("@caps stale: this copy differs from the Pi's")
                return 0
        spec = json.loads(base64.b64decode(sys.stdin.read() if argv[1] == "-" else argv[1]).decode())
        rows, dry, deferred = spec.get("caps", []), spec.get("dry", True), spec.get("deferred")
    else:
        try:
            rows, dry = read_caps()
        except ValueError as error:
            print("@caps skipped: %s" % error)
            return 0
        machine = argv[0] if argv else "pi"
        rows, deferred = rows_for(rows, machine), None
    print("\n".join(count_caps(rows, dry, deferred if isinstance(deferred, list) else None)[0]))
    return 0
