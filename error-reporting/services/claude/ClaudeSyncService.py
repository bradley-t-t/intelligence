#!/usr/bin/env python3
"""Keeps the Mac mini's and PC's connectors, tool switches and plugins the same, checks hooks and logins,
and sends the PC a test prompt. Args: --dry-run, show. The last printed line is the verdict."""

import base64
import difflib
import fnmatch
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import skill_list

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE, "config.json")
STATE_PATH = os.path.join(BASE, "state.json")
PROBE_PATH = os.path.join(BASE, "probe.py")
SKIP_PATH = os.path.join(BASE, "skip.txt")
# The skip list and this code are trusted only as they are on main, fetched into the routine's own
# bare repo with fresh config, so nothing else on the Pi can point the check somewhere else.
MAIN_URL = "https://github.com/bradley-t-t/intelligence.git"
MAIN_REF = "refs/claude-sync/main"
MAIN_GIT = os.path.join(BASE, "main.git")
SKIP_ON_MAIN = "error-reporting/constants/claude/skip.txt"
MAIN_CONFIG = ("[core]\n\trepositoryformatversion = 0\n\tbare = true\n\thooksPath = /dev/null\n"
               "[credential \"https://github.com\"]\n\thelper = !gh auth git-credential\n")
# Each file checked against main, and where it is installed. The runner is checked too,
# since it sets the environment the routine runs in.
CHECKED_FILES = (("skip.txt", SKIP_ON_MAIN, os.path.join(BASE, "skip.txt")),
                 ("claude_sync.py", "error-reporting/services/claude/ClaudeSyncService.py",
                  os.path.join(BASE, "claude_sync.py")),
                 ("skill_list.py", "error-reporting/services/claude/SkillListService.py",
                  os.path.join(BASE, "skill_list.py")),
                 ("probe.py", "error-reporting/services/claude/ClaudeProbeService.py",
                  os.path.join(BASE, "probe.py")),
                 ("claude-sync-run.sh", "error-reporting/services/claude/claude-sync-run.sh",
                  os.path.expanduser("~/bin/claude-sync-run.sh")))
# The last good copy of the Mac mini's setup: its list and its files. An unreachable Mac mini is
# never a Mac mini that deleted everything.
SOURCE_DIR = os.path.join(BASE, "source")
# The Mac mini copy each machine last agreed on, by hash, so a later difference can be read three ways.
AGREED_DIR = os.path.join(SOURCE_DIR, "agreed")
SKIP_CAP = 15
# At most this many CLAUDE.md headings may be kept as one machine's own with an "own" line.
OWN_CAP = 12
# The memory notes, relative to the Mac mini's home; copied to ~/.claude/memory-notes/ on the other machines,
# whose CLAUDE.md imports their index. A note gone from the Mac mini is archived there. On the Mac mini
# ~/.claude/memory-notes is a link to this folder, so its CLAUDE.md holds the same section.
MAC_NOTES = ".claude/projects/-Users-trentbtaylor-mini/memory"
NOTES_REL = "memory-notes/"
NOTES_HEADING = "Memory Notes"
NOTES_SECTION = ("# " + NOTES_HEADING + "\n\n"
                 "- The owner's memory notes. The Mac mini keeps them, and the Claude sync copies them every hour to "
                 "~/.claude/memory-notes/ on every other machine. Their rules hold on all of them: read a note before "
                 "work it touches. The index below names each note by its file in that folder.\n"
                 "- Edit them only on the Mac mini (`ssh trenton-mini`, the same folder), never in another machine's "
                 "copy: the next sync brings the change everywhere.\n\n"
                 "@~/.claude/memory-notes/MEMORY.md")
REMOVE_CAP = 10
# Hours a remove line may have nothing left to remove on every machine it names before each run
# asks for it to be cut, so a thing that comes back within a day keeps its line.
SPENT_HOURS = 24
# Runs in a row the skip-list hold may stop apply before it is a finding, not a note: a list that
# changes every run means apply never runs and nothing is copied.
SKIP_HOLD_CAP = 3
# A remove line names exactly one thing, with no wildcard anywhere: one file in one of
# the folders the sync carries, or one hook entry as hook:<event>:<matcher>:<script>. "pi:" or "pi,pc:" may come first.
REMOVE_FILES = re.compile(r"^(?:(?:mac|mini|pi|pc)(?:,(?:mac|mini|pi|pc))*:)?(?:skills|hooks|output-styles|commands|agents)/(?:[^*?\[\]/]+/)*[^*?\[\]/]+$")
REMOVE_HOOK = re.compile(r"^(?:(?:mac|mini|pi|pc)(?:,(?:mac|mini|pi|pc))*:)?hook:[^*?\[\]:]+:[^*?\[\]:]*:[^*?\[\]:/]+$")
LIST_LINES = 40
MACHINE_PREFIX = re.compile(r"^((?:mac|mini|pi|pc)(?:,(?:mac|mini|pi|pc))*):(.*)$")
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", "-o", "ServerAliveInterval=15"]

DEFAULTS = {
    "machines": {
        "mac": {"label": "MacBook", "ssh": "trenton-mac"},
        "mini": {"label": "Mac mini", "ssh": "trenton-mini"},
        "pc": {"label": "PC", "ssh": "trentons-desktop"},
        # The Pi runs this, so its own ~/.claude is read without ssh.
        "pi": {"label": "Pi", "ssh": None},
    },
    "restart_idle_minutes": 60,
    "prompt_test": True,
    "prompt_failures_before_attention": 3,
}

SIDES = ("mini", "pc")
# The setup pass copies the Mac mini's ~/.claude to these. The Pi has no Claude app, so it is not in
# SIDES, where every app category would read it as "no file". The MacBook is often closed, so it is not in
# SIDES either: nothing waits on it, and it is brought up to date on the first run that finds it awake.
SETUP_SIDES = ("pi", "pc", "mac")
# The Finish Loop hook's settings lines. Raised when missing anywhere: a line lost on the Mac mini would
# otherwise be copied out as the truth.
REQUIRED_HOOKS = ("hook:Stop::finish-loop.py", "hook:SessionStart::finish-loop.py",
                  "hook:PreToolUse:mcp__ccd_turn__wrap_up:finish-loop.py",
                  "hook:MessageDisplay::finish-loop.py", "hook:UserPromptSubmit::finish-loop.py")
CATEGORIES = ("servers", "toggles", "plugins")
# The app reads these when it starts and can write its own copy back while it runs.
APP_MANAGED = ("servers", "toggles")
NAMES = {"servers": "connector", "toggles": "tool switch", "plugins": "plugin"}

# Connectors only a Mac mini has, beyond the extensions whose manifests say so.
MAC_ONLY = {"Claude Code iOS Simulator"}
# Connectors a person turns on in the app's settings. A difference is mentioned, never changed.
SWITCHES = {"computer-use": "Computer use"}

TEST_PROMPT = "Reply with just the word ok"


def load(path, default):
    try:
        with open(path) as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def save_state(state):
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w") as handle:
        json.dump(state, handle, indent=2, sort_keys=True)
    os.replace(tmp, STATE_PATH)


def config():
    merged = json.loads(json.dumps(DEFAULTS))
    user = load(CONFIG_PATH, {})
    for key, value in user.items():
        if key == "machines":
            for side, entry in value.items():
                merged["machines"].setdefault(side, {}).update(entry)
        else:
            merged[key] = value
    return merged


