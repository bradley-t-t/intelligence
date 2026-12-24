#!/usr/bin/env python3
"""Keeps the Mac mini's screen clear: quits apps left open, hides the ones jobs read from, cancels stale prompts.
Also keeps the screen from locking, since prompts cannot be seen on a locked one.
Args: none for one pass, dry to print what a pass would do, status for the line the off-Pi watch reads.
A pass acts only when nobody has used the keyboard or mouse for IDLE seconds, and never approves a prompt."""

import json
import os
import re
import signal
import subprocess
import sys
import time

BASE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(BASE, "state.json")
LOG = os.path.expanduser("~/Library/Logs/desktop-upkeep.log")

IDLE = 600            # seconds with no keyboard or mouse before a pass may touch anything
QUIET = 3600          # seconds an app must sit unused before it is quit
PROMPT_AGE = 600      # seconds a prompt may wait for an answer nobody is there to give
BUSY_CPU = 0.03       # share of one core above which an app is working, not left over
WORKED = 7200         # seconds an app remote work opened may stay busy before it counts as left over
TRIES = 3             # quits an app may refuse before it is raised
STALE = 1800          # seconds without a pass before status says the job stopped
REPEAT_DAYS = 3       # different days in the last week a prompt was cancelled before it is raised
WEEK = 7 * 86400
AWAKE = 900           # seconds each pass holds the screen on, longer than the gap to the next pass

KEEP = {"com.anthropic.claudefordesktop"}
# Finder cannot stay closed, and jobs read mail, texts and calendars through the others.
HIDE = {"com.apple.finder", "com.apple.mail", "com.apple.MobileSMS", "com.apple.iCal",
        "com.apple.AddressBook", "com.apple.Notes"}
TERMINALS = {"com.apple.Terminal", "com.googlecode.iterm2"}
SHELLS = {"login", "zsh", "bash", "sh", "fish"}
# What marks an app as opened by remote work rather than by a person: a browser profile kept with the Claude files, a
# browser driven by a script, or a phone simulator. Such an app can stay busy for days with nobody watching it.
REMOTE = re.compile(r"/\.claude/|/claude-\d|--remote-debugging-port|/Simulator\.app/")
PROMPTS = {"UserNotificationCenter", "SecurityAgent", "CoreLocationAgent", "CoreServicesUIAgent",
           "universalAccessAuthWarn"}

LOOK = """
ObjC.import('AppKit'); ObjC.import('CoreGraphics');
var running = $.NSWorkspace.sharedWorkspace.runningApplications, apps = [];
for (var i = 0; i < running.count; i++) {
  var a = running.objectAtIndex(i);
  if (a.activationPolicy == 0) apps.push({pid: a.processIdentifier, id: ObjC.unwrap(a.bundleIdentifier) || '',
    name: ObjC.unwrap(a.localizedName) || '', hidden: !!a.hidden});
}
var seen = ObjC.deepUnwrap(ObjC.castRefToObject($.CGWindowListCopyWindowInfo(17, 0))) || [];
JSON.stringify({apps: apps, windows: seen.map(w => ({pid: w.kCGWindowOwnerPID, owner: w.kCGWindowOwnerName,
  layer: w.kCGWindowLayer}))});
"""
TELL = """
ObjC.import('AppKit');
function run(argv) {
  var a = $.NSRunningApplication.runningApplicationWithProcessIdentifier(parseInt(argv[1]));
  if (!a.isNil()) { if (argv[0] == 'quit') a.terminate; else a.hide; }
}
"""


def sh(*args, timeout=30):
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout)


def look():
    out = sh("/usr/bin/osascript", "-l", "JavaScript", "-e", LOOK)
    if out.returncode:
        raise RuntimeError("the screen could not be read: %s" % out.stderr.strip())
    return json.loads(out.stdout)


def tell(what, pid):
    sh("/usr/bin/osascript", "-l", "JavaScript", "-e", TELL, what, str(pid))


