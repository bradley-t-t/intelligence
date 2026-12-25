"""Holds one machine's ~/.claude to the file conventions: counts its breaks, renames a code file, and moves the hooks and
stand-ins a rename left behind."""

import ast
import json
import os
import re
import subprocess
import time

from ClaudeProbeApplyService import write_json
from ClaudeProbeArchiveService import archive, write_bytes
from ClaudeProbeHookService import hook_entry, which
from ClaudeProbeHookWriteService import missing_targets, settings_problem
from ClaudeProbeMachineService import HOME, read_bytes, read_json
from ClaudeProbeSetupListService import CLAUDE_DIR, inside

CHECKER = os.path.join(CLAUDE_DIR, "skills", "conventions", "check.mjs")
CHECKER_RENAMED = os.path.join(CLAUDE_DIR, "skills", "conventions", "CheckerRunService.mjs")
FOLDERS = ("hooks", "tools", "skills", "commands", "agents", "output-styles", "scheduled-tasks", "memory-notes")
# Text elsewhere that starts a file in ~/.claude. A rename there would outlive the stand-in, so it is refused.
OUTSIDE = ("Library/LaunchAgents", "bin", ".config/git", ".claude.json", ".zshrc", ".zprofile", ".bashrc", ".profile")
# The checker reads the same line to leave a stand-in out of its count until the date passes.
STAND_IN = re.compile(r"^(?:#|//) stand-in until (\d{4}-\d{2}-\d{2}): (\S+)", re.M)
STAND_IN_LINES = 12
# Read off the command itself: the PC wraps a hook in Git Bash, where hook_entry finds no path once arguments follow it.
HOOK_PATH = re.compile(r"\.claude[\\/]((?:hooks|tools|skills)[\\/][^\s\"']+?\.(?:py|mjs))(?=[\s\"']|$)")
# Longer than any session stays open: one started before a rename holds the old hook path until it ends.
STAND_IN_DAYS = 14
# Python exits 2 for a file that isn't there, which Claude Code reads as a refusal, so a missing target is passed over.
STAND_IN_TEXT = {
    ".py": """#!/usr/bin/env python3
# stand-in until %(until)s: %(rel)s
import os
TARGET = os.path.join(os.path.dirname(os.path.abspath(__file__)), "%(name)s")
if os.path.isfile(TARGET):
    __file__ = TARGET
    with open(TARGET, encoding="utf-8") as code:
        exec(compile(code.read(), TARGET, "exec"), globals())
""",
    ".mjs": """#!/usr/bin/env node
// stand-in until %(until)s: %(rel)s
export * from './%(name)s'
""",
}


def count():
    """The checker's own JSON for this machine's ~/.claude."""
    node = which("node")
    if not node:
        raise RuntimeError("node was not found")
    checker = CHECKER_RENAMED if os.path.isfile(CHECKER_RENAMED) else CHECKER
    env = dict(os.environ, PATH=os.pathsep.join([os.path.dirname(node), os.environ.get("PATH", "")]))
    done = subprocess.run([node, checker, "--setup", CLAUDE_DIR, "--json"], capture_output=True, text=True,
                          encoding="utf-8", timeout=120, env=env)
    try:
        found = json.loads(done.stdout)
        return {"files": found["files"], "violations": found["violations"]}
    except (ValueError, KeyError):
        raise RuntimeError("the checker gave no count: %s" % (done.stderr or done.stdout).strip()[-300:])


def stand_in(path):
    """(date it ends, path under ~/.claude it stands for) when a file is a stand-in, or None."""
    try:
        with open(path, encoding="utf-8") as handle:
            text = handle.read(2000)
    except (OSError, UnicodeDecodeError):
        return None
    found = STAND_IN.search(text)
    return found.groups() if found and text.count("\n") <= STAND_IN_LINES else None


