"""Has each machine count its own caps, over ssh for all but the Pi, and carries its slow rows between runs."""
import base64
import hashlib
import json
import os
import subprocess
import tempfile
from datetime import datetime

from DiskCapCountService import clean_deferred, count_caps, rows_for
from DiskUpkeepMachineService import connect_opts, cycle_start, ssh

BASE = os.path.dirname(os.path.abspath(__file__))
# What a machine runs to count its caps, each module after the ones it imports. They travel as one
# script, since python reads it from stdin on a Mac and from a single copied file on the PC.
CAPS_MODULES = ("DiskCapMeasureService", "DiskCapActionService", "DiskCapCountService")
CAPS_SCRIPT = """import sys, types
for name, source in %a:
    module = types.ModuleType(name)
    module.__file__ = __file__
    sys.modules[name] = module
    exec(compile(source, name + ".py", "exec"), module.__dict__)
sys.exit(module.caps_main(sys.argv[2:]))
"""
REMOTE_CAPS = "disk-upkeep-caps.py"
SLOW_ROW = 5            # seconds: a row slower than this is counted twice a day, and carried in between


def caps_machine(device):
    """Which machine's caps.json rows a device takes: the Pi itself, the Mac, the PC."""
    if device.get("caps"):
        return device["caps"]
    if device.get("local"):
        return "pi"
    return {"mac": "mac", "windows": "pc"}.get(device["kind"], device["name"].lower())


def caps_script():
    """The counter's modules as the one script another machine runs, the same bytes until a module changes."""
    sources = []
    for name in CAPS_MODULES:
        with open(os.path.join(BASE, name + ".py"), encoding="utf-8") as handle:
            sources.append((name, handle.read()))
    return (CAPS_SCRIPT % (sources,)).encode()


def run_caps(device, rows, dry, deferred=None):
    """Counts one machine's caps where it lives. Returns the lines it printed."""
    if device.get("local"):
        return count_caps(rows, dry, deferred)[0]
    payload = base64.b64encode(json.dumps({"dry": dry, "caps": rows, "deferred": deferred or []}).encode()).decode()
    source = caps_script()

    def ask(argv, stdin):
        result = subprocess.run(argv, input=stdin, capture_output=True, timeout=900)
        if result.returncode == 255:  # ssh itself could not connect
            raise Asleep()
        out = result.stdout.decode(errors="replace")
        return [l.rstrip("\r") for l in out.splitlines() if l.startswith("@")], result

    if device["kind"] == "windows":
        # The PC keeps its copy; it is sent again only when it is missing or differs from this one.
        # The rows go in on stdin: cmd.exe cuts a command line off at 8,191 characters.
        argv = ssh(device) + ["python %s caps --rows - --expect %s" % (
            REMOTE_CAPS, hashlib.sha256(source).hexdigest())]
        lines, result = ask(argv, payload.encode())
        if not any(l.startswith("@caps over=") for l in lines):
            with tempfile.NamedTemporaryFile(suffix=".py") as script:
                script.write(source)
                script.flush()
                copy = subprocess.run(["scp", "-q"] + connect_opts(device) +
                                      [script.name, "%s:%s" % (device["ssh"], REMOTE_CAPS)],
                                      capture_output=True, text=True, timeout=120)
            if copy.returncode != 0:
                raise RuntimeError((copy.stderr or "scp failed").strip()[-300:])
            lines, result = ask(argv, payload.encode())
    else:
        lines, result = ask(ssh(device) + ["python3 - caps --rows %s" % payload], source)
    if not any(l.startswith("@caps over=") for l in lines):
        raise RuntimeError((result.stderr.decode(errors="replace") or
                            "the counter printed nothing (exit %d)" % result.returncode).strip()[-300:])
    return lines


class Asleep(Exception):
    """The machine did not answer ssh."""


