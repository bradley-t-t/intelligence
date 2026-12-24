"""Checks the installed Claude sync files and the skip list against their copies on main."""

import os
import subprocess

from ClaudeSyncRemoteService import PROBE_MODULES
from ClaudeSyncStateService import BASE

# The skip list and this code are trusted only as they are on main, fetched into the routine's own
# bare repo with fresh config, so nothing else on the Pi can point the check somewhere else.
MAIN_URL = "https://github.com/bradley-t-t/intelligence.git"
MAIN_REF = "refs/claude-sync/main"
MAIN_GIT = os.path.join(BASE, "main.git")
SKIP_ON_MAIN = "error-reporting/constants/claude/skip.txt"
MAIN_CONFIG = ("[core]\n\trepositoryformatversion = 0\n\tbare = true\n\thooksPath = /dev/null\n"
               "[credential \"https://github.com\"]\n\thelper = !gh auth git-credential\n")
# The modules claude_sync.py imports. These and PROBE_MODULES are installed beside it under their own names.
SYNC_MODULES = ("ClaudeSyncStateService", "ClaudeSyncRemoteService", "ClaudeSyncAppService", "ClaudeSyncMainService",
                "ClaudeSyncSkipService", "ClaudeSyncSourceService", "ClaudeSyncEditService", "ClaudeSyncSkillListService",
                "ClaudeSyncSetupService", "ClaudeSyncVersionService", "ClaudeSyncSkillsDoorService",
                "ClaudeSyncSkillsCopyService", "ClaudeSyncAccountService", "ClaudeSyncRunService")
# Each file checked against main, and where it is installed. The runner is checked too,
# since it sets the environment the routine runs in.
CHECKED_FILES = (("skip.txt", SKIP_ON_MAIN, os.path.join(BASE, "skip.txt")),
                 ("skills-reader.txt", "error-reporting/constants/claude/skills-reader.txt",
                  os.path.join(BASE, "skills-reader.txt")),
                 ("claude_sync.py", "error-reporting/services/claude/ClaudeSyncService.py",
                  os.path.join(BASE, "claude_sync.py")),
                 ("skill_list.py", "error-reporting/services/claude/SkillListService.py",
                  os.path.join(BASE, "skill_list.py")),
                 ("probe.py", "error-reporting/services/claude/ClaudeProbeService.py",
                  os.path.join(BASE, "probe.py")),
                 ("claude-sync-run.sh", "error-reporting/services/claude/claude-sync-run.sh",
                  os.path.expanduser("~/bin/claude-sync-run.sh"))) + tuple(
    (name + ".py", "error-reporting/services/claude/" + name + ".py", os.path.join(BASE, name + ".py"))
    for name in SYNC_MODULES + PROBE_MODULES)
# Runs in a row the skip-list hold may stop apply before it is a finding, not a note: a list that
# changes every run means apply never runs and nothing is copied.
SKIP_HOLD_CAP = 3


def git_main(*args, timeout=30):
    # git's environment is built from nothing: a GIT_* variable (GIT_CONFIG_COUNT and its
    # keys included) set by an edited runner or crontab can't reach the check.
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.path.expanduser("~"),
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"}
    pinned = ["-c", "core.hooksPath=" + os.devnull, "-c", "credential.helper=",
              "-c", "credential.https://github.com.helper=!gh auth git-credential",
              "-c", "protocol.allow=never", "-c", "protocol.https.allow=always"]
    return subprocess.run(["git", "--git-dir", MAIN_GIT] + pinned + list(args),
                          capture_output=True, timeout=timeout, env=env)


def fetch_main():
    """Fetches main into the routine's own ref. Returns None, or why it couldn't."""
    try:
        if not os.path.isdir(MAIN_GIT):
            made = git_main("init", "--quiet", "--bare")
            if made.returncode != 0:
                return "couldn't make %s" % MAIN_GIT
        with open(os.path.join(MAIN_GIT, "config"), "w") as handle:
            handle.write(MAIN_CONFIG)
        done = git_main("fetch", "--quiet", "--no-tags", MAIN_URL, "+refs/heads/main:" + MAIN_REF, timeout=120)
    except (OSError, subprocess.SubprocessError) as error:
        return str(error)[:200]
    if done.returncode != 0:
        return (done.stderr.decode("utf-8", "replace").strip().splitlines() or ["git fetch failed"])[-1][:200]
    return None


def on_main(repo_path):
    """One claude-sync file's bytes on main, or None when main has no such file."""
    shown = git_main("show", MAIN_REF + ":" + repo_path)
    return shown.stdout if shown.returncode == 0 else None


def install_now():
    """Runs routine-install.sh with a fresh fetch of main, the one way a tracked file reaches the Pi."""
    script = os.path.expanduser("~/bin/routine-install.sh")
    try:
        subprocess.run([script, "install", "--now"], env=dict(os.environ, ROUTINE_INSTALL_FETCH_EVERY="0"),
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180)
    except (OSError, subprocess.SubprocessError):
        pass


def installed_differs():
    """The installed claude-sync files that aren't the copy on main."""
    out = []
    for name, repo_path, path in CHECKED_FILES:
        try:
            with open(path, "rb") as handle:
                mine = handle.read()
        except OSError:
            mine = None
        if mine is None or on_main(repo_path) != mine:
            out.append(name)
    return out


def skip_change_seen(state, mode, notes, refused, held_by):
    """Holds apply back for one run when skip.txt on main changed, as a note that clears itself;
    SKIP_HOLD_CAP holds in a row make it a finding. The first run only records the list."""
    blob = git_main("rev-parse", MAIN_REF + ":" + SKIP_ON_MAIN).stdout.decode().strip()
    seen = state.setdefault("setup", {})
    last = seen.get("skip_blob")
    if not blob:
        return mode
    if blob == last:
        seen["skip_holds"] = 0
        return mode
    seen["skip_blob"] = blob
    if last is None and mode != "apply":
        return mode
    commit = git_main("log", "-1", "--format=%h", MAIN_REF, "--", SKIP_ON_MAIN).stdout.decode().strip()
    counts = git_main("diff", "--numstat", last, blob).stdout.decode().split() if last else []
    added, removed = (counts[0], counts[1]) if len(counts) >= 2 else ("all", "0")
    held = seen.get("skip_holds", 0) + 1
    seen["skip_holds"] = held
    said = "skip list changed on main: %s: %s lines added, %s removed, so this run only reports" % (
        commit or "?", added, removed)
    if held >= SKIP_HOLD_CAP:
        refused.append("the skip list on main has changed %d runs running, so the setup has copied "
                       "nothing in that time: %s" % (held, said))
    else:
        notes.append(said)
        held_by.append(commit or "?")
    return "report"