def text_files():
    """Every file under FOLDERS, as path under ~/.claude, links followed once so the notes are read where they are."""
    out = []
    for top in FOLDERS:
        for folder, dirs, names in os.walk(os.path.realpath(os.path.join(CLAUDE_DIR, top))):
            rel = os.path.relpath(folder, os.path.realpath(os.path.join(CLAUDE_DIR, top))).replace("\\", "/")
            base = top if rel == "." else top + "/" + rel
            dirs[:] = [d for d in dirs if d not in ("node_modules", "__pycache__") and base + "/" + d not in (
                "skills/synced", "tools/extensions")]
            out += [(base + "/" + name, os.path.join(folder, name)) for name in names]
    return sorted(out) + [("CLAUDE.md", os.path.join(CLAUDE_DIR, "CLAUDE.md"))]


def hook_path(hook):
    """The code file under ~/.claude a hook runs, or None."""
    found = HOOK_PATH.search(hook.get("command", ""))
    return found.group(1).replace("\\", "/") if found else None


def follow_hooks():
    """Points each hook that runs a stand-in at the file it stands for, or drops it where the sync already added one that
    does. Returns the hooks it moved."""
    path = os.path.join(CLAUDE_DIR, "settings.json")
    raw = read_bytes(path)
    settings, before = read_json(path), read_json(path)
    if not isinstance(settings, dict):
        return []
    rows = [(event, group, hook, hook_path(hook)) for event, groups in (settings.get("hooks") or {}).items()
            for group in groups or [] for hook in group.get("hooks") or []]
    stands = {rel: stand_in(inside(rel) or "") for _, _, _, rel in rows if rel}
    stands = {rel: found[1] for rel, found in stands.items() if found and os.path.isfile(inside(found[1]) or "")}
    if not stands:
        return []
    held = {hook_entry(event, group.get("matcher"), hook)["name"] for event, group, hook, rel in rows if rel not in stands}
    moved = []
    for event, group, hook, rel in rows:
        new = stands.get(rel)
        if not new:
            continue
        hook["command"] = hook["command"].replace(rel, new).replace(rel.replace("/", "\\"), new.replace("/", "\\"))
        name = hook_entry(event, group.get("matcher"), hook)["name"]
        if name in held:
            group["hooks"] = [other for other in group["hooks"] if other is not hook]
        moved.append(name)
    for event, groups in settings["hooks"].items():
        settings["hooks"][event] = [group for group in groups or [] if group.get("hooks")]
    missing_before = missing_targets(before)
    written = write_json(path, settings, time.strftime("%Y%m%d%H%M%S"), raw)
    if written is None:
        raise RuntimeError("settings.json changed while its hooks were being moved, so they wait for the next run")
    problem = settings_problem(path, before, missing_before)
    if problem:
        write_bytes(path, raw, was=written)
        raise RuntimeError("settings.json was put back: %s" % problem)
    return moved


def follow():
    """Moves the hooks a rename left behind, then archives each stand-in whose date has passed and no hook runs."""
    moved, ended = follow_hooks(), []
    held = read_json(os.path.join(CLAUDE_DIR, "settings.json"), {}) or {}
    run = {hook_path(hook) for groups in (held.get("hooks") or {}).values()
           for group in groups or [] for hook in group.get("hooks") or []}
    for rel, path in text_files():
        stands = stand_in(path) if rel.endswith(tuple(STAND_IN_TEXT)) else None
        if stands and rel not in run and stands[0] < time.strftime("%Y-%m-%d"):
            archive(path, rel, time.strftime("%Y%m%d"))
            ended.append(rel)
    return {"moved": moved, "ended": ended}


