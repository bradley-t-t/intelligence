"""Adds and removes hooks in settings.json, each written the way this machine writes its own."""

import json
import os
import re
import shlex
import sys
import time

from ClaudeProbeApplyService import write_json
from ClaudeProbeArchiveService import write_bytes
from ClaudeProbeHookService import check_hooks, hook_entry
from ClaudeProbeMachineService import HOME, WINDOWS, read_json
from ClaudeProbeSetupListService import inside

WRAPPED = re.compile(r'^"([^"]*bash(?:\.exe)?)" -c "(\S*python[\w.]*)\s')


def git_bash_path(path):
    path = path.replace("\\", "/")
    drive = re.match(r"^([A-Za-z]):/(.*)$", path)
    return "/%s/%s" % (drive.group(1).lower(), drive.group(2)) if drive else path


def hook_form(settings):
    """How this machine writes a hook: (bash, python) when it wraps hooks in Git Bash, as the
    PC does, learned from a hook it already has; None for the plain form the Mac and Pi use."""
    for groups in (settings.get("hooks") or {}).values():
        for group in groups or []:
            for hook in group.get("hooks") or []:
                found = WRAPPED.match(hook.get("command", ""))
                if found:
                    return found.group(1), found.group(2)
    if WINDOWS:
        return r"C:\Program Files\Git\bin\bash.exe", git_bash_path(sys.executable)
    return None


def render_hook(entry, form):
    """The command for a Mac hook, written the way this machine writes its own."""
    args = "".join(" " + shlex.quote(a) for a in entry.get("args") or [])
    interp = entry.get("interp")
    if form:
        bash, python = form
        runner = python if interp and interp.startswith("python") else interp
        script = git_bash_path(HOME) + "/.claude/" + entry["rel"]
        return '"%s" -c "%s%s%s"' % (bash, runner + " " if runner else "", script, args)
    return '%s"$HOME/.claude/%s"%s' % (interp + " " if interp else "", entry["rel"], args)


def missing_targets(settings):
    return {target for hook in check_hooks(settings) for target in hook["missing"]}


def settings_problem(path, before, missing_before):
    """What is wrong with settings.json after a hooks change, or None: it must still be JSON, every
    other key unchanged, and no hook may name a file that wasn't already missing."""
    after = read_json(path)
    if not isinstance(after, dict):
        return "it wasn't valid JSON after the change"
    for key in set(before) | set(after):
        if key != "hooks" and json.dumps(before.get(key), sort_keys=True) != json.dumps(after.get(key), sort_keys=True):
            return "the change touched %s" % key
    gone = sorted(missing_targets(after) - missing_before)
    return "a hook would run %s, which isn't there" % gone[0] if gone else None


def change_hooks(path, adds, drops, done):
    """Removes and adds hooks in settings.json by rename, then reads the file back and puts
    the copy from before the change back if anything is wrong with it."""
    try:
        with open(path, "rb") as handle:
            raw = handle.read()
        settings = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError):
        settings = None
    if not isinstance(settings, dict):
        done["refused"].append(["settings.json", "it isn't readable JSON, so no hook was changed"])
        return
    before = json.loads(raw.decode("utf-8"))
    missing_before = missing_targets(before)
    table = settings.setdefault("hooks", {})
    for event in list(table):
        for group in list(table[event] or []):
            for hook in list(group.get("hooks") or []):
                name = hook_entry(event, group.get("matcher"), hook)["name"]
                if name in drops:
                    group["hooks"].remove(hook)
                    done["hooks_removed"].append(name)
            if not group.get("hooks"):
                table[event].remove(group)
        if not table[event]:
            del table[event]
    form = hook_form(settings)
    for entry in adds:
        script = inside(entry.get("rel") or "")
        if script is None or not os.path.isfile(script):
            done["refused"].append([entry["name"], "its script isn't on this machine"])
            continue
        hook = dict(entry.get("fields") or {})
        hook["command"] = render_hook(entry, form)
        groups = table.setdefault(entry["event"], [])
        for group in groups:
            if (group.get("matcher") or "") == entry["matcher"]:
                group.setdefault("hooks", []).append(hook)
                break
        else:
            groups.append(dict([("matcher", entry["matcher"])] if entry["matcher"] else [], hooks=[hook]))
        done["hooks_added"].append(entry["name"])
    if not table:
        settings.pop("hooks", None)
    written = write_json(path, settings, time.strftime("%Y%m%d%H%M%S"), raw)
    if written is None:
        done["refused"].append(["settings.json", "it changed while its hooks were being written, so they wait for "
                                                 "the next run"])
        done["hooks_added"], done["hooks_removed"] = [], []
        return
    problem = settings_problem(path, before, missing_before)
    if problem:
        back = write_bytes(path, raw, was=written)
        done["guard"].append("settings.json: %s, %s" % (
            problem, "so the copy from before the change was put back" if back
            else "and it changed again, so nothing was put back"))
        done["hooks_added"], done["hooks_removed"] = [], []
