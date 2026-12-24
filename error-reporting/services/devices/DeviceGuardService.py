#!/usr/bin/env python3
"""Checks every device for a new way in (launch jobs, boot units, accounts, keys) and its defenses.
A new or still-open finding ends the run with `attention`; `show` lists them, only the owner runs `accept`."""

import fcntl
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

BASE = os.path.dirname(os.path.abspath(__file__))
# Installed, every module sits beside this file; in a checkout the helpers have a folder of their own.
sys.path.append(os.path.join(BASE, "..", "..", "utils", "devices"))

from DeviceGuardFindingUtility import WINDOWED, assess, digest, rekeyed  # noqa: E402
from DeviceGuardProbeService import parse, run_probe  # noqa: E402
from DeviceGuardReviewedService import (SUNDAY_CHECKOUT, reviewed_cron, reviewed_jobs, reviewed_safe,  # noqa: E402
                                        reviewed_units, sunday_installs)
from DeviceGuardStatusUtility import status_line  # noqa: E402
from DeviceGuardTicketService import ask_review  # noqa: E402

CONFIG_PATH = os.path.join(BASE, "config.json")
STATE_PATH = os.path.join(BASE, "state.json")

# How many windowed findings a device remembers having raised, newest kept.
SEEN_CAP = 200

# A device that has not answered for this long is retired rather than kept as a finding nobody can
# retire: only the owner may run `accept`, so a server that is gone sat unread for 887 hours and
# counted as attention on every run. A retired device is still probed every run and its return is a
# finding of its own, so nothing is hidden by retiring one - what stops is a machine that no longer
# exists taking a line in a list the owner has to read.
RETIRE_AFTER_HOURS = 21 * 24

# A daily scan, not one every run.
PATCH_EVERY_SECONDS = 20 * 3600

# How many passes a device remembers, so a run can print and count every one of them.
PASSED_CAP = 100


def load(path, default):
    try:
        with open(path) as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def save_state(state):
    tmp_path = STATE_PATH + ".tmp"
    with open(tmp_path, "w") as handle:
        json.dump(state, handle, indent=2, sort_keys=True)
    os.replace(tmp_path, STATE_PATH)


def check(device, entry, now, home_prefixes=(), sunday=None):
    """Reads one device, updates its entry, and returns nothing."""
    patch = device.get("patch") and device["kind"] == "windows" and \
        now - entry.get("last_patch", 0) >= PATCH_EVERY_SECONDS
    try:
        output = run_probe(device, patch)
    except Exception as error:
        entry["misses_since"] = entry.get("misses_since") or now
        entry["last_error"] = str(error)[-300:]
        offline_ok = device.get("offline_ok_hours", 24) * 3600
        if now - entry["misses_since"] >= offline_ok:
            hours = int((now - entry["misses_since"]) / 3600)
            entry.setdefault("findings", {})["unreachable"] = {
                "text": "Could not check it for %d hours: %s" % (hours, entry["last_error"]),
                "since": entry.get("findings", {}).get("unreachable", {}).get("since", now),
            }
            # Past the limit the device is retired: its findings go, because a machine nothing can
            # reach is not a way in, and it is the only finding class a run may close by itself.
            # It keeps being probed, and `check` below makes its return a finding.
            if now - entry["misses_since"] >= device.get("retire_after_hours", RETIRE_AFTER_HOURS) * 3600:
                entry.setdefault("retired", {"since": now, "hours": hours})
                entry["findings"] = {}
        return
    lists, facts, infos, alerts = parse(output)
    local = device.get("local")
    passed = []
    installs, problems = sunday or ({}, [])
    own = {"startup": installs.get("startup", set())} if local else \
        {"scheduled-tasks": installs.get("scheduled-tasks", set())} if device["kind"] == "windows" else {}
    current = assess(entry, lists, facts, alerts, reviewed_cron() if local else None,
                     reviewed_units() if local else None, reviewed_jobs(device["name"]),
                     reviewed_safe(device["name"]), home_prefixes, passed, own)
    if local:
        for text in problems:
            current["sunday-repo:%s" % digest(text)] = text
    entry["passed"] = sorted(passed)[:PASSED_CAP]
    previous = rekeyed(entry.get("findings", {}))
    entry["findings"] = {
        key: {"text": text, "since": previous.get(key, {}).get("since", now)}
        for key, text in current.items()
    }
    # A device retired as gone that answers again is news in itself, whatever it reports: its baseline
    # is kept, so anything added while it was away is a finding beside this one.
    came_back = entry.pop("retired", None)
    if came_back:
        entry["findings"]["back:retired"] = {
            "text": "A device retired after %d hours without an answer has answered again" % came_back["hours"],
            "since": now}
    # A windowed finding drops out when its source goes quiet and comes back when it
    # logs in again; remembering it keeps the return from reading as new.
    seen = [k for k in entry.get("seen", []) if k not in current]
    seen += sorted(k for k in current if k.split(":")[1:2] and k.split(":")[1] in WINDOWED
                   and k.startswith("new:"))
    entry["seen"] = seen[-SEEN_CAP:]
    entry["last"] = {"lists": {k: sorted(v) for k, v in lists.items()}, "facts": facts}
    entry["info"] = infos
    entry["last_ok"] = now
    entry.pop("misses_since", None)
    entry.pop("last_error", None)
    if patch:
        entry["last_patch"] = now