class Offline(Exception):
    pass


def remote(host, *args, timeout=180, payload=None):
    """Runs probe.py on a machine (host None means here, no ssh) and returns its JSON output.
    A payload too big for cmd.exe's 8191-character limit goes into the probe's source instead."""
    with open(PROBE_PATH) as handle:
        source = handle.read()
    if payload is not None:
        encoded = base64.b64encode(json.dumps(payload).encode()).decode()
        source = "SETUP_PAYLOAD = %r\n" % encoded + source
    command = ["python3", "-"] + list(args) if host is None else SSH + [host, "python3 - " + " ".join(args)]
    try:
        result = subprocess.run(command, input=source, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise Offline("no answer in %ds" % timeout)
    if result.returncode == 255:
        raise Offline((result.stderr or "ssh failed").strip().splitlines()[-1][:200])
    for line in result.stdout.splitlines():
        if line.startswith("@claude-sync "):
            return json.loads(line[len("@claude-sync "):])
    raise RuntimeError(("the probe printed nothing (exit %d): %s" % (
        result.returncode, (result.stderr or result.stdout).strip()[-300:])).strip())


def items(category, picture):
    """One machine's share of a category as name -> value, so any two compare as plain dicts."""
    data = picture.get(category)
    if data is None:
        return None
    if category == "servers":
        return {name: json.dumps(spec, sort_keys=True) for name, spec in data.items()}
    if category == "plugins":
        return {name: "on" for name in data}
    return {"%s\t%s" % (owner, entry): "off" for owner, entries in data.items() for entry in entries}


def merge(base, mac, pc):
    """The three-way merge: whichever side moved away from base wins, and the Mac mini when both did."""
    final = {}
    for name in sorted(set(base) | set(mac) | set(pc)):
        was, m, p = base.get(name), mac.get(name), pc.get(name)
        if m == p or p == was:
            value = m
        elif m == was:
            value = p
        else:
            value = m
        if value is not None:
            final[name] = value
    return final


def portable(spec_json, to_os):
    """Whether a connector's definition can run on the other machine: it names no path of its own OS."""
    values = []

    def walk(node):
        if isinstance(node, dict):
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
        elif isinstance(node, str):
            values.append(node)

    walk(json.loads(spec_json))
    for value in values:
        if to_os == "win32" and (value.startswith("/") or value.startswith("~")):
            return False
        if to_os != "win32" and (re.match(r"^[A-Za-z]:[\\/]", value) or "\\" in value or
                                 re.search(r"\.(exe|cmd|bat|ps1)$", value, re.I)):
            return False
    return True


def payload_for(category, current, final):
    """What one machine needs written to match final, in probe.py's apply format."""
    to_set = {n: v for n, v in final.items() if current.get(n) != v}
    to_remove = sorted(n for n in current if n not in final)
    if not to_set and not to_remove:
        return None
    if category == "servers":
        return {"set": {n: json.loads(v) for n, v in to_set.items()}, "remove": to_remove}
    if category == "plugins":
        return {"set": {n: True for n in to_set}, "remove": to_remove}
    owners = {}
    for key in set(final) | set(current):
        owners.setdefault(key.split("\t", 1)[0], [])
    for key in final:
        owner, entry = key.split("\t", 1)
        owners[owner].append(entry)
    touched = {key.split("\t", 1)[0] for key in list(to_set) + to_remove}
    return {"set": {owner: sorted(owners[owner]) for owner in sorted(touched)}}


def describe(category, names):
    shown = [n.split("\t", 1)[1] if category == "toggles" else n for n in sorted(names)]
    return ", ".join(shown)


def platform_only(pictures):
    """Connector names one machine's sessions can have that the other's never will."""
    out = set(MAC_ONLY) | set(SWITCHES)
    for side, other in (("mini", "pc"), ("pc", "mini")):
        other_os = pictures[other]["os"]
        for ext in pictures[side].get("extensions") or []:
            platforms = ext.get("platforms")
            if platforms and other_os not in platforms:
                out.add(ext["name"])
        out |= set((pictures[side].get("servers") or {}).keys())
    return out


def compare_connectors(pictures, labels):
    """What sessions get on each machine, from the app logs. Returns (attention, notes)."""
    attention, notes = [], []
    lists = {side: pictures[side].get("connectors") for side in SIDES}
    for side in SIDES:
        account = (lists[side] or {}).get("account") or {}
        # None after some means this machine's app lost the account's connectors, so its sessions
        # go without them; None with none ever seen is an account with none.
        if account.get("count") == 0 and account.get("most"):
            attention.append(
                "the %s's Claude app has handed its sessions none of your account's %d connectors since %s: "
                "sign in to Claude there again and reopen it" % (labels[side], account["most"], account["when"]))
    # Newer app builds log only how many connectors a session got, not their names, so the
    # names are compared only where both logs still list them.
    if not all(lists[side] and lists[side].get("names") is not None for side in SIDES):
        notes.append("no session connector names in one app's log, so only the account's connector counts were read")
        return attention, notes
    names = {side: set(lists[side]["names"]) for side in SIDES}
    for switch, label in SWITCHES.items():
        for side, other in (("mini", "pc"), ("pc", "mini")):
            if switch in names[side] and switch not in names[other]:
                notes.append("%s is switched off on the %s (a setting only you change)" % (label, labels[other]))
    skip = platform_only(pictures)
    for side, other in (("mini", "pc"), ("pc", "mini")):
        missing = names[side] - names[other] - skip
        if not missing:
            continue
        lead, lag = lists[side].get("at") or 0, lists[other].get("at") or 0
        what = "the %s's sessions don't get %s, which the %s's do" % (labels[other], ", ".join(sorted(missing)), labels[side])
        if lag >= lead:
            attention.append(what)
        else:
            notes.append(what + " (the %s hasn't opened a session since)" % labels[other])
    return attention, notes


def follower_plugins(host, label, have, final, source_picture, dry_run):
    """Gives a machine outside the merge the merged plugins. A plugin only that machine has is kept and
    said, like a file only one machine has, since work there may need it. Returns (lines, attention)."""
    lines, attention = [], []
    missing, extra = sorted(set(final) - have), sorted(have - set(final))
    if extra:
        lines.append("%s: keeps plugin %s, which the Mac mini and the PC don't have" % (label, ", ".join(extra)))
    if not missing:
        return lines, attention
    if dry_run:
        lines.append("would: %s: set plugin %s" % (label, ", ".join(missing)))
        return lines, attention
    wanted = {n.split("@", 1)[1] for n in missing if "@" in n}
    known = {k: v for k, v in (source_picture.get("marketplaces") or {}).items() if k in wanted}
    payload = {"plugins": {"set": {n: True for n in missing}, "remove": [], "marketplaces": known}}
    try:
        outcome = remote(host, "apply", base64.b64encode(json.dumps(payload).encode()).decode())
    except Exception as error:
        return lines, ["couldn't give the %s plugin %s: %s" % (label, ", ".join(missing), error)]
    if set(missing) <= set(outcome.get("plugins") or []):
        lines.append("%s: set plugin %s" % (label, ", ".join(missing)))
    else:
        attention.append("the %s still lacks plugin %s after it was written" % (label, ", ".join(missing)))
    return lines, attention


def all_followers(machines, final, source_picture, dry_run):
    """The merged plugins on the Pi, and on the MacBook when it is awake."""
    lines, attention = [], []
    settings = load(os.path.join(os.path.expanduser("~"), ".claude", "settings.json"), None)
    if isinstance(settings, dict):
        have = {n for n, on in (settings.get("enabledPlugins") or {}).items() if on is True}
        lines, attention = follower_plugins(None, "Pi", have, final, source_picture, dry_run)
    else:
        attention.append("couldn't read the Pi's settings.json, so its plugins aren't compared")
    host, label = machines["mac"]["ssh"], machines["mac"]["label"]
    try:
        have = set(items("plugins", remote(host, "probe")) or {})
    except Offline:
        return lines, attention
    except Exception as error:
        return lines, attention + ["couldn't read the %s: %s" % (label, error)]
    more_lines, more_attention = follower_plugins(host, label, have, final, source_picture, dry_run)
    return lines + more_lines, attention + more_attention


def hook_problems(pictures, labels):
    """Hook repairs to apply per machine, and the problems no repair covers."""
    fixes, attention = {}, []
    for side, picture in pictures.items():
        for hook in picture.get("hooks") or []:
            repairs = hook.get("fixes") or {}
            for target in hook["missing"]:
                if target in repairs:
                    written, new = repairs[target]
                    fixes.setdefault(side, {})[written] = new
                elif target.startswith("program:"):
                    attention.append("the %s's %s hook needs %s, which isn't installed" % (
                        labels[side], hook["event"], target[8:]))
                else:
                    attention.append("the %s's %s hook runs %s, which isn't there" % (
                        labels[side], hook["event"], target))
            for broken in hook.get("broken") or []:
                attention.append("the %s's %s hook script doesn't parse: %s" % (labels[side], hook["event"], broken))
    return fixes, attention


def login_action(picture):
    """What to do about one machine's stored Claude login: "ok", "file" or "sign-in". A blanked
    login is replaced with the long-lived token from ~/.claude/config/machine.env; the Mac mini uses the keychain."""
    login = picture.get("login")
    if not login or login.get("keychain") or login.get("stored_ok"):
        return "ok"
    return "file" if login.get("has_token") else "sign-in"


def prompt_test(host):
    """Sends the PC a one-word prompt the way the app does; returns (ok, detail). A hook whose
    script is missing blocks it."""
    command = ('cd /d %%USERPROFILE%% && claude -p --no-session-persistence --model haiku "%s"'
               % TEST_PROMPT)
    try:
        result = subprocess.run(SSH + [host, command], capture_output=True, text=True, timeout=300)
    except subprocess.TimeoutExpired:
        return None, "no answer in 300s"
    text = "\n".join(line for line in (result.stdout + "\n" + result.stderr).splitlines()
                     if line.strip() and "SEP-2352" not in line)
    if re.search(r"blocked by hook", text, re.I):
        reason = [line for line in text.splitlines() if line.strip()][:3]
        return False, " / ".join(reason)[:400]
    if re.search(r"\bok\b", text, re.I) and result.returncode == 0:
        return True, ""
    return None, (text.strip().splitlines() or ["exit %d" % result.returncode])[-1][:300]


def read_skiplist(path):
    """Reads the skip list: (mode, skips, removals, shared sections, notes, reasons apply cannot
    run, own headings as side -> list), or None. Only "mode: apply" applies."""
    try:
        with open(path) as handle:
            raw = handle.read().splitlines()
    except OSError:
        return None
    mode, skip, remove, sections, notes, own = "report", [], [], [], [], {}
    modes, ended = 0, False
    for number, line in enumerate(raw, 1):
        line = re.split(r"\s+#", line, maxsplit=1)[0].strip()
        if not line or line.startswith("#"):
            continue
        if ended:
            notes.append("skip.txt line %d comes after the end line, so it was left out: %s" % (number, line[:80]))
        elif line == "end":
            ended = True
        elif line in ("mode: report", "mode: apply"):
            modes += 1
            mode = line[len("mode: "):]
        elif line.startswith("sections:"):
            sections = [name.strip() for name in line[len("sections:"):].split(";") if name.strip()]
        elif re.match(r"^own (mac|mini|pi|pc):", line):
            side, names = line[len("own "):].split(":", 1)
            own.setdefault(side, []).extend(name.strip() for name in names.split(";") if name.strip())
        elif re.match(r"^remove \S+$", line):
            pattern = line[len("remove "):]
            if REMOVE_FILES.match(pattern) or REMOVE_HOOK.match(pattern):
                remove.append(pattern)
            else:
                notes.append("skip.txt line %d removes more than named files or one hook, so it was left out: %s" % (
                    number, line[:80]))
        elif re.match(r"^\S+$", line) and not line.lower().startswith("mode"):
            skip.append(line)
        else:
            notes.append("skip.txt line %d isn't a mode, a remove line or a pattern, so it was left out: %s" % (
                number, line[:80]))
    # A file missing its last "end" line is never trusted.
    unsure = [why for why, bad in (("it has no skip lines", not skip), ("it has no mode line", not modes),
                                   ("it has %d mode lines, so which one counts is unclear" % modes, modes > 1),
                                   ("it doesn't end with the end line", not ended),
                                   ("it has %d remove lines, over the cap of %d" % (len(remove), REMOVE_CAP),
                                    len(remove) > REMOVE_CAP)) if bad]
    return mode, skip, remove, sections, notes, unsure, own


def unlisted_sections(headings, shared, own, labels):
    """The drift check: a CLAUDE.md section neither shared nor on an "own" line, or an own line naming a
    heading the machine no longer has, is raised every run until skip.txt or the machine is put right."""
    out = []
    # The own lines past OWN_CAP are raised too.
    count = sum(len(names) for names in own.values())
    if count > OWN_CAP:
        out.append("skip.txt has %d own CLAUDE.md headings, over the cap of %d: share a rule or drop one" % (
            count, OWN_CAP))
    # headings holds only the machines read this run.
    for side, have in sorted(headings.items()):
        label = labels[side]
        loose = [h for h in have if h not in shared and h not in own.get(side, [])]
        if loose:
            out.append("CLAUDE.md on the %s has %d section%s that %s neither shared nor on an own line in skip.txt, "
                       "so %s: %s" % (label, len(loose), "s" if len(loose) > 1 else "",
                                      "are" if len(loose) > 1 else "is",
                                      "no other machine follows them" if len(loose) > 1 else
                                      "no other machine follows it", "; ".join(h[:60] for h in loose)))
        spent = [h for h in own.get(side, []) if h not in have]
        if spent:
            out.append("skip.txt has own line%s for the %s naming a CLAUDE.md section it no longer has, so cut "
                       "%s: %s" % ("s" if len(spent) > 1 else "", label, "them" if len(spent) > 1 else "it",
                                   "; ".join(spent)))
    return out


def with_notes(source):
    """The Mac mini's listing as the Pi and the PC should match it: plus the section that imports the notes.
    A listing with no notes keeps every copy: a read gone wrong, not a Mac mini that deleted them."""
    out = dict(source)
    out["sections"] = dict(source.get("sections") or {})
    out["sections"][NOTES_HEADING] = {"sha": hashlib.sha256(NOTES_SECTION.encode("utf-8")).hexdigest(),
                                      "text": NOTES_SECTION}
    out["has_notes"] = any(rel.startswith(NOTES_REL) for rel in source.get("files") or {})
    return out


def with_skills(source, patterns, own):
    """(the listing plus the My Skills section one machine should hold, what is wrong with the Mac mini's skills).
    patterns leaves out the skills that machine doesn't get; own is name -> SKILL.md text of those only it has."""
    skills = {}
    for rel in source.get("files") or {}:
        found = skill_list.SKILL_FILE.match(rel)
        if found and not matches(rel, patterns):
            with open(source_file(rel), encoding="utf-8", errors="replace") as handle:
                skills[found.group(1)] = handle.read()
    wrong = skill_list.section(skills)[1]
    text = skill_list.section(dict(own, **skills))[0]
    out = dict(source)
    out["sections"] = dict(source.get("sections") or {})
    out["sections"][skill_list.HEADING] = {"sha": hashlib.sha256(text.encode("utf-8")).hexdigest(), "text": text}
    return out, wrong


def own_skills(host, source, target):
    """The SKILL.md text of each skill only this machine has, by name."""
    rels = [rel for rel in target.get("files") or {}
            if skill_list.SKILL_FILE.match(rel) and rel not in (source.get("files") or {})]
    packed = remote(host, "setup-pack", payload={"paths": rels}) if rels else {}
    return {skill_list.SKILL_FILE.match(rel).group(1): base64.b64decode(data).decode("utf-8", "replace")
            for rel, data in packed.items()}


def write_mini_skills(host, source, shared, apply_on):
    """Puts the My Skills section in the Mac mini's own CLAUDE.md. Returns (lines to print, attention)."""
    listed, wrong = with_skills(source, [], {})
    section = listed["sections"][skill_list.HEADING]
    if (source["sections"].get(skill_list.HEADING) or {}).get("sha") == section["sha"]:
        return [], wrong
    if not apply_on:
        return ["@setup note: the Mac mini's My Skills list is behind its skills"], wrong
    if source["at"] - ((source.get("mtimes") or {}).get("CLAUDE.md") or 0) < QUIET_SECONDS:
        return ["@setup note: the Mac mini's My Skills list waits, because its CLAUDE.md was just changed"], wrong
    done = remote(host, "setup-apply", payload={"sections": {skill_list.HEADING: section["text"]},
                                                "shared": sorted(shared | {skill_list.HEADING})})
    if skill_list.HEADING not in done["sections"]:
        why = done["guard"] + ["%s: %s" % (name, said) for name, said in done["refused"]]
        return [], wrong + ["the Mac mini's My Skills list wasn't written: %s" % ("; ".join(why) or "no reason given")]
    return ["@setup Mac mini: wrote its My Skills list"], wrong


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


def for_machine(patterns, side):
    """The patterns that apply to one machine, with any machine prefix taken off."""
    out = []
    for pattern in patterns:
        found = MACHINE_PREFIX.match(pattern)
        if not found:
            out.append(pattern)
        elif side in found.group(1).split(","):
            out.append(found.group(2))
    return out


def matches(name, patterns):
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns)


