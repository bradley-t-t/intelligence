#!/usr/bin/env python3
"""Reads one machine's Claude setup or writes a change to it; claude_sync.py sends it over ssh.
Standard library only, and no syntax newer than Python 3.9 (the Mac's /usr/bin/python3)."""

import ast
import base64
import fnmatch
import glob
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time

HOME = os.path.expanduser("~")
WINDOWS = sys.platform == "win32"
# Copies of a file this service is about to rewrite, kept together and never beside the file.
BACKUP_DIR = os.path.join(HOME, ".claude", "backups", "setup")
KEEP_BACKUPS = 3
# How far back from the newest session other sessions' connector lists still count: long enough
# that one odd session can't speak for the machine, short enough to catch a lost connector in a day.
CONNECTOR_WINDOW = 6 * 3600

# Words a hook command can start with that are shell, not a program on disk.
SHELL_WORDS = {"if", "then", "else", "fi", "for", "do", "done", "set", ".", "[", "test",
               "export", "cd", "true", "false", "exec", "env", "echo", "!", "{", "}"}

PATH_TOKEN = re.compile(r"^(/|~/|\$HOME/|\$\{HOME\}/|[A-Za-z]:[\\/])")
GIT_BASH_DRIVE = re.compile(r"^/([a-zA-Z])/(.*)$")
TOKENS = re.compile(r'"((?:\\.|[^"\\])*)"|\'([^\']*)\'|(\S+)')


def app_dir():
    """Where the Claude app keeps its config. On Windows, of the Store build's virtualised folder,
    Local\\Claude-Data\\claude_<id> and Roaming\\Claude, the one whose config was written last wins."""
    if WINDOWS:
        local = os.environ.get("LOCALAPPDATA", os.path.join(HOME, "AppData", "Local"))
        roaming = os.path.join(os.environ.get("APPDATA", os.path.join(HOME, "AppData", "Roaming")), "Claude")
        found = glob.glob(os.path.join(local, "Packages", "Claude_*", "LocalCache", "Roaming", "Claude")) + \
            glob.glob(os.path.join(local, "Claude-Data", "claude_*")) + [roaming]
        configs = [d for d in found if os.path.exists(os.path.join(d, "claude_desktop_config.json"))]
        if configs:
            return max(configs, key=lambda d: os.path.getmtime(os.path.join(d, "claude_desktop_config.json")))
        return roaming
    return os.path.join(HOME, "Library", "Application Support", "Claude")


def log_files():
    if WINDOWS:
        local = os.environ.get("LOCALAPPDATA", os.path.join(HOME, "AppData", "Local"))
        dirs = [os.path.join(local, "Claude", "logs"), os.path.join(app_dir(), "logs"),
                os.path.join(os.environ.get("APPDATA", ""), "Claude", "logs")]
    else:
        dirs = [os.path.join(HOME, "Library", "Logs", "Claude")]
    files = [os.path.join(d, "main.log") for d in dirs if os.path.exists(os.path.join(d, "main.log"))]
    return sorted(set(files), key=os.path.getmtime, reverse=True)


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


REPLACE_LINE = re.compile(r"replaceRemoteMcpServers:\s*sessionId=(\S+?),\s*serverCount=(\d+)")


def stamp(line):
    """The epoch time a log line was written, by this machine's clock."""
    try:
        return time.mktime(time.strptime(line[:19], "%Y-%m-%d %H:%M:%S"))
    except ValueError:
        return None


def reconcile_block(lines, start):
    """One reconcileRemoteMcpServers block: the names in it and the time it was written."""
    names = []
    for line in lines[start + 1:start + 80]:
        names += re.findall(r"'([^']+)'", line)
        if "[length]" in line or line.strip().startswith("]"):
            break
    return set(names) - {"serverNames"}, stamp(lines[start])


def session_of(lines, start):
    """The session a reconcile block belongs to: the id is only on the replace line, so the block
    goes to the nearest replace line above it."""
    for i in range(start - 1, max(-1, start - 6), -1):
        if "reconcileRemoteMcpServers" in lines[i]:
            break
        found = REPLACE_LINE.search(lines[i])
        if found:
            return found.group(1)
    return None


def account_connectors(lines):
    """What the backend last handed this app, and the most it ever did. 0 after a higher count means
    the app lost the account's connectors, not that the account has none."""
    last, most = None, 0
    for line in lines:
        found = REPLACE_LINE.search(line)
        if not found:
            continue
        count = int(found.group(2))
        most = max(most, count)
        last = {"count": count, "at": stamp(line), "when": line[:16]}
    if last is None:
        return None
    last["most"] = most
    return last


