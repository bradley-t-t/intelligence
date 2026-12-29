"""Keeps one machine's Claude Code and Claude app on the newest version, restarting the app when it has to."""

import os
import plistlib
import re
import subprocess
import time
from urllib.parse import unquote, urlparse

from ClaudeProbeMachineService import HOME, MAC_APP, WINDOWS, app_started, mac_processes, powershell, read_json
from ClaudeProbeRestartService import quiet, start_app, stop_app

MAC_BUNDLE = "/Applications/Claude.app"
MAC_STAGED = os.path.join(HOME, "Library", "Caches", "com.anthropic.claudefordesktop.ShipIt", "ShipItState.plist")
# An app opened from inside a remote login keeps that login's short-lived tokens until it is restarted.
BORROWED = ("GH_TOKEN", "GITHUB_TOKEN", "SSH_CONNECTION")
SHELL_FILES = (".zshenv", ".zprofile", ".zshrc")


def numbers(version):
    return tuple(int(part) for part in re.findall(r"\d+", version or ""))


def behind(version, newest):
    """Whether version is older than newest, comparing only the parts both have."""
    mine, theirs = numbers(version), numbers(newest)
    size = min(len(mine), len(theirs))
    return bool(size) and mine[:size] < theirs[:size]


def output(command, timeout):
    """(exit code, printed text) of a command, with a failure to run it as text."""
    try:
        done = subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=timeout,
                              stdin=subprocess.DEVNULL)
        return done.returncode, (done.stdout + done.stderr).strip()
    except (OSError, subprocess.SubprocessError) as error:
        return 1, str(error)


def cli_copies():
    """Every separate copy of Claude Code here; links to one copy count once."""
    if WINDOWS:
        places = [os.path.join(HOME, ".local", "bin", "claude.exe")]
    else:
        places = [os.path.join(HOME, ".local", "bin", "claude"), "/opt/homebrew/bin/claude", "/usr/local/bin/claude"]
    found = {}
    for place in places:
        if os.path.exists(place):
            found.setdefault(os.path.realpath(place), place)
    return list(found.values())


def cli_version(path):
    found = re.match(r"\d+(\.\d+)+", output([path, "--version"], 60)[1])
    return found.group(0) if found else None


def update_cli(newest, report_only):
    copies = []
    for path in cli_copies():
        before = after = cli_version(path)
        why = None
        if behind(before, newest) and not report_only:
            code, said = output([path, "update"], 420)
            after = cli_version(path)
            if behind(after, newest):
                why = (said.splitlines() or ["exit %d" % code])[-1][:200]
        copies.append({"path": path, "before": before, "after": after, "why": why})
    return copies


def bundle_version(bundle):
    try:
        with open(os.path.join(bundle, "Contents", "Info.plist"), "rb") as handle:
            return plistlib.load(handle).get("CFBundleShortVersionString")
    except (OSError, ValueError, plistlib.InvalidFileException):
        return None


def app_versions():
    """(installed, waiting): the app's version, and a newer one it could move to now, if any."""
    if WINDOWS:
        installed = powershell("(Get-AppxPackage Claude | Select-Object -First 1).Version").strip() or None
        listed = output(["winget", "show", "--id", "Anthropic.Claude", "--exact", "--accept-source-agreements",
                         "--disable-interactivity"], 120)[1]
        found = re.search(r"^Version:\s*(\S+)", listed, re.M)
        newest = found.group(1) if found else None
        return installed, newest if behind(installed, newest) else None
    installed = bundle_version(MAC_BUNDLE)
    # The updater names this file .plist and writes JSON in it.
    staged = (read_json(MAC_STAGED, {}) or {}).get("updateBundleURL") or ""
    waiting = bundle_version(unquote(urlparse(staged).path)) if staged else None
    return installed, waiting if behind(installed, waiting) else None


def stale_reasons(started):
    """Why the open app is holding something old, on a Mac."""
    if WINDOWS or started is None:
        return []
    reasons = []
    pids = [str(pid) for pid, _, _, command in mac_processes() if command.endswith(MAC_APP)]
    held = output(["ps", "-Eww", "-o", "command=", "-p", ",".join(pids)], 20)[1] if pids else ""
    if re.search(r"(?:^|\s)(?:%s)=" % "|".join(BORROWED), held):
        reasons.append("it was opened with a borrowed sign-in")
    for name in SHELL_FILES:
        path = os.path.join(HOME, name)
        if os.path.exists(path) and os.path.getmtime(path) > started:
            reasons.append("%s changed after it opened" % name)
    return reasons


def install_app():
    """Installs the PC app's newest version. Its background service holds the old one open, so that stops first."""
    powershell("Stop-Service CoworkVMService -Force -ErrorAction SilentlyContinue")
    code, said = output(["winget", "upgrade", "--id", "Anthropic.Claude", "--exact", "--silent",
                         "--accept-package-agreements", "--accept-source-agreements", "--disable-interactivity"], 480)
    powershell("Start-Service CoworkVMService -ErrorAction SilentlyContinue")
    return None if code == 0 else (said.splitlines() or ["exit %d" % code])[-1][:200]


def update_app(min_idle, hold, report_only):
    """Moves the app to a waiting version and clears anything old it holds. An open app is restarted
    only when nobody would notice; a closed Mac app takes its waiting version when it next opens."""
    installed, waiting = app_versions()
    if installed is None:
        return None
    started = app_started()
    reasons = (["version %s is waiting" % waiting] if waiting else []) + stale_reasons(started)
    result = {"before": installed, "after": installed, "open": started is not None, "reasons": reasons,
              "restarted": None, "why": None}
    if not reasons or report_only or (started is None and not WINDOWS):
        return result
    if started is not None:
        result["why"] = hold or quiet(min_idle)
        if result["why"]:
            return result
        if not stop_app():
            result["why"] = "the app didn't close"
            return result
    if WINDOWS:
        result["why"] = install_app()
    elif waiting:
        wait_for_install(waiting)
    if started is not None:
        result["restarted"] = start_app()
    result["after"], still = app_versions()
    result["reasons"] = (["version %s is waiting" % still] if still else []) + stale_reasons(app_started())
    return result


def wait_for_install(waiting):
    """Waits for the Mac's updater, which swaps the app in once it has closed."""
    for _ in range(120):
        installed = bundle_version(MAC_BUNDLE)
        if installed and not behind(installed, waiting):  # no version at all means the swap is halfway
            return
        time.sleep(1)


def keep_current(payload):
    report_only = bool(payload.get("report_only"))
    return {"cli": update_cli(payload.get("cli"), report_only),
            "app": update_app(payload.get("min_idle", 60), payload.get("hold"), report_only)}