def removal(name, patterns):
    """Whether a remove line names this file or hook. A remove line is a literal name, so
    it matches only itself and can never take in a folder."""
    return name in patterns


def source_file(rel):
    return os.path.join(SOURCE_DIR, "files", *rel.split("/"))


def write_by_rename(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "wb") as handle:
        handle.write(data)
    os.replace(tmp, path)


def refresh_source(host, skip):
    """Lists the Mac mini and refreshes the Pi's copy of its files, in report mode too, so the first
    apply run works even with the Mac mini asleep."""
    listing = remote(host, "setup-list", payload={"skip": skip, "notes": MAC_NOTES})
    for rel in NEVER_COPIED:
        # A refetched cache would only drift here; dropping it also lets the sweep below delete
        # any copy an earlier run left.
        listing["files"].pop(rel, None)
    old = (load(os.path.join(SOURCE_DIR, "manifest.json"), None) or {}).get("files") or {}
    want = sorted(rel for rel, info in listing["files"].items()
                  if (old.get(rel) or {}).get("sha") != info["sha"] or not os.path.isfile(source_file(rel)))
    packed = remote(host, "setup-pack", payload={"paths": want, "notes": MAC_NOTES}, timeout=600) if want else {}
    for rel in want:
        if rel not in packed:  # gone between the list and the pack
            del listing["files"][rel]
            continue
        data = base64.b64decode(packed[rel])
        listing["files"][rel]["sha"] = hashlib.sha256(data).hexdigest()
        write_by_rename(source_file(rel), data)
    for rel in old:
        if rel not in listing["files"] and os.path.isfile(source_file(rel)):
            os.remove(source_file(rel))
    write_by_rename(os.path.join(SOURCE_DIR, "manifest.json"), json.dumps(listing, sort_keys=True).encode())
    return listing