def idle_seconds():
    found = re.search(r'"HIDIdleTime" = (\d+)', sh("/usr/sbin/ioreg", "-c", "IOHIDSystem", "-d", "4").stdout)
    if not found:
        raise RuntimeError("the keyboard's idle time could not be read")
    return int(found.group(1)) / 1e9


def seconds(clock):
    """ps prints times as [dd-]hh:mm:ss or mm:ss.cc."""
    days, _, rest = clock.rpartition("-")
    total = 0.0
    for part in rest.split(":"):
        total = total * 60 + float(part)
    return total + int(days or 0) * 86400


def processes():
    rows = {}
    for line in sh("/bin/ps", "-axo", "pid=,ppid=,etime=,time=,comm=").stdout.splitlines():
        pid, parent, age, cpu, command = line.split(None, 4)
        rows[int(pid)] = {"parent": int(parent), "age": seconds(age), "cpu": seconds(cpu), "command": command}
    return rows


def family(pid, table):
    found, stack = [], [pid]
    while stack:
        one = stack.pop()
        found.append(one)
        stack += [p for p, row in table.items() if row["parent"] == one]
    return [p for p in found if p in table]


def runs_a_command(pid, table):
    return any(os.path.basename(table[p]["command"]).lstrip("-") not in SHELLS
               for p in family(pid, table) if p != pid)


def left_by_work(pid, table):
    """An app remote work opened long enough ago that whatever it was opened for is over, busy or not."""
    if pid not in table or table[pid]["age"] < WORKED:
        return False
    return bool(REMOTE.search(sh("/bin/ps", "-p", str(pid), "-o", "args=").stdout))


def started_lately(table):
    """What started just before a prompt was first seen: the lead on who asked for it."""
    system = ("/System/", "/usr/libexec/", "/usr/sbin/", "/bin/ps")
    names = {os.path.basename(row["command"]) for row in table.values()
             if row["age"] < 360 and not row["command"].startswith(system)}
    return sorted(names)[:8]


def load():
    try:
        with open(STATE) as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def save(state):
    with open(STATE + ".new", "w") as handle:
        json.dump(state, handle, indent=1)
    os.replace(STATE + ".new", STATE)


def log(line):
    with open(LOG, "a") as handle:
        handle.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), line))


def crash_notices_off(dry):
    """A crashed test build would otherwise queue a notice only a person at the screen can close."""
    if sh("/usr/bin/defaults", "read", "com.apple.CrashReporter", "DialogType").stdout.strip() != "none" and not dry:
        sh("/usr/bin/defaults", "write", "com.apple.CrashReporter", "DialogType", "none")