def run_all():
    config = load(CONFIG_PATH, None)
    if not config:
        print("device guard: no config.json beside the script", file=sys.stderr)
        return 1
    state = load(STATE_PATH, {})
    devices = state.setdefault("devices", {})
    now = time.time()
    before = {name: set(rekeyed(entry.get("findings", {}))) | set(entry.get("seen", []))
              for name, entry in devices.items()}
    with ThreadPoolExecutor(max_workers=len(config["devices"])) as pool:
        home_prefixes = config.get("home_prefixes", [])
        try:
            sunday = sunday_installs(os.path.expanduser(config.get("sunday_checkout", SUNDAY_CHECKOUT)))
        except (OSError, subprocess.SubprocessError) as error:
            sunday = ({}, ["The Sunday repository's checkout on the Pi could not be read, so its own "
                           "installs are not told apart: %s" % error])
        jobs = {device["name"]: pool.submit(check, device, devices.setdefault(device["name"], {}),
                                            now, home_prefixes, sunday)
                for device in config["devices"]}
    for name, job in jobs.items():
        try:
            job.result()
        except Exception as error:
            # A bug in the guard is not a clean device: it stays a finding.
            devices[name].setdefault("findings", {})["guard-error"] = {
                "text": "The device guard failed while reading it: %s" % error, "since": now}
    # A device taken out of the config stops being reported.
    for name in list(devices):
        if name not in {d["name"] for d in config["devices"]}:
            del devices[name]
    try:
        problem = ask_review(state, config, now)
    except (OSError, subprocess.SubprocessError) as error:
        problem = "The ticket handing standing findings to a reviewer could not be written: %s" % error
    local = next((d["name"] for d in config["devices"] if d.get("local")), None)
    if local in devices:
        # One key, so a failure that repeats is the same finding and not a new one each run.
        findings = devices[local].setdefault("findings", {})
        if problem:
            findings["review-ask"] = {"text": problem, "since": findings.get("review-ask", {}).get("since", now)}
        else:
            findings.pop("review-ask", None)
    state["checked_at"] = now
    save_state(state)
    # The removed sweep reads the state just saved, so it runs after the save; a failure is a finding.
    sweep_path = os.path.join(BASE, "removed_sweep.py")
    if local in devices and os.path.exists(sweep_path):
        findings = devices[local].setdefault("findings", {})
        try:
            done = subprocess.run([sys.executable, "-I", sweep_path, "hand-over"], capture_output=True,
                                  text=True, timeout=600)
            print(done.stdout.strip().splitlines()[0] if done.stdout.strip() else "removed sweep: no output")
            failed = done.returncode != 0 and (done.stderr.strip()[-200:] or "exited %d" % done.returncode)
        except (OSError, subprocess.SubprocessError) as error:
            failed = str(error)
        if failed:
            findings["removed-sweep"] = {"text": "The removed sweep failed: %s" % failed,
                                         "since": findings.get("removed-sweep", {}).get("since", now)}
        else:
            findings.pop("removed-sweep", None)
        save_state(state)
    total = sum(len(e.get("findings", {})) for e in devices.values())
    passes = sum(len(e.get("passed", [])) for e in devices.values())
    print("device guard: %d device(s), %d open finding(s), %d passed by rule" % (
        len(devices), total, passes))
    for name, entry in sorted(devices.items()):
        for finding in entry.get("findings", {}).values():
            print("  %s: %s" % (name, finding["text"]))
    # Printed beside the findings every run, so what a rule is passing is read as often as what it
    # raises and a list that has grown past what anyone meant to pass is visible.
    for name, entry in sorted(devices.items()):
        for line in entry.get("passed", []):
            print("  %s passed: %s" % (name, line))
    print(status_line(devices, before, now))
    return 0


def accept(name=None):
    """Takes a device's last reading as its normal, alerts included: an accepted alert stays quiet
    while it is raised and is news again once it clears and comes back."""
    state = load(STATE_PATH, {})
    for device, entry in state.get("devices", {}).items():
        if name and device.lower() != name.lower():
            continue
        if "last" not in entry:
            print("%s: never read, nothing to accept" % device)
            continue
        entry["baseline"] = {"lists": entry["last"]["lists"], "facts": entry["last"]["facts"]}
        alerts = {k: v["text"] for k, v in rekeyed(entry.get("findings", {})).items() if k.startswith("alert:")}
        entry.setdefault("accepted_alerts", {}).update(alerts)
        # A reviewed crontab line, startup unit or job that is gone is fixed on main, never accepted here.
        entry["findings"] = {k: v for k, v in entry.get("findings", {}).items()
                             if k.startswith(("cron-gone:", "unit-gone:", "job-gone:"))}
        print("%s: accepted as it was read, with %d alert(s)" % (device, len(alerts)))
        for text in sorted(alerts.values()):
            print("  accepted alert: %s" % text)
    save_state(state)
    return 0


def show():
    state = load(STATE_PATH, {})
    for name, entry in sorted(state.get("devices", {}).items()):
        read = time.strftime("%Y-%m-%d %H:%M", time.localtime(entry["last_ok"])) if entry.get("last_ok") else "never"
        print("%s (last read %s)" % (name, read))
        for finding in entry.get("findings", {}).values():
            print("  - %s" % finding["text"])
    return 0


def main(argv):
    with open(os.path.join(BASE, ".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if argv[:1] == ["accept"]:
            return accept(argv[1] if len(argv) > 1 else None)
        if argv[:1] == ["show"]:
            return show()
        return run_all()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