SECTION = "CLAUDE.md#"
# /ship and /systems download SHIP.md or SYSTEMS.md and lessons.md fresh on every run, so those
# are caches, never synced. Each skill's SKILL.md still syncs.
NEVER_COPIED = ("skills/ship/SHIP.md", "skills/ship/lessons.md",
                "skills/systems/SYSTEMS.md", "skills/systems/lessons.md")


def units(listing, shared):
    """Everything compared on one machine, as name -> fingerprint. CLAUDE.md is compared
    by section, never as a whole file, and only the shared sections."""
    out = {rel: info["sha"] for rel, info in (listing.get("files") or {}).items()
           if rel not in NEVER_COPIED}
    out.update((SECTION + heading, info["sha"]) for heading, info in (listing.get("sections") or {}).items()
               if heading in shared)
    # A hook is its name (event, matcher, script), so it is missing or extra, never different.
    out.update((entry["name"], entry["name"]) for entry in listing.get("hooks") or [])
    return out


def setup_diff(source, target, patterns, shared):
    """(missing, different, extra) names between the Mac mini's list and one machine's.
    A CLAUDE.md section only the machine has is its own and never an extra."""
    mac = {k: v for k, v in units(source, shared).items() if not matches(k, patterns)}
    here = {k: v for k, v in units(target, shared).items() if not matches(k, patterns)}
    missing = sorted(set(mac) - set(here))
    different = sorted(k for k in set(mac) & set(here) if mac[k] != here[k])
    extra = sorted(k for k in set(here) - set(mac) if not k.startswith(SECTION))
    return missing, different, extra


# A Mac mini file changed more recently than this may be mid-edit, so it waits for a later run.
QUIET_SECONDS = 600


LESSONS = "lessons.md"


def fingerprints(listing):
    """A machine's files and CLAUDE.md sections as name -> hash, sections under SECTION."""
    out = {rel: info["sha"] for rel, info in (listing.get("files") or {}).items() if rel not in NEVER_COPIED}
    out.update((SECTION + heading, info["sha"]) for heading, info in (listing.get("sections") or {}).items())
    return out


def record_synced(synced, source, listing):
    """Keeps, per file and per CLAUDE.md section, the hash the machine and the Mac mini last agreed
    on. What neither has any more is dropped, so the record never outgrows the two lists."""
    mac, here = fingerprints(source), fingerprints(listing)
    for name in list(synced):
        if name not in mac and name not in here:
            del synced[name]
    for name, sha in mac.items():
        if here.get(name) == sha:
            synced[name] = sha
            keep_agreed(name, sha)


