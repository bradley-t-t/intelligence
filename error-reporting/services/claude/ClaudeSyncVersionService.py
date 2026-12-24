"""Keeps Claude Code and the Claude app current on every machine, checked against the published versions."""

import json
import re
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from ClaudeProbeVersionService import behind
from ClaudeSyncRemoteService import Offline, remote

CLI_NEWEST = "https://downloads.claude.ai/claude-code-releases/latest"
MAC_APP_NEWEST = "https://formulae.brew.sh/api/cask/claude.json"
# Hours each part may stay behind on a machine that answers before it is raised.
CLI_HOURS = 24
APP_HOURS = 72
# Hours between two restarts of one app, so a restart that fixes nothing can't repeat all day.
RESTART_HOURS = 6


def published():
    """The newest (Claude Code, Mac app) versions, each None when its page can't be read."""
    def read(url):
        try:
            with urllib.request.urlopen(url, timeout=20) as page:
                return page.read().decode("utf-8", "replace").strip()
        except OSError:
            return ""
    cli = read(CLI_NEWEST)
    try:
        app = json.loads(read(MAC_APP_NEWEST)).get("version", "").split(",")[0]
    except ValueError:
        app = None
    return cli if re.fullmatch(r"\d+(\.\d+)+", cli) else None, app or None


def overdue(clocks, name, late, hours, now):
    """Starts a clock when something falls behind and clears it when it catches up. True once it ran too long."""
    if not late:
        clocks.pop(name, None)
        return False
    return now - clocks.setdefault(name, now) > hours * 3600


def version_pass(machines, state, min_idle, dry_run):
    """Updates every machine that answers. Returns (lines, attention, notes)."""
    lines, attention, notes = [], [], []
    now = time.time()
    seen = state.setdefault("versions", {})
    newest_cli, newest_app = published()
    if overdue(seen, "unread", not (newest_cli and newest_app), CLI_HOURS, now):
        attention.append("the newest Claude versions couldn't be read for %d hours" % CLI_HOURS)

    def ask(side):
        last = seen.get(side, {}).get("restarted_at", 0)
        hold = "it was restarted less than %d hours ago" % RESTART_HOURS if now - last < RESTART_HOURS * 3600 else None
        return remote(machines[side]["ssh"], "keep-current", timeout=1100, payload={
            "cli": newest_cli, "min_idle": min_idle, "hold": hold, "report_only": dry_run})

    with ThreadPoolExecutor(max_workers=len(machines)) as pool:
        asked = {side: pool.submit(ask, side) for side in machines}
    for side, future in asked.items():
        label = machines[side]["label"]
        try:
            found = future.result()
        except Offline as error:
            notes.append("the %s's Claude versions wait until it answers (%s)" % (label, error))
            continue
        except Exception as error:
            attention.append("couldn't keep the %s's Claude current: %s" % (label, error))
            continue
        clocks = seen.setdefault(side, {})
        cli_result(label, found["cli"], newest_cli, clocks, now, lines, attention)
        if found["app"]:
            app_result(label, found["app"], newest_app if side != "pc" else None, clocks, now,
                       lines, attention, notes)
    return lines, attention, notes


def cli_result(label, copies, newest, clocks, now, lines, attention):
    if not copies:
        attention.append("the %s has no Claude Code" % label)
        return
    for copy in copies:
        if copy["before"] != copy["after"]:
            lines.append("%s: Claude Code went from %s to %s" % (label, copy["before"], copy["after"]))
    late = [copy for copy in copies if copy["after"] is None or behind(copy["after"], newest)]
    if overdue(clocks, "cli_since", late, CLI_HOURS, now):
        attention.append("the %s's Claude Code is on %s and %s has been out for over %d hours: %s" % (
            label, late[0]["after"], newest, CLI_HOURS, late[0]["why"] or "the update changed nothing"))
    print("@versions %s: Claude Code %s, newest %s" % (
        label, ", ".join(str(copy["after"]) for copy in copies), newest))


def app_result(label, app, newest, clocks, now, lines, attention, notes):
    if app["before"] != app["after"]:
        lines.append("%s: the Claude app went from %s to %s" % (label, app["before"], app["after"]))
    if app["restarted"]:
        clocks["restarted_at"] = now
        lines.append("%s: restarted the Claude app" % label)
    elif app["restarted"] is False:
        attention.append("the %s's Claude app was closed to update it and didn't reopen" % label)
    reasons = app["reasons"] or (["version %s is out" % newest] if behind(app["after"], newest) else [])
    if app["reasons"] and app["why"]:
        notes.append("the %s's Claude app needs a restart (%s) and waits: %s" % (
            label, "; ".join(app["reasons"]), app["why"]))
    if overdue(clocks, "app_since", reasons, APP_HOURS, now):
        attention.append("the %s's Claude app has needed an update or a restart for over %d hours (%s): %s" % (
            label, APP_HOURS, "; ".join(reasons), app["why"] or "nothing is holding it"))
    print("@versions %s: Claude app %s, %s, %s" % (
        label, app["after"], "open" if app["open"] else "closed", "; ".join(reasons) or "current"))