def keep_unlocked():
    """The Mac locks only after its display sleeps or its screen saver starts, so neither may happen."""
    if sh("/usr/bin/defaults", "-currentHost", "read", "com.apple.screensaver", "idleTime").stdout.strip() != "0":
        sh("/usr/bin/defaults", "-currentHost", "write", "com.apple.screensaver", "idleTime", "-int", "0")
    # In a session of its own, or launchd would end it with this pass.
    subprocess.Popen(["/usr/bin/caffeinate", "-d", "-t", str(AWAKE)], start_new_session=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def locked():
    return '"IOConsoleLocked" = Yes' in sh("/usr/sbin/ioreg", "-n", "Root", "-d1").stdout


def sweep(dry=False):
    now = time.time()
    state = load()
    if not dry:
        keep_unlocked()
    crash_notices_off(dry)
    seen, table, away = look(), processes(), idle_seconds()
    old_apps, old_prompts = state.get("apps", {}), state.get("prompts", {})
    apps, prompts, done = {}, {}, []
    shown = {w["pid"] for w in seen["windows"] if w["layer"] == 0}

    for app in seen["apps"]:
        if app["id"] in KEEP:
            continue
        pid, key = app["pid"], "%s %d" % (app["id"], app["pid"])
        if app["id"] in HIDE:
            if away >= IDLE and pid in shown:
                done.append("hid %s" % app["name"])
                if not dry:
                    tell("hide", pid)
            continue
        cpu = sum(table[p]["cpu"] for p in family(pid, table))
        row = dict(old_apps.get(key) or {"name": app["name"], "quiet": now, "tries": 0})
        share = (cpu - row.get("cpu", cpu)) / max(now - row.get("at", now), 1)
        remote = left_by_work(pid, table)
        if away < IDLE or (share > BUSY_CPU and not remote) or (app["id"] in TERMINALS and runs_a_command(pid, table)):
            row.update(quiet=now, tries=0)
        row.update(cpu=cpu, at=now)
        if now - row["quiet"] >= QUIET and row["tries"] < TRIES:
            row["tries"] += 1
            done.append("asked %s to quit" % app["name"])
            if not dry:
                tell("quit", pid)
        elif row["tries"] >= TRIES and remote:
            done.append("ended %s, which remote work left open" % app["name"])
            if not dry:
                os.kill(pid, signal.SIGTERM)
        elif row["tries"] >= TRIES and pid in shown and not app["hidden"]:
            done.append("hid %s, which will not quit" % app["name"])
            if not dry:
                tell("hide", pid)
        apps[key] = row

    cancelled = [c for c in state.get("cancelled", []) if now - c["at"] < WEEK]
    for window in seen["windows"]:
        if window["owner"] not in PROMPTS:
            continue
        key = "%s %d" % (window["owner"], window["pid"])
        if key in prompts:
            continue
        row = dict(old_prompts.get(key) or {"since": now, "after": started_lately(table)})
        prompts[key] = row
        if away >= IDLE and now - row["since"] >= PROMPT_AGE:
            done.append("cancelled a prompt from %s, seen after %s started"
                        % (window["owner"], ", ".join(row["after"]) or "nothing new"))
            if not dry:
                cancelled.append({"at": now, "owner": window["owner"], "after": row["after"]})
                try:
                    os.kill(window["pid"], signal.SIGKILL)
                except OSError:
                    pass

    # Restarting Notification Center puts its banners away; they stay in its list.
    today = time.strftime("%Y-%m-%d")
    if away >= IDLE and state.get("banners") != today:
        done.append("put the notification banners away")
        if not dry:
            sh("/usr/bin/killall", "NotificationCenter")
            state["banners"] = today

    if dry:
        print("idle %d s" % away)
        print("\n".join(done) or "nothing to do")
        return
    for line in done:
        log(line)
    state.update(ran=now, away=away, apps=apps, prompts=prompts, cancelled=cancelled[-200:])
    save(state)


def status():
    state, now, wrong = load(), time.time(), []
    if now - state.get("ran", 0) > STALE:
        wrong.append("no pass in the last %d minutes" % (STALE / 60))
    if locked():
        wrong.append("the screen is locked")
    wrong += ["%s will not quit" % row["name"] for row in state.get("apps", {}).values() if row["tries"] >= TRIES]
    if state.get("away", 0) >= IDLE:
        wrong += ["a prompt from %s will not close" % key.split()[0] for key, row in state.get("prompts", {}).items()
                  if now - row["since"] > PROMPT_AGE * 3]
    days = {}
    for one in state.get("cancelled", []):
        days.setdefault(one["owner"], {})[time.strftime("%Y-%m-%d", time.localtime(one["at"]))] = one["after"]
    for owner, held in sorted(days.items()):
        if len(held) >= REPEAT_DAYS:
            wrong.append("prompts from %s came back on %d days this week, last after %s started"
                         % (owner, len(held), ", ".join(held[max(held)]) or "nothing new"))
    print("desktop needs attention: " + "; ".join(wrong) if wrong else "desktop clear")


if __name__ == "__main__":
    word = sys.argv[1] if len(sys.argv) > 1 else ""
    if word == "status":
        status()
    else:
        sweep(dry=word == "dry")