def connectors_from_log():
    """The connector names this app hands its Code sessions, and when it last did. Every session's
    last block within CONNECTOR_WINDOW of the newest counts, since sessions can get different lists."""
    # Only the newest log: an older build's log elsewhere holds a list months old.
    for path in log_files()[:1]:
        try:
            with open(path, "rb") as handle:
                handle.seek(max(0, os.path.getsize(path) - 6 * 1024 * 1024))
                lines = handle.read().decode("utf-8", "replace").splitlines()
        except OSError:
            return None
        starts = [i for i, line in enumerate(lines) if "reconcileRemoteMcpServers" in line]
        # A log with no list still gives the account's connector count, with names None.
        if not starts:
            return {"names": None, "at": None, "sessions": 0, "log": path, "account": account_connectors(lines)}
        blocks = [reconcile_block(lines, start) for start in starts]
        stamps = [at for _, at in blocks if at is not None]
        newest = max(stamps) if stamps else None
        # Last block per session; a block whose session can't be read is its own.
        latest = {}
        for start, (block_names, at) in zip(starts, blocks):
            if newest is not None and (at is None or newest - at > CONNECTOR_WINDOW):
                continue
            who = session_of(lines, start)
            latest[who if who is not None else "block:%d" % start] = block_names
        names = set()
        for block_names in latest.values():
            names |= block_names
        return {"names": sorted(names), "at": newest, "sessions": len(latest), "log": path,
                "account": account_connectors(lines)}
    return None


def extensions(app):
    out = []
    for manifest in sorted(glob.glob(os.path.join(app, "Claude Extensions", "*", "manifest.json"))):
        ext_id = os.path.basename(os.path.dirname(manifest))
        data = read_json(manifest, {}) or {}
        settings = read_json(os.path.join(app, "Claude Extensions Settings", ext_id + ".json"), {}) or {}
        out.append({"id": ext_id, "name": data.get("display_name") or data.get("name") or ext_id,
                    "platforms": (data.get("compatibility") or {}).get("platforms"),
                    "enabled": settings.get("isEnabled", True)})
    return out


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


MAC_APP = "/Claude.app/Contents/MacOS/Claude"