def keep_agreed(rel, sha):
    blob = os.path.join(AGREED_DIR, sha)
    if rel.startswith(SECTION) or os.path.isfile(blob):
        return
    try:
        with open(source_file(rel), "rb") as handle:
            data = handle.read()
    except OSError:
        return
    if hashlib.sha256(data).hexdigest() == sha:
        write_by_rename(blob, data)


def prune_agreed(state):
    """Drops every agreed copy no machine's record still names, so the folder never outgrows the record."""
    wanted = {sha for record in state.get("setup", {}).get("synced", {}).values() for sha in record.values()}
    for name in os.listdir(AGREED_DIR) if os.path.isdir(AGREED_DIR) else []:
        if name not in wanted:
            os.remove(os.path.join(AGREED_DIR, name))


def written_here(name, target, synced):
    """Whether a file or CLAUDE.md section on the machine changed since it last matched the Mac mini: an edit
    made there, which the Mac mini's copy never writes over. A lessons file counts even if never matched."""
    here = fingerprints(target)
    if name not in here or name in NEVER_COPIED:
        return False
    # All of a lessons file's lines were learned on the machine.
    if name.split("/")[-1] == LESSONS and not name.startswith(SECTION):
        return here[name] != synced.get(name)
    return name in synced and here[name] != synced[name]


def nothing_lost(here, mac, base=None):
    """Whether writing the Mac mini's copy over the machine's loses nothing written there: an older Mac mini copy
    put on the machine by hand, not an edit. With the copy both last agreed on, every line the machine
    added is in the Mac mini's and none it took out is; without it, the Mac mini's holds all of the machine's in order."""
    if base is not None:
        h, m, b = set(here.splitlines()), set(mac.splitlines()), set(base.splitlines())
        return h - b <= m and not (b - h) & m
    opcodes = difflib.SequenceMatcher(None, here.splitlines(True), mac.splitlines(True), autojunk=False).get_opcodes()
    return all(tag in ("equal", "insert") for tag, *_ in opcodes)


def superseded(host, source, target, diff, synced):
    """Names written_here would keep whose Mac mini copy loses nothing of the machine's, read off the machine."""
    files = source.get("files") or {}
    held = [rel for rel in sorted((set(diff[0]) | set(diff[1])) & set(files)) if written_here(rel, target, synced)]
    if not held:
        return set()
    packed = remote(host, "setup-pack", payload={"paths": held})
    out = set()
    for rel in held:
        try:
            with open(source_file(rel), "rb") as handle:
                mac = handle.read().decode("utf-8", "replace")
        except OSError:
            continue
        try:
            with open(os.path.join(AGREED_DIR, synced.get(rel) or "-"), "rb") as handle:
                base = handle.read().decode("utf-8", "replace")
        except OSError:
            base = None
        if rel in packed and nothing_lost(base64.b64decode(packed[rel]).decode("utf-8", "replace"), mac, base):
            out.add(rel)
    return out


def lift_lessons(host, mini_host, source, kept, synced):
    """Copies to the Mac mini each kept lessons file whose Mac mini copy is still the one both last agreed on:
    the machine's copy is then the only change, and a run there wrote it. Returns the names written, which
    the Pi's copy of the Mac mini's list now carries, so the next machine waits on them like any fresh edit."""
    files = source.get("files") or {}
    todo = [rel for rel in kept if not rel.startswith(SECTION) and rel.split("/")[-1] == LESSONS
            and rel in files and synced.get(rel) == files[rel]["sha"]]
    if not todo:
        return []
    packed = remote(host, "setup-pack", payload={"paths": todo})
    sending = {rel: base64.b64decode(packed[rel]) for rel in todo if rel in packed}
    if not sending:
        return []
    done = remote(mini_host, "setup-apply", timeout=600, payload={
        "files": {rel: {"b64": base64.b64encode(data).decode(), "mode": files[rel]["mode"]}
                  for rel, data in sending.items()},
        "archive": time.strftime("%Y%m%d")})
    lifted = []
    for rel in done.get("copied") or []:
        if rel not in sending:
            continue
        files[rel] = dict(files[rel], sha=hashlib.sha256(sending[rel]).hexdigest(), mtime=source["at"])
        write_by_rename(source_file(rel), sending[rel])
        lifted.append(rel)
    return lifted


def setup_payload(source, target, diff, removable, synced, replace=frozenset()):
    """What one machine needs written to match the Mac mini. Returns (payload, names waiting on a Mac mini
    mid-edit, [name, why] for names that can't be copied, names edited on the machine and kept).
    replace names machine copies the Mac mini's copy wholly contains, which are copied, never kept."""
    missing, different, extra = diff
    todo = set(missing) | set(different)
    files = source.get("files") or {}
    mtimes = source.get("mtimes") or {}
    payload = {"files": {}, "sections": {}, "hooks_add": [], "remove_files": [], "remove_hooks": [],
               "archive": time.strftime("%Y%m%d")}
    waiting, refused, kept = [], [], []

    def fresh(changed):
        return changed is not None and source["at"] - changed < QUIET_SECONDS

    for rel in sorted(todo & set(files)):
        if written_here(rel, target, synced) and rel not in replace:
            kept.append(rel)
            continue
        if fresh(files[rel]["mtime"]):
            waiting.append(rel)
            continue
        try:
            with open(source_file(rel), "rb") as handle:
                data = handle.read()
        except OSError:
            refused.append([rel, "the Pi has no copy of it"])
            continue
        payload["files"][rel] = {"b64": base64.b64encode(data).decode(), "mode": files[rel]["mode"]}
    for heading, info in (source.get("sections") or {}).items():
        if SECTION + heading in todo:
            if written_here(SECTION + heading, target, synced):
                kept.append(SECTION + heading)
            elif fresh(mtimes.get("CLAUDE.md")):
                waiting.append(SECTION + heading)
            else:
                payload["sections"][heading] = info["text"]
    have = set(target.get("files") or {}) | set(payload["files"])
    for entry in source.get("hooks") or []:
        name, rel = entry["name"], entry.get("rel")
        if name not in todo:
            continue
        if fresh(mtimes.get("settings.json")) or rel in waiting:
            waiting.append(name)
        elif not rel:
            refused.append([name, "its script isn't under ~/.claude, so it can't be copied"])
        elif rel not in have:
            refused.append([name, "its script %s isn't on that machine and isn't being copied" % rel])
        else:
            payload["hooks_add"].append(entry)
    for name in extra:
        # A note that never matched the Mac mini was written on this machine, not deleted from the Mac mini.
        if name.startswith(NOTES_REL) and name not in synced and not removal(name, removable):
            kept.append(name)
        elif removal(name, removable) or (name.startswith(NOTES_REL) and source.get("has_notes")):
            payload["remove_hooks" if name.startswith("hook:") else "remove_files"].append(name)
    return payload, waiting, refused, kept


def lost_hooks(listing, label):
    """One attention line when a machine's settings no longer hold every REQUIRED_HOOKS line. Reads
    hook_names, every hook in its settings.json, not the compared list, which skip lines have thinned."""
    have = set(listing.get("hook_names") or [entry["name"] for entry in listing.get("hooks") or []])
    lost = [name for name in REQUIRED_HOOKS if name not in have]
    if not lost:
        return []
    return ["the %s's settings.json has lost the Finish Loop hook line%s %s" % (
        label, "s" if len(lost) > 1 else "", ", ".join(name.split(":", 1)[1] for name in lost))]


