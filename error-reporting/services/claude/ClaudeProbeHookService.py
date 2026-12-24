"""Reads the hooks in settings.json: the programs and files each needs on disk, and what each is compared by."""

import ast
import glob
import os
import re
import shutil

from ClaudeProbeMachineService import HOME, WINDOWS

# Words a hook command can start with that are shell, not a program on disk.
SHELL_WORDS = {"if", "then", "else", "fi", "for", "do", "done", "set", ".", "[", "test",
               "export", "cd", "true", "false", "exec", "env", "echo", "!", "{", "}"}
PATH_TOKEN = re.compile(r"^(/|~/|\$HOME/|\$\{HOME\}/|[A-Za-z]:[\\/])")
GIT_BASH_DRIVE = re.compile(r"^/([a-zA-Z])/(.*)$")
TOKENS = re.compile(r'"((?:\\.|[^"\\])*)"|\'([^\']*)\'|(\S+)')


def native_path(token):
    """A path as this machine spells it: $HOME and ~ expanded, Git Bash's /c/ as C:/."""
    path = token
    for prefix in ("$HOME/", "${HOME}/", "~/"):
        if path.startswith(prefix):
            path = HOME + "/" + path[len(prefix):]
    if WINDOWS:
        drive = GIT_BASH_DRIVE.match(path)
        if drive:
            path = drive.group(1).upper() + ":/" + drive.group(2)
    return path


def words(text):
    """A command's words as (word, was_quoted), quotes taken off."""
    out = []
    for match in TOKENS.finditer(text):
        double, single, bare = match.groups()
        if double is not None:
            out.append((double.replace('\\"', '"'), True))
        elif single is not None:
            out.append((single, True))
        else:
            out.append((bare.rstrip(";"), False))
    return out


def whole_path(value):
    """Whether a quoted value with spaces is one path ("C:\\Program Files\\...") rather than a
    bash -c script: it exists, or no space starts a new option or path."""
    if not PATH_TOKEN.match(value):
        return False
    if os.path.exists(native_path(value)):
        return True
    last = re.split(r"[\\/]", value)[-1]
    return not re.search(r"\s(-|/|~|\$|[A-Za-z]:)", value) and not re.search(r"\s", last)


def hook_targets(command, args=None, spelled=None):
    """Every program and file a hook command needs on disk, in order. Paths guarded by a shell test
    or still holding a variable are left out; a quoted `bash -c` script is read for paths too."""
    pending = [command] + list(args or [])
    seen, optional, targets = set(), set(), []
    first = True
    while pending:
        text = pending.pop(0)
        previous = ""
        for token, quoted in words(text):
            value = token
            assignment = re.match(r"^[A-Za-z_][A-Za-z0-9_]*=(.*)$", token)
            if assignment:
                value = assignment.group(1).strip("\"'")
            if quoted and re.search(r"\s", value) and not whole_path(value):
                pending.append(value)
                first, previous = False, token
                continue
            candidates = value.split(os.pathsep) if assignment else [value]
            for candidate in candidates:
                if not PATH_TOKEN.match(candidate):
                    continue
                path = native_path(candidate)
                if previous in ("-f", "-e", "-d", "-r", "-x", "-s"):
                    optional.add(path)
                if "$" in path or "*" in path or path in seen or path in optional or path.startswith("/dev/"):
                    continue
                seen.add(path)
                targets.append(path)
                if spelled is not None:
                    spelled[path] = candidate
            if first:
                first = False
                bare = value.strip()
                if bare and not PATH_TOKEN.match(bare) and bare not in SHELL_WORDS and not assignment \
                        and re.match(r"^[\w.-]+$", bare):
                    targets.append("program:" + bare)
            previous = token
    return targets


def which(program):
    extra = [os.path.join(HOME, ".local", "bin"), "/opt/homebrew/bin", "/usr/local/bin"]
    path = os.pathsep.join([os.environ.get("PATH", "")] + extra)
    return shutil.which(program, path=path)


def find_elsewhere(path):
    """Files with the same name under ~/Development, two levels down, as repair candidates."""
    name = os.path.basename(path.replace("\\", "/"))
    if not name:
        return []
    root = os.path.join(HOME, "Development")
    found = glob.glob(os.path.join(root, "*", name)) + glob.glob(os.path.join(root, "*", "*", name))
    return sorted({p.replace("\\", "/") for p in found if os.path.isfile(p) and "worktrees" not in p})


def respell(path, like):
    """path written the way the hook wrote the one it replaces: $HOME/, ~/, /c/ or backslashes."""
    path = path.replace("\\", "/")
    home = HOME.replace("\\", "/")
    for prefix in ("$HOME/", "${HOME}/", "~/"):
        if like.startswith(prefix) and path.startswith(home + "/"):
            return prefix + path[len(home) + 1:]
    if GIT_BASH_DRIVE.match(like) and re.match(r"^[A-Za-z]:/", path):
        return "/" + path[0].lower() + path[2:]
    if "\\" in like:
        return path.replace("/", "\\")
    return path


def check_hooks(settings):
    out = []
    for event, groups in (settings.get("hooks") or {}).items():
        for group in groups or []:
            for hook in group.get("hooks") or []:
                if hook.get("type", "command") != "command":
                    continue
                command, args = hook.get("command", ""), hook.get("args") or []
                missing, broken, fixes, spelled = [], [], {}, {}
                for target in hook_targets(command, args, spelled):
                    if target.startswith("program:"):
                        if not which(target[8:]):
                            missing.append(target)
                        continue
                    if not os.path.exists(target):
                        missing.append(target)
                        found = find_elsewhere(target)
                        if len(found) == 1:
                            fixes[target] = [spelled[target], respell(found[0], spelled[target])]
                    elif target.endswith(".py") and os.path.isfile(target) and os.path.getsize(target) < 4_000_000:
                        try:
                            with open(target, encoding="utf-8", errors="replace") as handle:
                                ast.parse(handle.read(), target)
                        except SyntaxError as error:
                            broken.append("%s: %s" % (target, error))
                if missing or broken:
                    out.append({"event": event, "matcher": group.get("matcher"), "command": command,
                                "args": args, "missing": missing, "broken": broken, "fixes": fixes})
    return out


SCRIPT_NAME = re.compile(r"([^\s\"'/\\]+\.(?:py|sh|mjs|js|ps1|rb))(?=[\s\"']|$)")
CLAUDE_REL = re.compile(r"\.claude[\\/]([^\s\"']+)")


def hook_entry(event, matcher, hook):
    """One settings hook as compared: event, matcher and the script's file name, never the command
    text (the PC wraps commands in Git Bash). Extra fields let another machine write it its own way."""
    command = hook.get("command", "")
    found = SCRIPT_NAME.search(command)
    script = found.group(1) if found else ([w for w, _ in words(command)] or [""])[0].replace("\\", "/").split("/")[-1]
    entry = {"name": "hook:%s:%s:%s" % (event, matcher or "", script), "event": event, "matcher": matcher or "",
             "rel": None, "fields": {k: v for k, v in hook.items() if k != "command"}}
    tokens = [w for w, _ in words(command)]
    for i, token in enumerate(tokens):
        rel = CLAUDE_REL.search(token)
        if found and rel and token.endswith(script):
            entry.update(rel=rel.group(1).replace("\\", "/"), args=tokens[i + 1:],
                         interp=os.path.basename(tokens[0]) if i else None)
            break
    return entry