def mac_processes():
    """(pid, seconds running, cpu seconds, command) for every process, from ps."""
    try:
        out = subprocess.run(["ps", "-axo", "pid=,etime=,time=,comm="], capture_output=True, text=True,
                             timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    rows = []
    for line in out.splitlines():
        parts = line.split(None, 3)
        if len(parts) == 4:
            try:
                rows.append((int(parts[0]), elapsed_seconds(parts[1]), cpu_seconds(parts[2]), parts[3]))
            except ValueError:
                continue
    return rows


def cpu_seconds(text):
    whole, _, fraction = text.partition(".")
    return elapsed_seconds(whole) + (float("0." + fraction) if fraction else 0.0)


def app_started():
    """When the Claude app's main process started, as epoch seconds, or None if it isn't running."""
    if WINDOWS:
        script = ("$p = Get-Process Claude -ErrorAction SilentlyContinue | Where-Object { $_.Path -like '*\\WindowsApps\\Claude_*' -or $_.Path -like '*\\AnthropicClaude\\*' } | "
                  "Sort-Object StartTime | Select-Object -First 1; if ($p) { ([DateTimeOffset]$p.StartTime).ToUnixTimeSeconds() }")
        try:
            return int(powershell(script).strip().splitlines()[-1])
        except (ValueError, IndexError):
            return None
    ages = [age for _, age, _, command in mac_processes() if command.endswith(MAC_APP)]
    return int(time.time() - max(ages)) if ages else None


def elapsed_seconds(text):
    days, _, rest = text.rpartition("-")
    parts = [int(p) for p in rest.split(":")]
    while len(parts) < 3:
        parts.insert(0, 0)
    return int(days or 0) * 86400 + parts[0] * 3600 + parts[1] * 60 + parts[2]


def powershell(script, timeout=120):
    try:
        return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                              capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


# Each machine's long-lived `claude setup-token` sign-in, and the file Claude Code reads its login
# from. macOS keeps the login in the keychain, so that file is left alone there.
MACHINE_ENV = os.path.join(HOME, ".claude", "config", "machine.env")
CREDENTIALS = os.path.join(HOME, ".claude", ".credentials.json")
TOKEN_NAME = "CLAUDE_CODE_OAUTH_TOKEN"
# A setup-token has no expiry, so one is filed a year out:
# nothing tries to refresh it, and a revoked token still shows up as a refused call.
TOKEN_LIFETIME = 365 * 24 * 3600
# A login with less than this left is replaced rather than handed to a turn.
TOKEN_MARGIN = 6 * 3600


def machine_token():
    """This machine's long-lived Claude sign-in, from the environment or machine.env.
    Returned only within this process; the probe never prints it."""
    found = (os.environ.get(TOKEN_NAME) or "").strip()
    if found:
        return found
    try:
        with open(MACHINE_ENV) as handle:
            for line in handle:
                line = line.strip()
                if line.startswith("#") or "=" not in line:
                    continue
                name, value = line.split("=", 1)
                if name.strip() == TOKEN_NAME:
                    return value.strip().strip('"').strip("'")
    except OSError:
        pass
    return ""


def login_state():
    """Whether a `claude -p` here would authenticate, and whether a lapse can be repaired."""
    stored = read_json(CREDENTIALS, {}) or {}
    oauth = stored.get("claudeAiOauth") or {}
    expires = (oauth.get("expiresAt") or 0) / 1000.0
    return {
        "keychain": sys.platform == "darwin",
        "stored_ok": bool(oauth.get("accessToken")) and expires - time.time() > TOKEN_MARGIN,
        "expires": expires,
        "has_token": bool(machine_token()),
    }


def file_login():
    """Files this machine's long-lived token as the stored login when Claude Code has blanked a
    lapsed one. The rest of the file (the connectors' own OAuth) is kept."""
    state = login_state()
    if state["keychain"] or state["stored_ok"] or not state["has_token"]:
        state["filed"] = False
        return state
    stored = read_json(CREDENTIALS, {}) or {}
    oauth = stored.get("claudeAiOauth") or {}
    oauth["accessToken"] = machine_token()
    oauth["expiresAt"] = int((time.time() + TOKEN_LIFETIME) * 1000)
    oauth.setdefault("refreshToken", "")
    stored["claudeAiOauth"] = oauth
    tmp = CREDENTIALS + ".claude-sync.tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        try:
            os.fchmod(handle.fileno(), 0o600)
        except (AttributeError, OSError):  # Windows has no fchmod
            pass
        json.dump(stored, handle)
    os.replace(tmp, CREDENTIALS)
    state = login_state()
    state["filed"] = True
    return state


def probe():
    app = app_dir()
    config = read_json(os.path.join(app, "claude_desktop_config.json"))
    settings = read_json(os.path.join(HOME, ".claude", "settings.json"), {}) or {}
    toggles = read_json(os.path.join(app, "mcp-user-tool-toggles.json"))
    return {
        "os": "win32" if WINDOWS else sys.platform,
        "home": HOME,
        "app_dir": app,
        "servers": None if config is None else (config.get("mcpServers") or {}),
        "toggles": None if toggles is None else (toggles.get("owners") or {}),
        "plugins": {k: v for k, v in (settings.get("enabledPlugins") or {}).items() if v is True},
        "marketplaces": settings.get("extraKnownMarketplaces") or {},
        "hooks": check_hooks(settings),
        "connectors": connectors_from_log(),
        "extensions": extensions(app),
        "app_started": app_started(),
        "login": login_state(),
        "at": time.time(),
    }


def backup(path, stamp):
    base = os.path.join(BACKUP_DIR, os.path.basename(path) + ".")
    if os.path.exists(path) and not os.path.exists(base + stamp):
        os.makedirs(BACKUP_DIR, exist_ok=True)
        shutil.copy2(path, base + stamp)
    old = sorted(glob.glob(glob.escape(base) + "[0-9]*"))
    for extra in old[:-KEEP_BACKUPS]:
        try:
            os.remove(extra)
        except OSError:
            pass


def write_json(path, data, stamp):
    """Writes JSON with the file's own line endings and final newline kept: LF stays LF
    on Windows too, where text mode would have turned every line into CRLF."""
    backup(path, stamp)
    try:
        with open(path, "rb") as handle:
            old = handle.read()
    except OSError:
        old = b"\n"
    eol = "\r\n" if b"\r\n" in old else "\n"
    text = json.dumps(data, indent=2, ensure_ascii=False).replace("\n", eol)
    if old.endswith(b"\n"):
        text += eol
    tmp = path + ".claude-sync.tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as handle:
        handle.write(text)
    os.replace(tmp, path)


def apply(payload):
    """Writes one machine's share of a sync. Each file is read fresh, changed only where the
    payload says, and copied aside first, so a bad write can be undone by hand."""
    stamp = time.strftime("%Y%m%d%H%M%S")
    app = app_dir()
    done = {}

    servers = payload.get("servers")
    if servers:
        path = os.path.join(app, "claude_desktop_config.json")
        config = read_json(path, {}) or {}
        table = config.setdefault("mcpServers", {})
        for name in servers.get("remove", []):
            table.pop(name, None)
        table.update(servers.get("set", {}))
        write_json(path, config, stamp)
        done["servers"] = sorted(table)

    toggles = payload.get("toggles")
    if toggles:
        path = os.path.join(app, "mcp-user-tool-toggles.json")
        data = read_json(path, {"v": 3, "owners": {}}) or {"v": 3, "owners": {}}
        owners = data.setdefault("owners", {})
        for owner, entries in toggles.get("set", {}).items():
            owners[owner] = entries
        write_json(path, data, stamp)
        done["toggles"] = owners

    plugins, hooks = payload.get("plugins"), payload.get("hooks")
    if plugins or hooks:
        path = os.path.join(HOME, ".claude", "settings.json")
        settings = read_json(path, {}) or {}
        if plugins:
            enabled = settings.setdefault("enabledPlugins", {})
            for name in plugins.get("remove", []):
                enabled.pop(name, None)
            enabled.update(plugins.get("set", {}))
            if not enabled:
                settings.pop("enabledPlugins", None)
            for name, entry in (plugins.get("marketplaces") or {}).items():
                settings.setdefault("extraKnownMarketplaces", {}).setdefault(name, entry)
            done["plugins"] = sorted(enabled)
        if hooks:
            changed = 0
            for groups in (settings.get("hooks") or {}).values():
                for group in groups or []:
                    for hook in group.get("hooks") or []:
                        for old, new in hooks.get("replace", []):
                            if old in hook.get("command", ""):
                                hook["command"] = hook["command"].replace(old, new)
                                changed += 1
                            if any(old in a for a in hook.get("args") or []):
                                hook["args"] = [a.replace(old, new) for a in hook["args"]]
                                changed += 1
            done["hooks"] = changed
        write_json(path, settings, stamp)
    return done


CLAUDE_DIR = os.path.join(HOME, ".claude")
SETUP_DIRS = ("skills", "hooks", "output-styles", "commands", "agents")
# The settings that must read the same on every machine. They are compared, never written.
SHARED_SETTINGS = ("attribution", "includeCoAuthoredBy", "outputStyle", "skillOverrides")
# The desktop app syncs this folder itself. Nothing here lists it or writes under it,
# whatever a skip list says.
APP_SKILLS = "skills/synced/"
# The Mac mini's memory notes, copied to the other machines under this folder so a rule kept in a note
# reaches sessions and routines there. On the Mac mini they are read from the folder the payload names.
NOTES_TOP = "memory-notes"


def payload_in():
    """The payload claude_sync.py put at the top of this source, or {}."""
    encoded = globals().get("SETUP_PAYLOAD")
    return json.loads(base64.b64decode(encoded).decode("utf-8")) if encoded else {}


def skipped(rel, skip):
    return rel.startswith(APP_SKILLS) or any(fnmatch.fnmatchcase(rel, pattern) for pattern in skip)


def inside(rel):
    """Where a setup path lives under ~/.claude, or None for one that would leave it or
    reach the app's folder."""
    parts = rel.split("/")
    if not rel or rel.startswith("/") or "\\" in rel or ":" in rel or ".." in parts or rel.startswith(APP_SKILLS):
        return None
    return os.path.join(CLAUDE_DIR, *parts)


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def note_files(notes):
    """The Mac mini's memory notes (the .md files directly in ~/<notes>) as memory-notes/<name> -> info."""
    files, folder = {}, os.path.join(HOME, *notes.split("/"))
    for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        path = os.path.join(folder, name)
        if name.endswith(".md") and os.path.isfile(path):
            info = os.stat(path)
            files[NOTES_TOP + "/" + name] = {"sha": sha256_file(path), "mtime": info.st_mtime,
                                             "mode": info.st_mode & 0o777}
    return files


def setup_files(skip, notes=None):
    """Each file in SETUP_DIRS not skipped, as path under ~/.claude -> sha256, mtime and mode, and
    the notes: from ~/<notes> on the Mac mini, from ~/.claude/memory-notes on a machine they are copied to."""
    files = note_files(notes) if notes else {}
    for top in SETUP_DIRS + (() if notes else (NOTES_TOP,)):
        for folder, dirs, names in os.walk(os.path.join(CLAUDE_DIR, top)):
            rel_dir = os.path.relpath(folder, CLAUDE_DIR).replace("\\", "/")
            dirs[:] = sorted(d for d in dirs if not skipped(rel_dir + "/" + d + "/", skip))
            for name in sorted(names):
                rel, path = rel_dir + "/" + name, os.path.join(folder, name)
                if skipped(rel, skip) or not os.path.isfile(path):
                    continue
                info = os.stat(path)
                files[rel] = {"sha": sha256_file(path), "mtime": info.st_mtime, "mode": info.st_mode & 0o777}
    return files


def claude_sections(text):
    """CLAUDE.md as (heading, piece) in order, joining back to the file byte for byte. Every "# "
    line at column 0 starts a section, even inside an unclosed ```, so a stray fence hides nothing."""
    pieces, heading, chunk, seen = [], None, [], {}
    for line in text.splitlines(True):
        if line.startswith("# "):
            if chunk:
                pieces.append((heading, "".join(chunk)))
            heading, chunk = line[2:].strip(), []
            seen[heading] = seen.get(heading, 0) + 1
            if seen[heading] > 1:
                heading = "%s (%d)" % (heading, seen[heading])
        chunk.append(line)
    if chunk:
        pieces.append((heading, "".join(chunk)))
    return pieces


def section_core(piece):
    """A section as compared: LF line ends, no trailing blank lines."""
    return piece.replace("\r\n", "\n").rstrip()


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


def setup_hooks(settings, skip):
    out = []
    for event, groups in (settings.get("hooks") or {}).items():
        for group in groups or []:
            for hook in group.get("hooks") or []:
                entry = hook_entry(event, group.get("matcher"), hook)
                if not skipped(entry["name"], skip):
                    out.append(entry)
    return out


def mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return None


def setup_list(skip, notes=None):
    path = os.path.join(CLAUDE_DIR, "CLAUDE.md")
    sections = {}
    try:
        with open(path, encoding="utf-8", errors="replace", newline="") as handle:
            text = handle.read()
    except OSError:
        text = ""
    for heading, piece in claude_sections(text):
        if heading is not None:
            core = section_core(piece)
            sections[heading] = {"sha": hashlib.sha256(core.encode("utf-8")).hexdigest(), "text": core}
    settings_path = os.path.join(CLAUDE_DIR, "settings.json")
    settings = read_json(settings_path, {}) or {}
    return {"at": time.time(), "files": setup_files(skip, notes),
            "sections": sections, "hooks": setup_hooks(settings, skip),
            "shared_settings": {key: settings.get(key) for key in SHARED_SETTINGS},
            # Every hook in settings.json, skip list or no, so a check that has to see one the sync
            # never compares (the PC's finish-loop entries, wrapped for Git Bash) reads these.
            "hook_names": [entry["name"] for entry in setup_hooks(settings, [])], "claude_md": text,
            "settings_rest": hashlib.sha256(json.dumps({k: v for k, v in settings.items() if k != "hooks"},
                                                       sort_keys=True).encode("utf-8")).hexdigest(),
            "mtimes": {"CLAUDE.md": mtime(path), "settings.json": mtime(settings_path)}}


def setup_pack(paths, notes=None):
    out = {}
    for rel in paths:
        path = inside(rel)
        if notes and rel.startswith(NOTES_TOP + "/") and "/" not in rel[len(NOTES_TOP) + 1:]:
            path = os.path.join(HOME, *notes.split("/"), rel[len(NOTES_TOP) + 1:])
        if path and os.path.isfile(path):
            with open(path, "rb") as handle:
                out[rel] = base64.b64encode(handle.read()).decode()
    return out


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


ARCHIVE_DIR = os.path.join(CLAUDE_DIR, "state", "claude-sync-archive")
# The archive keeps the newest copies of each file, and none older than this many days.
ARCHIVE_KEEP = 10
ARCHIVE_DAYS = 30
COPY_SUFFIX = re.compile(r"^\.\d{6}(-\d+)?$")


def archive(path, rel, tag, keep=False):
    """Moves a file into ~/.claude/state/claude-sync-archive/<date>/ (or copies it with keep),
    never writing over an earlier copy, then prunes that file's oldest copies."""
    target = os.path.join(ARCHIVE_DIR, tag, *rel.split("/"))
    if os.path.exists(target):
        base, count = target + "." + time.strftime("%H%M%S"), 1
        target = base
        while os.path.exists(target):
            count += 1
            target = "%s-%d" % (base, count)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    if keep:
        shutil.copy2(path, target)
    else:
        shutil.move(path, target)
    prune_archive(rel)


def prune_archive(rel):
    """Removes the archived copies of one file beyond the newest ARCHIVE_KEEP, and any copy
    in a date folder older than ARCHIVE_DAYS, so the archive can't grow without end."""
    copies = []
    for day in os.listdir(ARCHIVE_DIR):
        folder = os.path.join(ARCHIVE_DIR, day, *rel.split("/")[:-1])
        if not re.match(r"^\d{8}$", day) or not os.path.isdir(folder):
            continue
        name = rel.split("/")[-1]
        for found in os.listdir(folder):
            if found == name or (found.startswith(name) and COPY_SUFFIX.match(found[len(name):])):
                suffix = found[len(name):]
                copies.append(((day, suffix[1:7], int(suffix.split("-")[1]) if "-" in suffix else 0),
                               os.path.join(folder, found)))
    copies.sort(reverse=True)
    oldest = time.strftime("%Y%m%d", time.localtime(time.time() - ARCHIVE_DAYS * 86400))
    for index, ((day, _, _), path) in enumerate(copies):
        if index >= ARCHIVE_KEEP or day < oldest:
            os.remove(path)
            folder = os.path.dirname(path)
            while folder != ARCHIVE_DIR and not os.listdir(folder):
                os.rmdir(folder)
                folder = os.path.dirname(folder)


def write_bytes(path, data, mode=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".claude-sync.tmp"
    with open(tmp, "wb") as handle:
        handle.write(data)
    if mode and not WINDOWS:
        os.chmod(tmp, mode)
    os.replace(tmp, path)


def splice_sections(text, wanted, shared):
    """CLAUDE.md with each wanted section replaced in place, or added after the last shared one in
    the Mac mini's order. Machine-only pieces stay byte for byte."""
    eol = "\r\n" if "\r\n" in text else "\n"
    pieces = [[heading, piece] for heading, piece in claude_sections(text)]
    for heading, core in wanted.items():
        core = core.replace("\n", eol)
        for piece in pieces:
            if piece[0] == heading:
                kept = piece[1].rstrip()
                piece[1] = core + piece[1][len(kept):]
                break
        else:
            after = [i for i, piece in enumerate(pieces) if piece[0] in shared]
            at = after[-1] + 1 if after else next((i for i, piece in enumerate(pieces) if piece[0] is not None),
                                                   len(pieces))
            if at < len(pieces):
                pieces.insert(at, [heading, core + eol + eol])
            elif after:
                # The last piece is shared, so the blank line between can go at its end.
                last = pieces[-1][1]
                pieces[-1][1] = last + ("" if last.endswith(eol) else eol) + eol
                pieces.append([heading, core + eol])
            else:
                # No heading at all: only text above. A missing final line break there
                # would change a machine-only piece, and the check before the write stops it.
                pieces.append([heading, core + eol])
    return "".join(piece for _, piece in pieces)


def own_pieces(text, shared):
    """The pieces of CLAUDE.md that belong to this machine alone, in order."""
    return [(heading, piece) for heading, piece in claude_sections(text) if heading not in shared]


def setup_apply(payload):
    """Writes one machine's share of the setup sync: files by rename, replaced and removed files to
    the archive, CLAUDE.md only in the named sections, settings.json only in its hooks block."""
    tag = payload.get("archive") or time.strftime("%Y%m%d")
    # "guard" holds the checks that stopped a write; the Pi raises attention for each.
    done = {"copied": [], "removed": [], "sections": [], "hooks_added": [], "hooks_removed": [], "refused": [],
            "guard": []}
    for rel, spec in sorted((payload.get("files") or {}).items()):
        path = inside(rel)
        if path is None:
            done["refused"].append([rel, "not a path under ~/.claude this may write"])
            continue
        # The old file is copied to the archive and stays in place until the new one is
        # renamed over it, so the path never goes missing, even if the run is cut off.
        try:
            if os.path.isfile(path):
                archive(path, rel, tag, keep=True)
            write_bytes(path, base64.b64decode(spec["b64"]), spec.get("mode"))
        except OSError as error:  # a file in use on Windows, for one; the rest still go
            done["refused"].append([rel, "couldn't write it: %s" % error])
            continue
        done["copied"].append(rel)

    wanted = payload.get("sections") or {}
    if wanted:
        path = os.path.join(CLAUDE_DIR, "CLAUDE.md")
        try:
            with open(path, encoding="utf-8", newline="") as handle:
                text = handle.read()
        except FileNotFoundError:
            text = ""
        except (OSError, UnicodeDecodeError) as error:
            text = None
            done["refused"].append(["CLAUDE.md", "couldn't read it as text: %s" % error])
        shared = set(payload.get("shared") or wanted)
        new = None if text is None else splice_sections(text, wanted, shared)
        if new is not None and own_pieces(new, shared) != own_pieces(text, shared):
            # The new file must hold every one of this machine's own sections, byte for byte
            # and in the same order, or nothing is written.
            done["guard"].append("CLAUDE.md: the new file would change this machine's own sections, so it wasn't written")
            new = None
        if new is not None:
            if os.path.isfile(path):
                archive(path, "CLAUDE.md", tag, keep=True)
            write_bytes(path, new.encode("utf-8"))
            done["sections"] = sorted(wanted)

    # Hooks change before any script is archived, so no hook is ever left naming a script
    # that has gone: a missing script exits 2, and Claude Code reads that as "block".
    settings_path = os.path.join(CLAUDE_DIR, "settings.json")
    adds, drops = payload.get("hooks_add") or [], set(payload.get("remove_hooks") or [])
    if adds or drops:
        change_hooks(settings_path, adds, drops, done)

    # A script any remaining hook names stays. If settings.json can't be read, every one stays.
    current = read_json(settings_path, {})
    commands = [hook.get("command", "") + " " + " ".join(hook.get("args") or [])
                for groups in ((current if isinstance(current, dict) else {}).get("hooks") or {}).values()
                for group in groups or [] for hook in group.get("hooks") or []]
    for rel in payload.get("remove_files") or []:
        path = inside(rel)
        if path is None or not os.path.isfile(path):
            continue
        if not isinstance(current, dict) or any(os.path.basename(path) in command for command in commands):
            done["refused"].append([rel, "a hook may still run it, so it stays"])
            continue
        archive(path, rel, tag)
        done["removed"].append(rel)
        folder = os.path.dirname(path)
        while folder != CLAUDE_DIR and os.path.basename(folder) not in SETUP_DIRS + (NOTES_TOP,) \
                and not os.listdir(folder):
            os.rmdir(folder)  # an empty folder left by the move, nothing in it
            folder = os.path.dirname(folder)
    return done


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
    write_json(path, settings, time.strftime("%Y%m%d%H%M%S"))
    problem = settings_problem(path, before, missing_before)
    if problem:
        write_bytes(path, raw)
        done["guard"].append("settings.json: %s, so the copy from before the change was put back" % problem)
        done["hooks_added"], done["hooks_removed"] = [], []


def idle_minutes():
    """Minutes since anyone touched the console session, from `query user`."""
    try:
        out = subprocess.run(["query", "user"], capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    for line in out.splitlines()[1:]:
        fields = line.split()
        if "console" not in fields:
            continue
        idle = fields[fields.index("console") + 3] if len(fields) > fields.index("console") + 3 else "none"
        if idle in ("none", "."):
            return 0
        days, _, rest = idle.rpartition("+")
        hours, _, minutes = rest.rpartition(":")
        try:
            return int(days or 0) * 1440 + int(hours or 0) * 60 + int(minutes)
        except ValueError:
            return None
    return 10 ** 6  # nobody signed in at the console


def mac_idle_minutes():
    """Minutes since the Mac's keyboard or mouse was touched, from the HID system."""
    try:
        out = subprocess.run(["ioreg", "-c", "IOHIDSystem"], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    found = re.search(r'"HIDIdleTime" = (\d+)', out)
    return int(found.group(1)) // 60_000_000_000 if found else None


def recent_transcript_minutes():
    """Minutes since any Claude Code session here wrote to its transcript. A session driven by phone
    leaves the keyboard idle, so idle time alone would let a restart cut it off."""
    newest = 0.0
    root = os.path.join(HOME, ".claude", "projects")
    try:
        projects = list(os.scandir(root))
    except OSError:
        return None
    for project in projects:
        if not project.is_dir():
            continue
        try:
            for entry in os.scandir(project.path):
                if entry.name.endswith(".jsonl"):
                    newest = max(newest, entry.stat().st_mtime)
        except OSError:
            continue
    return None if not newest else (time.time() - newest) / 60


def busy_sessions():
    """Code sessions that used more than a second of CPU over a twenty-second look."""
    if WINDOWS:
        sample = ("$s = @{}; Get-Process claude -ErrorAction SilentlyContinue | Where-Object { $_.Path -like '*claude-code*' } | "
                  "ForEach-Object { $s[$_.Id] = $_.CPU }; Start-Sleep 20; $busy = 0; "
                  "Get-Process claude -ErrorAction SilentlyContinue | Where-Object { $_.Path -like '*claude-code*' } | "
                  "ForEach-Object { if ($s.ContainsKey($_.Id) -and ($_.CPU - $s[$_.Id]) -gt 1) { $busy++ } }; $busy")
        try:
            return int((powershell(sample) or "0").strip().splitlines()[-1])
        except (ValueError, IndexError):
            return 0
    before = {pid: cpu for pid, _, cpu, command in mac_processes() if "/claude-code/" in command}
    time.sleep(20)
    after = {pid: cpu for pid, _, cpu, command in mac_processes() if "/claude-code/" in command}
    return sum(1 for pid, cpu in after.items() if pid in before and cpu - before[pid] > 1)


def quiet(min_idle):
    """Why the app can't be restarted right now, or None when nobody would notice."""
    idle = idle_minutes() if WINDOWS else mac_idle_minutes()
    if idle is None or idle < min_idle:
        return "someone is using the machine (idle %s min)" % idle
    written = recent_transcript_minutes()
    if written is not None and written < min_idle / 2:
        return "a Claude session wrote %d min ago" % written
    if busy_sessions():
        return "a Code session is working"
    return None


def stop_app():
    if WINDOWS:
        powershell("Get-Process Claude -ErrorAction SilentlyContinue | Where-Object { $_.Path -like '*\\WindowsApps\\Claude_*' "
                   "-or $_.Path -like '*claude-code*' } | Stop-Process -Force; Start-Sleep 5")
        return app_started() is None
    pids = [pid for pid, _, _, command in mac_processes() if command.endswith(MAC_APP)]
    for pid in pids:
        try:
            os.kill(pid, 15)  # the app quits cleanly on SIGTERM, as it does from the menu
        except OSError:
            pass
    for _ in range(30):
        if app_started() is None:
            return True
        time.sleep(1)
    for pid in pids:
        try:
            os.kill(pid, 9)
        except OSError:
            pass
    time.sleep(2)
    return app_started() is None


def start_app():
    if WINDOWS:
        # A process started over ssh lands in session 0, where nobody can see it, so the
        # launch goes through a one-off scheduled task in the signed-in user's session.
        powershell(
            "$app = (Get-StartApps | Where-Object { $_.Name -eq 'Claude' } | Select-Object -First 1).AppID; "
            "$a = New-ScheduledTaskAction -Execute 'explorer.exe' -Argument ('shell:AppsFolder\\' + $app); "
            "$p = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive; "
            "Register-ScheduledTask -TaskName 'ClaudeSyncRelaunch' -Action $a -Principal $p -Force | Out-Null; "
            "Start-ScheduledTask -TaskName 'ClaudeSyncRelaunch'; Start-Sleep 20; "
            "Unregister-ScheduledTask -TaskName 'ClaudeSyncRelaunch' -Confirm:$false", timeout=180)
    else:
        subprocess.run(["open", "-g", "-a", "Claude"], capture_output=True, timeout=60)
        for _ in range(30):
            if app_started() is not None:
                break
            time.sleep(1)
    return app_started() is not None


def apply_app(payload, min_idle):
    """Writes the app's own files, which only works while the app is closed (a running app writes
    its copy back within seconds). An open app is restarted only when nobody would notice."""
    if app_started() is None:
        return {"applied": True, "done": apply(payload)}
    why = quiet(min_idle)
    if why:
        return {"applied": False, "why": why}
    if not stop_app():
        return {"applied": False, "why": "the app didn't close"}
    done = apply(payload)
    return {"applied": True, "restarted": start_app(), "done": done}


def main(argv):
    mode = argv[0] if argv else "probe"
    if mode == "probe":
        result = probe()
    elif mode == "apply":
        result = apply(json.loads(base64.b64decode(argv[1]).decode("utf-8")))
    elif mode == "apply-app":
        result = apply_app(json.loads(base64.b64decode(argv[2]).decode("utf-8")), int(argv[1]))
    elif mode == "quiet":
        result = {"why": quiet(int(argv[1]) if len(argv) > 1 else 60)}
    elif mode == "file-login":
        result = file_login()
    elif mode == "setup-list":
        result = setup_list(payload_in().get("skip") or [], payload_in().get("notes"))
    elif mode == "setup-pack":
        result = setup_pack(payload_in().get("paths") or [], payload_in().get("notes"))
    elif mode == "setup-apply":
        result = setup_apply(payload_in())
    else:
        sys.stderr.write("usage: probe.py probe | apply <b64json> | apply-app <minutes> <b64json> | "
                         "quiet [minutes] | file-login | setup-list | setup-pack | setup-apply\n")
        return 64
    sys.stdout.write("@claude-sync " + json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