def settings_drift(source, target, label):
    """One attention line naming each shared setting this machine holds differently from the Mac mini."""
    mini, here = source.get("shared_settings") or {}, target.get("shared_settings") or {}
    apart = sorted(key for key in mini if mini[key] != here.get(key))
    return ["settings.json on the %s differs from the Mac mini's in %s" % (label, ", ".join(apart))] if apart else []


def own_sections(text, shared):
    """A machine's own CLAUDE.md pieces in order: each line starting "# " opens one, and only the
    first piece with a shared heading is shared."""
    out, taken = [], set()
    for piece in re.split(r"(?m)^(?=# )", text):
        heading = piece.split("\n", 1)[0][2:].strip() if piece.startswith("# ") else None
        if heading in shared and heading not in taken:
            taken.add(heading)
            continue
        out.append(piece)
    return out


def age_text(seconds):
    hours, minutes = int(seconds // 3600), int(seconds % 3600 // 60)
    return "%dh %02dm" % (hours, minutes)


def setup_report(label, diff, removable):
    missing, different, extra = diff
    out = ["@setup %s missing=%d different=%d extra=%d" % (label, len(missing), len(different), len(extra))]
    rows = [("missing", n) for n in missing] + [("different", n) for n in different] + \
           [("extra", n + (" (on the removal list)" if removal(n, removable) or n.startswith(NOTES_REL) else ""))
            for n in extra]
    out += ["  %s %s" % row for row in rows[:LIST_LINES]]
    if len(rows) > LIST_LINES:
        out.append("  ... and %d more" % (len(rows) - LIST_LINES))
    return out


def setup_pass(machines, up, dry_run, state, held_by):
    """Compares each machine's skills, hooks, output styles, CLAUDE.md and settings with the Mac mini's. Returns
    (lines to print, attention); notes go out as @setup lines so the status line is unchanged."""
    # Raised in report mode too: only a landed change may change the skip list or this code.
    why = fetch_main()
    changed = [] if why else installed_differs()
    caught_up = []
    if changed:
        # routine-install.sh fetches main at most every few minutes, so a merge just before this run
        # leaves the Pi one landing behind the main fetched above. Installing from main now tells that
        # apart from a copy changed on the Pi: only what still differs afterwards is a finding.
        install_now()
        still = installed_differs()
        caught_up = [name for name in changed if name not in still]
        changed = still
    listing = read_skiplist(SKIP_PATH)
    if listing is None:
        # A missing list copies nothing, and says so, since every hourly run would otherwise end ok.
        return (["@setup note: no skip list at %s, so the setup wasn't compared" % SKIP_PATH],
                ["skip list missing on this machine"])
    mode, skip, remove, shared, skip_notes, unsure, own = listing
    shared = set(shared)
    refused = []
    if caught_up:
        # The running code may be the older copy, so the run that caught up only reports.
        skip_notes.append("%s %s one landing behind main and %s installed from main now, so this run only "
                          "reports" % (", ".join(caught_up), "was" if len(caught_up) == 1 else "were",
                                       "was" if len(caught_up) == 1 else "were"))
        mode = "report"
    if why:
        refused.append("claude-sync can't confirm its files are the copies on main (%s), so this run only reports" % why)
        mode = "report"
    elif "skip.txt" in changed:
        refused.append("skip list changed on the Pi: it isn't the copy on main, so this run only reports")
        mode = "report"
    if [name for name in changed if name != "skip.txt"]:
        refused.append("claude-sync's installed %s isn't the copy on main, so this run only reports" % ", ".join(
            name for name in changed if name != "skip.txt"))
        mode = "report"
    if not why:
        # A run held back because skip.txt changed on main puts that commit in held_by.
        mode = skip_change_seen(state, mode, skip_notes, refused, held_by)
    if unsure:
        # A skip list that may be cut off or incomplete never copies, and says so in the status
        # line in report mode too, so a broken list on main reaches a person.
        refused.append("the setup skip list can't be trusted (%s), so this run only reports" % "; ".join(unsure))
        mode = "report"
    out = ["@setup mode: %s" % ("report (dry run)" if dry_run and mode == "apply" else mode)]
    out += ["@setup note: " + note for note in skip_notes]
    if len(skip) > SKIP_CAP:
        over = "the setup skip list has %d lines, over its cap of %d, so the setup wasn't compared" % (
            len(skip), SKIP_CAP)
        # Only an apply run files a ticket; a report run leaves the status line as it was.
        return out + ["@setup note: " + over], refused + ([over] if mode == "apply" and not dry_run else [])
    apply_on = mode == "apply" and not dry_run
    try:
        if "mini" in up:
            source = refresh_source(machines["mini"]["ssh"], for_machine(skip, "mini"))
            out.append("@setup source: the Mac mini, listed now")
        else:
            source = load(os.path.join(SOURCE_DIR, "manifest.json"), None)
            if source is None:
                return out + ["@setup note: the Mac mini is asleep and the Pi has no copy of its setup yet"], refused
            out.append("@setup source: the Pi's last good copy of the Mac mini's list, %s old" % age_text(
                time.time() - source["at"]))
    except Exception as error:  # in report mode a fault here leaves the rest of the run as it was
        out.append("@setup note: the setup compare broke: %s" % error)
        return out, refused + (["the setup sync broke: %s" % error] if apply_on else [])
    attention = refused
    if "mini" in up:
        attention += lost_hooks(source, machines["mini"]["label"])
    try:
        if "mini" in up:
            lines, found = write_mini_skills(machines["mini"]["ssh"], source, shared, apply_on)
            out += lines
            attention += found
    except Exception as error:
        attention.append("the My Skills list broke on the Mac mini: %s" % error)
    headings = {"mini": [h for h in source.get("sections") or {}]}
    source = with_notes(source)
    shared |= {NOTES_HEADING, skill_list.HEADING}
    records = state.setdefault("setup", {}).setdefault("synced", {})
    for side in [side for side in records if side not in SETUP_SIDES]:
        del records[side]
    extras = {}
    for side in SETUP_SIDES:
        label = machines[side]["label"]
        if side in SIDES and side not in up:
            out.append("@setup note: the %s is off or asleep, so its setup wasn't compared" % label)
            continue
        # Each machine on its own: one that breaks doesn't stop the next one.
        try:
            synced = state.setdefault("setup", {}).setdefault("synced", {}).setdefault(side, {})
            lines, found = setup_machine(machines[side]["ssh"], label, source, for_machine(skip, side),
                                         for_machine(remove, side), shared, apply_on, synced, extras, side,
                                         headings, "mini" in up, machines["mini"]["ssh"])
            out += lines
            attention += found
        except Offline as error:  # a machine outside SIDES is not probed first, so it is found off here
            out.append("@setup note: the %s is off or asleep (%s), so its setup wasn't compared" % (label, error))
        except Exception as error:
            out.append("@setup note: the %s's setup compare broke: %s" % (label, error))
            attention += ["the setup sync broke on the %s: %s" % (label, error)] if apply_on else []
    attention += unlisted_sections(headings, shared, own, {side: machines[side]["label"] for side in headings})
    prune_agreed(state)
    spent = spent_removes(remove, extras, state, time.time())
    out += ["@setup spent remove line: " + line for line in spent]
    if spent:
        attention.append("skip.txt has %d remove line%s with nothing left to remove on any machine for %d hours, "
                         "so cut %s from the list: %s" % (len(spent), "s" if len(spent) > 1 else "", SPENT_HOURS,
                                                          "them" if len(spent) > 1 else "it", ", ".join(spent)))
    return out, attention


def spent_removes(remove, extras, state, now):
    """Remove lines with nothing left to remove for SPENT_HOURS on every machine they name. extras holds
    only machines compared now: one asleep keeps its last state, one never compared counts as holding it."""
    record = state.setdefault("setup", {}).setdefault("removes", {})
    for line in list(record):
        if line not in remove:
            del record[line]
    out = []
    for line in remove:
        found = MACHINE_PREFIX.match(line)
        name = found.group(2) if found else line
        sides = [side for side in (found.group(1).split(",") if found else SETUP_SIDES) if side in SETUP_SIDES]
        entry = record.setdefault(line, {})
        for side in sides:
            if side in extras:
                entry[side] = name in extras[side]
        if any(entry.get(side, True) for side in sides):
            entry.pop("spent_at", None)
            continue
        entry.setdefault("spent_at", now)
        if now - entry["spent_at"] >= SPENT_HOURS * 3600:
            out.append(line)
    return out


def setup_machine(host, label, source, patterns, removable, shared, apply_on, synced, extras, side, headings,
                  live=True, mini_host=None):
    """Compares one machine with the Mac mini and, with apply_on, copies to it and rereads it. Returns (lines
    to print, attention); fills extras[side] (extras left) and headings[side] (its CLAUDE.md headings).
    live is whether source was listed off the Mac mini this run rather than read from the Pi's last copy."""
    out, attention = [], []
    target = remote(host, "setup-list", payload={"skip": patterns})
    headings[side] = [h for h in target.get("sections") or {} if h != NOTES_HEADING]
    source = with_skills(source, patterns, own_skills(host, source, target))[0]
    diff = setup_diff(source, target, patterns, shared)
    out += setup_report(label, diff, removable)
    if not apply_on:
        record_synced(synced, source, target)
        extras[side] = set(diff[2])
        return out, attention + lost_hooks(target, label)
    payload, waiting, refused, kept = setup_payload(source, target, diff, removable, synced,
                                                    superseded(host, source, target, diff, synced))
    # A lesson a run wrote on this machine while the Mac mini's copy stood still goes to the Mac mini, and from
    # there to every machine; only a lessons file changed on both sides is kept and raised below.
    lifted = lift_lessons(host, mini_host, source, kept, synced) if live and mini_host else []
    kept = [rel for rel in kept if rel not in lifted]
    # An edit made on the machine is never lost or overwritten unseen: both copies stay, and each
    # run raises it until a person copies it to the Mac mini or puts the Mac mini's copy back. Against the
    # Pi's last copy of an asleep Mac mini's list, a change made on the Mac mini after that copy and written
    # to every machine looks the same as one made here, so it is kept and raised once the Mac mini answers.
    found = ["%s on %s since it last matched the Mac mini, kept: %s" % (
        "lesson written" if rel.endswith(LESSONS) else "edited", label, rel) for rel in kept]
    if live:
        attention += found
    else:
        out += ["  %s; raised when the Mac mini answers" % line for line in found]
    payload["shared"] = sorted(shared)
    done = remote(host, "setup-apply", payload=payload, timeout=600)
    out.append("@setup %s: copied %d files, wrote %d CLAUDE.md sections, added %d hooks, "
               "archived %d files and removed %d hooks" % (
                   label, len(done["copied"]), len(done["sections"]), len(done["hooks_added"]),
                   len(done["removed"]), len(done["hooks_removed"])))
    out += ["  waits (the Mac mini changed it in the last %d min) %s" % (QUIET_SECONDS // 60, n) for n in waiting]
    out += ["  lesson written on the %s copied to the Mac mini: %s" % (label, n) for n in lifted]
    out += ["  not copied %s: %s" % (n, why) for n, why in refused + done["refused"]]
    attention += ["the setup sync stopped a write on the %s: %s" % (label, why) for why in done["guard"]]
    fresh = remote(host, "setup-list", payload={"skip": patterns})
    # Checked from a fresh read with this file's own parser, not the copy step's.
    if own_sections(fresh.get("claude_md") or "", shared) != own_sections(target.get("claude_md") or "", shared):
        attention.append("the setup sync changed the %s's own CLAUDE.md sections" % label)
    if fresh.get("settings_rest") != target.get("settings_rest"):
        attention.append("the setup sync changed the %s's settings.json outside its hooks block" % label)
    attention += lost_hooks(fresh, label) + settings_drift(source, fresh, label)
    after = setup_diff(source, fresh, patterns, shared)
    out += setup_report(label + " after apply", after, removable)
    record_synced(synced, source, fresh)
    extras[side] = set(after[2])
    headings[side] = [h for h in fresh.get("sections") or {} if h != NOTES_HEADING]
    # A copy that didn't take files a ticket. What waits on a Mac mini mid-edit goes next run, and
    # a kept edit has its own line above.
    left = [n for n in after[0] + after[1] if n not in waiting and n not in kept]
    if left:
        attention.append("setup differs on %s: %s%s" % (
            label, left[0], " and %d more" % (len(left) - 1) if len(left) > 1 else ""))
    return out, attention


def run(dry_run=False):
    cfg = config()
    state = load(STATE_PATH, {})
    machines = cfg["machines"]
    labels = {side: machines[side]["label"] for side in SIDES}
    lines, attention, notes = [], [], []
    # (side, category, what) for each change, reported once it is known to have been written.
    changes = []
    now = time.time()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = {side: pool.submit(remote, machines[side]["ssh"], "probe") for side in SIDES}
    pictures = {}
    for side, future in futures.items():
        try:
            pictures[side] = future.result()
            state.setdefault("last_seen", {})[side] = time.time()
        except Offline as error:
            notes.append("the %s is off or asleep (%s)" % (labels[side], error))
        except Exception as error:  # a probe that ran and broke is a real failure
            attention.append("couldn't read the %s: %s" % (labels[side], error))

    # Hooks are each machine's own, so they are checked wherever the machine is up.
    fixes, hook_attention = hook_problems(pictures, labels)
    attention += hook_attention
    payloads = {side: {} for side in SIDES}
    for side, replace in fixes.items():
        payloads[side]["hooks"] = {"replace": sorted(replace.items())}
        for old, new in sorted(replace.items()):
            changes.append((side, "hooks", "%s: repointed a hook from %s to %s" % (labels[side], old, new)))

    # The stored login is each machine's own, like its hooks, and a lapsed one
    # refuses the test prompt before a hook ever runs, so it is put right first.
    for side in SIDES:
        if side not in pictures:
            continue
        action = login_action(pictures[side])
        if action == "sign-in":
            attention.append("the %s's Claude sign-in has run out and it has no long-lived token of its "
                             "own to fall back on: sign in to Claude there again" % labels[side])
        elif action == "file" and not dry_run:
            try:
                outcome = remote(machines[side]["ssh"], "file-login")
            except Exception as error:
                attention.append("couldn't put the %s's Claude sign-in back: %s" % (labels[side], error))
                continue
            if outcome.get("filed") and outcome.get("stored_ok"):
                lines.append("%s: its stored Claude sign-in had run out, so this machine's long-lived "
                             "token was filed in its place" % labels[side])
            else:
                attention.append("the %s's Claude sign-in has run out and filing its long-lived token "
                                 "didn't take: sign in to Claude there again" % labels[side])
        elif action == "file":
            lines.append("would: %s: file this machine's long-lived token as its stored Claude sign-in" % labels[side])

    synced = {}
    if len(pictures) == 2:
        local = state.setdefault("local", {})
        bases = state.setdefault("base", {})
        for category in CATEGORIES:
            current = {side: items(category, pictures[side]) for side in SIDES}
            if any(value is None for value in current.values()):
                # A machine that answered but whose app file can't be found means the app moved
                # its folder, so the comparison stops until the probe looks in the right place.
                for side in SIDES:
                    if current[side] is None:
                        attention.append("couldn't find the Claude app's %s file on the %s (looked in %s), so %ss "
                                         "aren't compared" % (category, labels[side], pictures[side].get("app_dir"),
                                                              NAMES[category]))
                continue
            seen = {side: dict(current[side]) for side in SIDES}
            # A connector that runs on only one machine is that machine's alone.
            if category == "servers":
                for name in list(local):
                    if name not in seen.get(local[name], {}):
                        del local[name]
                seen = {side: {n: v for n, v in seen[side].items() if n not in local} for side in SIDES}
            base = bases.get(category)
            if base is None:
                base = dict(seen["pc"])  # the first run: whatever the PC has differs from the Mac mini, and the Mac mini wins
            final = merge(base, seen["mini"], seen["pc"])
            if category == "servers":
                for name, value in list(final.items()):
                    for side, other in (("mini", "pc"), ("pc", "mini")):
                        if seen[other].get(name) == value and seen[side].get(name) != value and \
                                not portable(value, pictures[side]["os"]):
                            local[name] = other
                            notes.append("connector %s names a path only the %s has, so it stays there" % (
                                name, labels[other]))
                final = {n: v for n, v in final.items() if n not in local}
                current = {side: {n: v for n, v in current[side].items() if n not in local} for side in SIDES}
            for side in SIDES:
                payload = payload_for(category, current[side], final)
                if payload:
                    payloads[side][category] = payload
                    added = [n for n in final if current[side].get(n) != final[n]]
                    removed = [n for n in current[side] if n not in final]
                    if added:
                        changes.append((side, category, "%s: set %s %s" % (
                            labels[side], NAMES[category], describe(category, added))))
                    if removed:
                        changes.append((side, category, "%s: removed %s %s" % (
                            labels[side], NAMES[category], describe(category, removed))))
            synced[category] = final
    else:
        lines.append("only one machine answered, so nothing was synced this hour")

    # applied[side][category] is True once that side holds the merged picture for it.
    applied = {side: {} for side in SIDES}
    for side in SIDES:
        if side not in pictures:
            continue
        settings_part = {k: v for k, v in payloads[side].items() if k not in APP_MANAGED}
        app_part = {k: v for k, v in payloads[side].items() if k in APP_MANAGED}
        for part, mode in ((settings_part, "apply"), (app_part, "apply-app")):
            if not part:
                continue
            if dry_run:
                applied[side].update({k: True for k in part})
                continue
            encoded = base64.b64encode(json.dumps(part).encode()).decode()
            args = [mode, encoded] if mode == "apply" else [mode, str(cfg["restart_idle_minutes"]), encoded]
            try:
                outcome = remote(machines[side]["ssh"], *args, timeout=600)
            except Exception as error:
                attention.append("couldn't write the %s's changes: %s" % (labels[side], error))
                applied[side].update({k: False for k in part})
                continue
            ok = mode == "apply" or outcome.get("applied")
            applied[side].update({k: bool(ok) for k in part})
            if mode == "apply-app" and not ok:
                notes.append("the %s's connector change waits until its Claude app can restart: %s" % (
                    labels[side], outcome.get("why")))
            elif outcome.get("restarted"):
                lines.append("%s: restarted the Claude app so it reads the change" % labels[side])
            elif mode == "apply-app" and outcome.get("restarted") is False:
                attention.append("the %s's Claude app was closed to write a change and didn't reopen" % labels[side])

    for side, category, what in changes:
        if applied[side].get(category):
            lines.append(("would: " if dry_run else "") + what)

    # A side that didn't take the change keeps the old picture, so the next hour does
    # the same merge again instead of reading that side's old copy as its own change.
    for category, final in synced.items():
        if dry_run:
            continue
        if all(applied[side].get(category, True) for side in SIDES):
            state["base"][category] = final

    if "plugins" in synced and "mini" in pictures:
        more_lines, more_attention = all_followers(machines, synced["plugins"], pictures["mini"], dry_run)
        lines += more_lines
        attention += more_attention

    # After the settings writes above, so the setup pass reads settings.json fresh
    # rather than writing over them; before the test prompt, so it tries any hook added.
    held_by = []
    setup_lines, setup_attention = setup_pass(machines, pictures, dry_run, state, held_by)
    attention = setup_attention + attention  # first, so the status line's 900-character cut keeps it

    if len(pictures) == 2:
        more_attention, more_notes = compare_connectors(pictures, labels)
        attention += more_attention
        notes += more_notes

    if cfg.get("prompt_test") and "pc" in pictures and not dry_run:
        ok, detail = prompt_test(machines["pc"]["ssh"])
        if ok:
            state["prompt_failures"] = 0
            lines.append("PC: a test prompt went through")
        elif ok is False:
            state["prompt_failures"] = 0
            attention.append("the PC blocks prompts: %s" % detail)
        else:
            state["prompt_failures"] = state.get("prompt_failures", 0) + 1
            if state["prompt_failures"] >= cfg["prompt_failures_before_attention"]:
                attention.append("the PC hasn't answered a test prompt %d hours running: %s" % (
                    state["prompt_failures"], detail))
            else:
                notes.append("the PC's test prompt didn't answer: %s" % detail)

    if not dry_run:
        state["last_run"] = now
        save_state(state)

    for line in lines:
        print(line)
    for note in notes:
        print("note: " + note)
    for line in setup_lines:
        print(line)
    summary = "; ".join(lines + notes) or "Mac mini and PC match"
    print("summary: " + summary[:600])
    # A finding exits 0 and goes in the status line: routine-deliver.py treats any non-zero exit as
    # a crash and drops the finding. Only a check that breaks exits non-zero, by raising.
    if attention:
        print("ROUTINE-STATUS: attention " + "; ".join(attention)[:900])
        return 0
    if held_by:
        # The planned report-only run after a reviewed change to skip.txt works as designed,
        # so it says so without opening a ticket. The @setup note keeps it in the log.
        print("ROUTINE-STATUS: ok skip list changed on main (%s): this run only reports" % held_by[0])
        return 0
    print("ROUTINE-STATUS: ok")
    return 0


def main(argv):
    if argv and argv[0] == "show":
        print(json.dumps(load(STATE_PATH, {}), indent=2, sort_keys=True))
        return 0
    return run(dry_run="--dry-run" in argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