def saved_row(last):
    """A saved row count, or None when any part of it is the wrong type (a damaged or
    hand-edited state file): that row is then counted again and its entry replaced."""
    if not isinstance(last, dict) or not isinstance(last.get("lines"), list) or \
            not all(isinstance(l, str) for l in last["lines"]):
        return None
    numbers = [last.get(k) for k in ("secs", "at", "over", "unfixed")]
    if not all(isinstance(n, (int, float)) and not isinstance(n, bool) for n in numbers):
        return None
    return last


def row_key(row):
    """A row's name in the saved counts: the whole row, so an edited row is counted afresh."""
    return json.dumps(row, sort_keys=True)


def report_row(key):
    """The row a saved count's key names when it only reports, or None."""
    try:
        row = json.loads(key)
    except ValueError:
        return None
    return row if isinstance(row, dict) and row.get("action") == "report" else None


def caps_for(device, rows, dry, saved, now):
    """One machine's count: its lines and @caps numbers, or why it failed (never affects the clean).
    A row slower than SLOW_ROW is counted after 02:00 and after 14:00, and carried in between."""
    rows = rows_for(rows, caps_machine(device))
    if not rows:
        return None
    before = saved.get("rows") if isinstance(saved, dict) and isinstance(saved.get("rows"), dict) else {}
    since = cycle_start(now)
    counted = {}
    for key in {row_key(r) for r in rows}:
        last = saved_row(before.get(key))
        # Recount when the dry setting changed (so the row really acts), items wait (so an open
        # file is retried next hour) or the row was over (so a repair shows within the hour).
        if last and last.get("ok") and last.get("dry") is dry and last["secs"] > SLOW_ROW and \
                last["at"] >= since and not last.get("deferred") and not last.get("over"):
            counted[key] = last
    todo = [r for r in rows if row_key(r) not in counted]
    notes = []
    if todo:
        waited = [clean_deferred(before.get(row_key(r), {}).get("deferred")
                                 if isinstance(before.get(row_key(r)), dict) else None) for r in todo]
        try:
            lines = run_caps(device, todo, dry, waited)
        except Asleep:
            return {"error": "asleep", "of": len(rows)}
        except Exception as error:
            return {"error": str(error)[-200:], "of": len(rows)}
        overs, waiting, whys = [], {}, {}
        for line in lines:
            if line.startswith("@why "):
                fields = line.split(None, 2)
                if len(fields) == 3 and fields[1].isdigit():
                    whys[int(fields[1])] = fields[2]
                continue
            if line.startswith("@defer "):
                fields = line.split(None, 3)
                try:
                    waiting.setdefault(int(fields[1]), {})[fields[3]] = float(fields[2])
                except (IndexError, ValueError):
                    pass
            elif line.startswith("@over "):
                overs.append(line)
            elif line.startswith("@note "):
                notes.append(line)
            elif line.startswith("@row "):
                fields = line.split()
                try:
                    row = todo[int(fields[1])]
                    counted[row_key(row)] = {"lines": overs, "secs": float(fields[2]), "over": int(fields[3]),
                                             "unfixed": int(fields[4]), "ok": fields[5] == "ok", "at": now,
                                             "dry": dry, "deferred": waiting.get(int(fields[1]), {}),
                                             "why": whys.get(int(fields[1]), "")}
                except (IndexError, ValueError):
                    pass
                overs = []
        for row in todo:  # a counter that printed no @row lines: count the row once, carry nothing
            counted.setdefault(row_key(row), {"lines": [], "secs": 0, "over": 0, "unfixed": 0,
                                              "ok": False, "at": now, "dry": dry})
    result = {"lines": [], "over": 0, "of": len(rows), "unfixed": 0, "notes": notes, "rows": counted,
              "carried": sorted(r["at"] for r in counted.values() if r["at"] < now)}
    for key in sorted(counted, key=lambda k: [row_key(r) for r in rows].index(k)):
        entry = counted[key]
        mark = "" if entry["at"] >= now else "\tcounted %s" % datetime.fromtimestamp(entry["at"]).strftime(
            "%Y-%m-%d %H:%M")
        result["lines"] += [line + mark for line in entry["lines"]]
        result["over"] += entry["over"]
        result["unfixed"] += entry["unfixed"]
    return result