def reworded(rel, text, pairs):
    """Text with each renamed file's new name. A one-word name alone, such as build.py, could be another file's, so it
    is changed only beside the file; anywhere else it is left and returned as a line to read."""
    left = []
    for old, new in pairs:
        folder, name = old.rsplit("/", 1)
        fresh, tail = new.rsplit("/", 1)[1], re.escape(folder.rsplit("/", 1)[-1])
        text = re.sub(r"(?<![\w.-])(%s[/\\]+)%s(?![\w-])" % (tail, re.escape(name)), lambda m: m.group(1) + fresh, text)
        alone = re.compile(r"(?<![\w./\\-])((?:\./)?)%s(?![\w-])" % re.escape(name))
        skill = "/".join(folder.split("/")[:2]) + "/"
        if re.search(r"[-_]|[a-z][A-Z]", name) or (folder.startswith("skills/") and rel.startswith(skill)):
            text = alone.sub(lambda m: m.group(1) + fresh, text)
    for old, _ in pairs:
        name = old.rsplit("/", 1)[1]
        still = re.compile(r"(?<![\w-])%s(?![\w-])" % re.escape(name))
        left += ["%s:%d names %s" % (rel, n, name) for n, line in enumerate(text.splitlines(), 1) if still.search(line)]
    return text, left


def outside(old):
    """Files outside ~/.claude that name this one."""
    found = []
    for top in OUTSIDE:
        start = os.path.join(HOME, *top.split("/"))
        walked = [(os.path.dirname(start), [], [os.path.basename(start)])] if os.path.isfile(start) else os.walk(start)
        for folder, _, names in walked:
            for name in names:
                path = os.path.join(folder, name)
                try:
                    if os.path.getsize(path) > 20_000_000:
                        continue
                    with open(path, encoding="utf-8") as handle:
                        if ".claude/" + old in handle.read():
                            found.append(path)
                except (OSError, UnicodeDecodeError):
                    continue
    return found


def rename(pairs, dry=False):
    """Renames code files in ~/.claude, rewords what names them there and leaves a stand-in at each old path. Changes
    nothing unless every pair can go. Renaming back undoes it: a stand-in gives way to the file it stands for."""
    refused, plan = [], []
    until = time.strftime("%Y-%m-%d", time.localtime(time.time() + STAND_IN_DAYS * 86400))
    for old, new in pairs:
        source, target = inside(old), inside(new)
        kind = os.path.splitext(old)[1]
        if not source or not target or os.path.dirname(old) != os.path.dirname(new) or not old.startswith(FOLDERS):
            refused.append("%s: both names must be in one folder of ~/.claude" % old)
        elif kind not in STAND_IN_TEXT or os.path.splitext(new)[1] != kind:
            refused.append("%s: only a %s file can leave a stand-in" % (old, " or ".join(STAND_IN_TEXT)))
        elif not os.path.isfile(source) or stand_in(source):
            refused.append("%s: no such file" % old)
        elif os.path.exists(target) and not stand_in(target):
            refused.append("%s: something is already there" % new)
        else:
            refused += ["%s: %s starts it, so its path stays; keep it in setup.json with that proof" % (old, path)
                        for path in outside(old)]
            plan.append((old, new))
    if refused:
        return {"refused": refused, "changed": [], "left": []}
    edits, left = {}, []
    for rel, path in text_files():
        raw = read_bytes(path)
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        if stand_in(path):
            continue
        fresh, lines = reworded(rel, text, plan)
        left += lines
        if fresh != text:
            if rel.endswith(".py"):
                ast.parse(fresh, rel)
            edits[rel] = (path, raw, fresh.encode("utf-8"))
    if dry:
        return {"refused": [], "changed": sorted(edits), "left": left}
    tag = time.strftime("%Y%m%d")
    for rel, (path, raw, fresh) in edits.items():
        archive(path, rel, tag, keep=True)
        if not write_bytes(path, fresh, was=raw):
            left.append("%s changed while it was being reworded, so it still has the old names" % rel)
    for old, new in plan:
        source, target = inside(old), inside(new)
        mode = os.stat(source).st_mode & 0o777
        write_bytes(target, read_bytes(source), mode)
        text = STAND_IN_TEXT[os.path.splitext(old)[1]] % {"until": until, "rel": new, "name": new.rsplit("/", 1)[1]}
        archive(source, old, tag, keep=True)
        write_bytes(source, text.encode("utf-8"), mode)
    follow_hooks()
    return {"refused": [], "changed": sorted(edits), "left": left}
