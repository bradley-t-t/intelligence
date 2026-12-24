#!/usr/bin/env python3
"""Run a swarm of small tasks on the local model the PC serves, several at a time.

    locust.py run <tasks.json>             check the tasks, then work every open one
    locust.py watch <run>                  print each event as it happens, until the swarm ends
    locust.py take <run> <id>...           mark passed work reviewed, and put it into the repo if there is one
    locust.py again <run> <id> "<why>"     send a passed or failed task back; run <run> works it
    locust.py status [<run>]               the tasks of one run, or every run on this machine
    locust.py guard                        the hook SKILL.md carries: keeps the session that runs the swarm from doing its work
    locust.py quotes <file> <least>        a check for notes: every line starting "> " is in what the commands printed
    locust.py ask [--for <routine>] "<question>" [<file>...]   read long text (the files, or what is piped in) and
                                           print short notes with checked quotes
    locust.py ask --again <run> "<what was missing>" [<part>...]   the same question once more, with that added,
                                           on the parts named or on all of them

tasks.json:
    {"name": "one-word-name", "goal": "...", "repo": "/path/to/a/git/worktree", "width": 1,
     "tasks": [{"id": "a", "brief": "...", "owns": ["src/a.js"], "check": "node --check src/a.js"}]}
With no repo, a task lists "inputs" (files copied into its empty folder) and "owns" names what it
writes there; finished files are in <run>/results/<id>/.
A task may list "commands" its worker can run: ["git log --oneline -20", "gh issue view * --repo me/app"].
"for" names the routine whose turn started the run, so its use can be counted.
A * stands for one plain word the worker picks, never an option. What a command printed is kept in
<run>/output/<id>/, and the check finds that folder in LOCUST_OUTPUT.

Each worker is Claude Code headless against the local model, in its own copy of the files. It can
read and edit in that copy, run the commands its task lists and nothing else: no shell, no web, no
connectors. This script runs the check, never the worker. Runs are kept in ~/Locust, where Disk Upkeep caps them.
Standard library only; runs on the Mac, the Pi and the PC."""
import base64
import concurrent.futures
import contextlib
import difflib
import fnmatch
import hashlib
import json
import os
import random
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path.home() / "Locust"               # never under ~/.claude: Claude Code refuses every edit there
HISTORY = ROOT / "history.jsonl"
HISTORY_LINES = 100
ASKS, ASKS_LINES = ROOT / "asks.jsonl", 3000      # apart from the history, which a day of asks would push out
PART_CHARS, PART_LINES, LINE_MAX, PARTS_MAX = 24000, 1500, 1800, 12      # the model reads one in about two minutes
ASK_TRIES, QUOTES_MAX, QUOTE_CHARS, NOTHING = 2, 6, 400, "NOTHING HERE"
ASK_BUSY_MAX = 1          # a read started beside two or more other conversations queues behind them for longer than
                          # the hook's 450 seconds, and is cut when the hook gives up on it (2026-12-24)
WINDOWS = os.name == "nt"
PC_SSH, MODEL_PORT = "trentons-desktop", 10100
WIDTH, WIDTH_MAX = 1, 1   # the server's other two places are for a routine and the owner's chats
TRIES = 3                 # a check that fails is shown to the next try
TRY_S, CHECK_S = 900, 300  # the model reads about 60 tokens a second and writes about 5
STEPS_MAX, SAME_STEP_MAX, REFUSED_MAX = 25, 4, 4
BRIEF_MAX = 6000          # the model holds 64K tokens, and it has to read the files as well
CONTEXT = 60000
TOOLS = ["Read", "Edit", "Write", "Glob", "Grep"]
COMMAND_S, SHOWN_MAX, KEPT_MAX = 60, 6000, 2_000_000   # a longer output is read from its file, in parts
NOT_LISTED = "That is not one of your commands."
PLAIN_WORD = r"(?!-)(?!.*\.\.)[A-Za-z0-9._/:@=,+#-]+"      # nothing a shell on the far side of ssh would act on
RUNS_ANYTHING = {"sh", "bash", "zsh", "cmd", "powershell", "pwsh", "python", "python3", "node", "perl", "ruby", "osascript",
                 "env", "xargs", "eval", "exec", "nohup", "npx", "claude"}
CHANGES_THINGS = {"sudo", "rm", "rmdir", "mv", "dd", "del", "kill", "pkill", "reboot", "shutdown", "push", "merge", "commit",
                  "reset", "delete", "close", "reopen", "create", "edit", "comment", "publish", "deploy", "crontab",
                  "systemctl", "launchctl", "post", "put", "patch"}
API_SENDS = {"-f", "-F", "--field", "--raw-field", "--input"}      # any of these turns `gh api` from a read into a write
SYSTEM = """You are a worker that finishes one small task in the current folder, alone. Nobody answers questions.
- Your tools read, search, write and edit files in this folder. There is no shell and no web.%s
- Read a file before you edit it. Use paths relative to this folder.
- Change only the files the task says you own. Change only what it asks for, and keep the style of the file.
- A path a tool refuses is off limits. Leave that part undone, say so at the end, and go on. Never look for another way in.
- Make the change with the tools. Describing it does nothing.
- A script checks the files when you stop, so stop only once they are right.
- End with one or two plain sentences: what you changed, and anything you could not do."""
WITH_COMMANDS = """
- The tool `run` runs one command from the task's list, written out in full. No pipes, no chaining, no added options.
- It shows the start of what the command printed and names a file that holds all of it. Read or search that file for the rest.
- Run the commands before you write anything. Report only what one really printed. If one fails, say so; never guess what it would have said."""

printing = threading.Lock()


def die(why):
    sys.exit("locust: " + why)


def git(repo, *args, data=None, ok=(0,)):
    p = subprocess.run(["git", "-C", str(repo), *args], input=data, capture_output=True)
    if p.returncode not in ok:
        raise RuntimeError("git %s: %s" % (args[0], p.stderr.decode(errors="replace").strip()[-400:]))
    return p.stdout


# ---- the model ----

class Model:
    """The way to the model: direct on the PC, an SSH tunnel anywhere else."""

    def __init__(self, stop):
        self.port, self.tunnel, self.id, self.lock, self.stop = MODEL_PORT, None, "", threading.Lock(), stop

    def answers(self):
        try:
            r = urllib.request.Request("http://127.0.0.1:%d/inference/v1/models" % self.port,
                                       headers={"Authorization": "Bearer local"})
            with urllib.request.urlopen(r, timeout=5) as f:
                ids = [m["id"] for m in json.load(f).get("data", [])]
            self.id = ids[0] if ids else ""
            return bool(self.id)
        except (OSError, ValueError):
            return False

    def busy(self):
        """How many conversations the server is working on now; 0 when it will not say."""
        try:
            r = urllib.request.Request("http://127.0.0.1:%d/inference/slots" % self.port,
                                       headers={"Authorization": "Bearer local"})
            with urllib.request.urlopen(r, timeout=5) as f:
                return sum(1 for s in json.load(f) if s.get("is_processing"))
        except (OSError, ValueError, TypeError, AttributeError):
            return 0

    def open(self):
        if WINDOWS or (self.tunnel and self.tunnel.poll() is None):
            return
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.tunnel = subprocess.Popen(
            ["ssh", "-N", "-o", "BatchMode=yes", "-o", "ExitOnForwardFailure=yes", "-o", "ConnectTimeout=20",
             "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3",
             "-L", "127.0.0.1:%d:127.0.0.1:%d" % (self.port, MODEL_PORT), PC_SSH],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def start(self):
        """The model's server on the PC, as a process that outlives the connection that started it."""
        ps = "; ".join([
            '$cmd="cmd.exe /c `"$env:USERPROFILE\\.claude\\skills\\locust\\serve-model.cmd`""',
            "Invoke-CimMethod -ClassName Win32_Process -MethodName Create "
            "-Arguments @{CommandLine=$cmd; CurrentDirectory=$env:USERPROFILE} | Out-Null"])
        cmd = ["powershell", "-NoProfile", "-EncodedCommand", base64.b64encode(ps.encode("utf-16le")).decode()]
        if not WINDOWS:
            cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", PC_SSH, " ".join(cmd)]
        return subprocess.run(cmd, capture_output=True, timeout=90).returncode == 0

    def ready(self):
        """True once the model answers, starting it when it is off."""
        with self.lock:
            for attempt in range(2):
                self.open()
                for _ in range(20 if attempt == 0 else 220):
                    if self.stop.is_set():
                        return False
                    if self.answers():
                        return True
                    if self.tunnel and self.tunnel.poll() is not None:
                        self.open()
                    time.sleep(1)
                if attempt == 0 and not self.start():
                    return False
            return False

    def close(self):
        if self.tunnel:
            self.tunnel.kill()


# ---- one run ----

class Run:
    def __init__(self, folder):
        self.dir = Path(folder)
        self.plan = json.loads((self.dir / "tasks.json").read_text(encoding="utf-8"))
        self.tasks = {t["id"]: t for t in self.plan["tasks"]}
        self.repo = self.plan.get("repo")
        self.ask = bool(self.plan.get("ask"))
        self.lock, self.saving = threading.Lock(), threading.Lock()
        f = self.dir / "state.json"
        self.state = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
        for i in self.tasks:
            self.state.setdefault(i, {"status": "open", "tries": 0, "note": ""})

    def save(self, task_id=None, **new):
        """Change one task. The session takes and sends back work while the runner is going, so the file
        is read again under a lock and nobody writes over another's change."""
        held, path = self.dir / "state.lock", self.dir / "state.json"
        with self.saving:
            for _ in range(200):
                try:
                    os.close(os.open(held, os.O_CREAT | os.O_EXCL))
                    break
                except (FileExistsError, PermissionError):      # Windows says the second while it is being removed
                    time.sleep(0.05)                # ten seconds at most: a lock older than that was left by a crash
            try:
                if path.exists():
                    self.state.update(json.loads(path.read_text(encoding="utf-8")))
                if task_id:
                    self.state[task_id].update(new)
                tmp = self.dir / "state.tmp"
                tmp.write_text(json.dumps(self.state, indent=1), encoding="utf-8")
                os.replace(tmp, path)
            finally:
                held.unlink(missing_ok=True)

    def count(self, *statuses):
        return sum(s["status"] in statuses for s in self.state.values())

    def say(self, line):
        with printing:
            if not self.ask:
                print(line, flush=True)
            with open(self.dir / "events.log", "a", encoding="utf-8") as f:
                f.write(line + "\n")


def find(name):
    folder = ROOT / name
    if not (folder / "tasks.json").exists():
        die("no run called %s. `status` lists them." % name)
    return Run(folder)


def problems(plan):
    """What is wrong with the tasks before any model sees them."""
    bad, owners, ids = [], {}, set()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,50}", plan.get("name", "")):
        bad.append("name must be lowercase words joined by dashes")
    for t in plan.get("tasks") or bad.append("there are no tasks") or []:
        i = str(t.get("id", ""))
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,50}", i) or i in ids:
            bad.append("id %r is missing, repeated or not lowercase words joined by dashes" % i)
        ids.add(i)
        for key in ("brief", "check", "owns"):
            if not t.get(key):
                bad.append("%s has no %s" % (i, key))
        if len(t.get("brief", "")) > BRIEF_MAX:
            bad.append("%s has a brief over %d characters: split it" % (i, BRIEF_MAX))
        for p in t.get("owns") or []:
            if os.path.isabs(p) or ".." in Path(p).parts:
                bad.append("%s owns %s, which is not a path inside its folder" % (i, p))
            elif any(part.startswith(".") for part in Path(p).parts):
                bad.append("%s owns %s, a hidden file, which a worker is refused" % (i, p))
            if plan.get("repo"):
                for q, other in owners.items():
                    if fnmatch.fnmatch(p, q) or fnmatch.fnmatch(q, p):
                        bad.append("%s and %s both own %s" % (other, i, p))
                owners[p] = i
        bad += ["%s: %s" % (i, why) for c in t.get("commands") or [] for why in command_problems(c)]
        for p in t.get("inputs") or []:
            if not Path(p).expanduser().is_file():
                bad.append("%s has an input that is not a file: %s" % (i, p))
    if plan.get("repo"):
        try:
            if git(plan["repo"], "status", "--porcelain", "--untracked-files=no").strip():
                bad.append("the repo has uncommitted changes, which the workers would not see: commit them first")
        except (RuntimeError, OSError) as e:
            bad.append(str(e))
    return bad


# ---- the commands a worker may run ----

def words(command):
    try:
        return shlex.split(command)
    except ValueError:
        return []


def program(word):
    return re.sub(r"\.(exe|cmd|bat)$", "", re.split(r"[/\\]", word)[-1].lower())


def command_problems(command):
    """Why a listed command is too open to hand to a worker."""
    parts = words(command) if isinstance(command, str) else []
    if not parts:
        return ["%r is not a command" % (command,)]
    flat = [w for p in parts for w in re.findall(r"[^\s;|&()`$]+", p)]     # sees inside a quoted command for ssh too
    bad = ["`%s` changes things (%s), which stays with the session" % (command, w)
           for w in flat if program(w) in CHANGES_THINGS]
    if "api" in parts and any(p.split("=")[0] in API_SENDS for p in parts):
        bad.append("`%s` sends data, which stays with the session" % command)
    if any("*" in p for p in parts):
        far = []
        if program(parts[0]) == "ssh":
            far = [p for p in parts[1:] if not p.startswith("-")][1:]
        if "*" in parts[0] or (far and "*" in far[0]) or any(program(w) in RUNS_ANYTHING for w in flat):
            bad.append("`%s` lets the worker pick what runs: write that part out" % command)
        if any("*" in p and p.startswith("-") for p in parts):
            bad.append("`%s` lets the worker finish an option: write it out" % command)
    return bad


def allowed(command, listed):
    """The words to run, when the command matches a listed one word for word, or None."""
    asked = words(command)
    for pattern in listed:
        want = words(pattern)
        if len(want) == len(asked) and all(
                re.fullmatch(".*".join(map(re.escape, w.split("*"))), a) and re.fullmatch(PLAIN_WORD, a) if "*" in w else w == a
                for w, a in zip(want, asked)):
            return asked
    return None


def run_command(run, task, command):
    """What the worker is shown. The whole output is kept twice: one for it to read, one it cannot reach."""
    argv = allowed(command, task["commands"])
    if not argv:
        return NOT_LISTED + " Yours are:\n" + "\n".join(task["commands"])
    try:
        p = subprocess.run([shutil.which(argv[0]) or argv[0], *argv[1:]], stdin=subprocess.DEVNULL, timeout=COMMAND_S,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        code, text = p.returncode, p.stdout[:KEPT_MAX].decode(errors="replace")
    except subprocess.TimeoutExpired:
        return "It ran past %d seconds and was stopped." % COMMAND_S
    except OSError as e:
        return "It could not start: %s" % e
    kept, seen = run.dir / "output" / task["id"], run.dir / "seen" / task["id"]
    kept.mkdir(parents=True, exist_ok=True)
    seen.mkdir(parents=True, exist_ok=True)
    name = "%02d-%s.txt" % (len(list(kept.iterdir())) + 1, re.sub(r"[^a-z0-9]+", "-", command.lower()).strip("-")[:50])
    (kept / name).write_text("$ %s\nexit %d\n%s" % (command, code, text), encoding="utf-8")
    (seen / name).write_text(text, encoding="utf-8")
    more = "" if len(text) <= SHOWN_MAX else "\n[cut here: the file has %d characters in %d lines]" % (
        len(text), text.count("\n") + 1)
    return "exit %d. All of it is in %s\n%s%s" % (code, seen / name, text[:SHOWN_MAX], more)


def cmd_serve(name, i):
    """The `run` tool, as an MCP server a worker talks to over stdin and stdout."""
    run = find(name)
    for line in sys.stdin:
        try:
            ask = json.loads(line)
        except ValueError:
            continue
        if "id" not in ask:
            continue
        method, reply = ask.get("method"), {}
        if method == "initialize":
            reply = {"protocolVersion": ask["params"]["protocolVersion"], "capabilities": {"tools": {}},
                     "serverInfo": {"name": "locust", "version": "1"}}
        elif method == "tools/list":
            reply = {"tools": [{"name": "run", "description": "Run one command from the task's list.",
                                "_meta": {"anthropic/alwaysLoad": True}, "inputSchema": {
                "type": "object", "properties": {"command": {"type": "string", "description": "The command, in full"}},
                "required": ["command"]}}]}
        elif method == "tools/call":
            said = run_command(run, run.tasks[i], str(ask["params"].get("arguments", {}).get("command", "")))
            reply = {"content": [{"type": "text", "text": said}]}
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": ask["id"], "result": reply}) + "\n")
        sys.stdout.flush()


def plain(text):            # bold marks and backticks are how a ticket is set, not what it says
    return " ".join(re.sub(r"[*`]", "", text).split())


def quoted(notes, texts):
    """The different quotes in some notes, and those of them that are in none of the texts."""
    quotes = {plain(q[2:]) for q in notes.splitlines() if q.startswith("> ") and q[2:].strip()}
    return quotes, sorted(q for q in quotes if not any(q in text for text in texts))


def cmd_quotes(path, least):
    """Passes when the file has enough quotes and the worker's commands really printed each one."""
    folder = os.environ.get("LOCUST_OUTPUT") or die("quotes runs as a task's check")
    notes = Path(path)
    quotes, missing = quoted(notes.read_text(encoding="utf-8") if notes.exists() else "",
                             [plain(p.read_text(encoding="utf-8")) for p in sorted(Path(folder).glob("*.txt"))])
    if len(quotes) < int(least):
        die("%s has %d different quotes and needs %s. A quote is a line starting with \"> \"." % (path, len(quotes), least))
    if missing:
        die("no command printed these, so copy the exact text instead:\n" + "\n".join("> " + q for q in missing[:10]))
    print("%d quotes, all of them printed by a command" % len(quotes))


# ---- one task ----

def digest(folder):
    return {p.relative_to(folder).as_posix(): hashlib.sha1(p.read_bytes()).hexdigest()
            for p in folder.rglob("*") if p.is_file() and ".git" not in p.relative_to(folder).parts}


def remove_copy(run, work):
    if run.repo:
        git(run.repo, "worktree", "remove", "--force", str(work), ok=(0, 128))
    shutil.rmtree(work, ignore_errors=True)
    if run.repo:
        git(run.repo, "worktree", "prune")


def make_copy(run, task):
    """The task's own copy of the files, as they were when the run started."""
    work = run.dir / "work" / task["id"]
    with run.lock:              # git takes one worktree command at a time
        remove_copy(run, work)
        work.parent.mkdir(parents=True, exist_ok=True)
        if run.repo:
            git(run.repo, "worktree", "add", "--detach", str(work), run.plan["base"])
        else:
            work.mkdir()
            for p in task.get("inputs") or []:
                shutil.copy2(Path(p).expanduser(), work)
    return work


def check(run, task, work):
    """(passed, what it printed). LOCUST_REPO is the real checkout, for its installed packages; LOCUST_OUTPUT
    holds what the worker's commands really printed."""
    env = {**os.environ, "LOCUST_REPO": str(run.repo or ""), "LOCUST_OUTPUT": str(run.dir / "output" / task["id"])}
    shell = {} if WINDOWS else {"executable": "/bin/bash"}
    try:
        p = subprocess.run(task["check"], shell=True, cwd=work, env=env, stdin=subprocess.DEVNULL, timeout=CHECK_S,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **shell)
    except subprocess.TimeoutExpired:
        return False, "the check ran past %d seconds" % CHECK_S
    return p.returncode == 0, p.stdout.decode(errors="replace").strip()[-2500:] or "exit %d" % p.returncode


def put_back_strays(run, task, work, before):
    """Undo every change outside the files the task owns. Returns (changed files, strays)."""
    after = digest(work)
    changed = sorted(p for p in {*before, *after} if before.get(p) != after.get(p))
    strays = [p for p in changed if not any(fnmatch.fnmatch(p, o) for o in task["owns"])]
    inputs = {Path(p).name: Path(p).expanduser() for p in task.get("inputs") or []}
    for p in strays:
        if p not in before:
            (work / p).unlink()
        elif run.repo:
            git(work, "checkout", "HEAD", "--", p)
        else:
            shutil.copy2(inputs[p], work / p)
    return [p for p in changed if p not in strays], strays


def claude():
    local = Path.home() / ".local" / "bin" / ("claude.exe" if WINDOWS else "claude")
    return str(local) if local.exists() else shutil.which("claude") or die("Claude Code is not installed here")


running = {}              # task id -> its process


def work_once(run, task, work, model, prompt):
    """One worker, start to finish. Returns (what went wrong or "", its last words, its steps)."""
    origin = "http://127.0.0.1:%d/inference" % model.port
    keep = ("HOME", "USER", "LOGNAME", "PATH", "LANG", "TMPDIR", "TEMP", "TMP", "USERPROFILE", "SYSTEMROOT",
            "SYSTEMDRIVE", "APPDATA", "LOCALAPPDATA", "COMSPEC", "PATHEXT", "PROGRAMFILES")
    env = {k: v for k, v in os.environ.items() if k.upper() in keep}
    env.update({
        "CLAUDE_CONFIG_DIR": str(run.dir / "agent"), "ANTHROPIC_BASE_URL": origin, "ANTHROPIC_AUTH_TOKEN": "local",
        "ANTHROPIC_API_KEY": "", "ANTHROPIC_MODEL": model.id, "ANTHROPIC_DEFAULT_HAIKU_MODEL": model.id,
        "ANTHROPIC_DEFAULT_SONNET_MODEL": model.id, "ANTHROPIC_DEFAULT_OPUS_MODEL": model.id,
        "CLAUDE_CODE_AUTO_COMPACT_WINDOW": str(CONTEXT), "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "8192",
        # No thinking: left to think, workers spent whole tries on it. The server
        # thinks unless told not to, and refuses an effort setting beside that.
        "CLAUDE_CODE_EXTRA_BODY": json.dumps({"thinking": {"type": "disabled"}}), "CLAUDE_CODE_EFFORT_LEVEL": "unset",
        "MAX_THINKING_TOKENS": "0",
        "ENABLE_TOOL_SEARCH": "false", "MCP_CONNECTION_NONBLOCKING": "false",    # `run` is there from the first step
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
        "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_DISABLE_OFFICIAL_MARKETPLACE_AUTOINSTALL": "1",
        "DISABLE_AUTOUPDATER": "1"})
    args = [claude(), "-p", "--output-format", "stream-json", "--verbose", "--no-session-persistence",
            "--restricted", "--setting-sources", "", "--strict-mcp-config", "--disable-slash-commands", "--model", model.id,
            "--system-prompt", SYSTEM % (WITH_COMMANDS if task.get("commands") else ""),
            "--permission-mode", "acceptEdits", "--tools", ",".join(TOOLS)]
    if task.get("commands"):
        seen = run.dir / "seen" / task["id"]
        seen.mkdir(parents=True, exist_ok=True)
        server = {"command": sys.executable, "args": [str(Path(__file__).resolve()), "serve", run.dir.name, task["id"]]}
        args += ["--add-dir", str(seen), "--mcp-config", json.dumps({"mcpServers": {"locust": server}}),
                 "--allowedTools", "mcp__locust__run"]
    proc = subprocess.Popen(args, cwd=work, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    running[task["id"]] = proc
    trouble, last, steps, same, refused, step_before, errors = "", "", 0, 0, 0, None, []
    spent, total = {}, None      # tokens read and written: the worker's own total, or its steps added up when it was ended
    late = threading.Event()
    timer = threading.Timer(TRY_S, lambda: (late.set(), proc.kill()))
    timer.start()
    reader = threading.Thread(target=lambda: errors.append(proc.stderr.read()[-600:]), daemon=True)
    reader.start()
    began, trail = time.time(), run.dir / "steps" / (task["id"] + ".log")
    trail.parent.mkdir(exist_ok=True)

    def note_step(what):
        with open(trail, "a", encoding="utf-8") as f:
            f.write("%4d s  %s\n" % (time.time() - began, " ".join(what.split())[:300]))
    note_step("a try begins")
    try:
        proc.stdin.write(prompt)
        proc.stdin.close()
        for line in proc.stdout:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if e.get("type") == "assistant":
                u = e["message"].get("usage") or {}
                spent[e["message"].get("id")] = (sum(u.get(k) or 0 for k in (
                    "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")), u.get("output_tokens") or 0)
                for c in e["message"].get("content", []):
                    note_step("%s %s" % (c.get("type"), c.get("text") or c.get("thinking") or json.dumps(c.get("input", ""))))
                    if c.get("type") != "tool_use":
                        continue
                    step = c["name"] + json.dumps(c["input"], sort_keys=True)
                    same = same + 1 if step == step_before else 1
                    step_before, steps = step, steps + 1
                    if same >= SAME_STEP_MAX:
                        trouble = "it repeated the same step %d times" % same
                    elif steps >= STEPS_MAX:
                        trouble = "it took %d steps without finishing" % steps
                    if trouble:
                        proc.kill()
            elif e.get("type") == "user":
                said = json.dumps(e["message"].get("content"))
                note_step("result " + said)
                refused += "requested permissions" in said or "--restricted confines" in said or NOT_LISTED in said
                if refused >= REFUSED_MAX and not trouble:
                    trouble = "it kept trying paths or commands it is refused"
                    proc.kill()
            elif e.get("type") == "result":
                last = str(e.get("result") or "")
                u = e.get("usage") or {}
                total = (sum(u.get(k) or 0 for k in (
                    "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")), u.get("output_tokens") or 0)
                if e.get("is_error"):
                    trouble = trouble or "the worker failed: " + last[-300:]
        code = proc.wait()
        reader.join(5)
    except OSError as e:
        code, trouble = proc.wait(), trouble or str(e)
    finally:
        timer.cancel()
        running.pop(task["id"], None)
        read, wrote = total or (sum(a for a, _ in spent.values()), sum(b for _, b in spent.values()))
        was = run.state[task["id"]]
        run.save(task["id"], tokens_in=was.get("tokens_in", 0) + read, tokens_out=was.get("tokens_out", 0) + wrote)
    if late.is_set():
        trouble = "it ran past %d minutes" % (TRY_S // 60)
    elif code and not trouble:
        trouble = "the worker stopped with exit %d: %s" % (code, "".join(errors).strip()[-300:])
    return trouble, last, steps


def finish(run, task, work, files, last):
    """Keep the passed work: a patch for a repo, the files themselves without one."""
    out = run.dir / "results"
    out.mkdir(exist_ok=True)
    i = task["id"]
    (out / (i + ".md")).write_text(last + "\n", encoding="utf-8")
    if run.repo:
        git(work, "add", "-A", "-f", "--", *files)
        (out / (i + ".patch")).write_bytes(git(work, "diff", "--cached", "--binary", "HEAD"))
        return
    shutil.rmtree(out / i, ignore_errors=True)
    for p in files:
        if (work / p).exists():
            (out / i / p).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(work / p, out / i / p)


@contextlib.contextmanager
def a_place():
    """One of the card's WIDTH places. Every run on one machine shares them, so two routines at once queue here
    and not inside a try that is being timed."""
    if WINDOWS:
        yield
        return
    import fcntl
    with contextlib.ExitStack() as held:
        files = [held.enter_context(open(ROOT / ("place-%d.lock" % n), "w")) for n in range(WIDTH)]
        for f in files:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                continue
        else:
            fcntl.flock(random.choice(files), fcntl.LOCK_EX)
        yield


def do_task(run, task, model, stop):
    i, began = task["id"], time.time()
    note, why = run.state[i].get("note", ""), ""
    work = make_copy(run, task)
    before = digest(work)
    try:
        passed, said = check(run, task, work)
        if passed:
            run.save(i, status="refused", why="its check passes before any work, so it proves nothing")
            run.say("REFUSED %s: its check already passes before any work. Write a check that fails until it is done." % i)
            return
        for n in range(1, TRIES + 1):
            if stop.is_set():
                return
            if not model.answers() and not model.ready():
                why = "the model on the PC does not answer"
                break
            prompt = "The current folder is %s\n\n%s\n\nYou own only: %s" % (work, task["brief"].strip(), ", ".join(task["owns"]))
            if task.get("commands"):
                prompt += ("\n\nYour commands, for the tool `run` (a * is one word you fill in):\n" + "\n".join(task["commands"]))
            if note:
                prompt += "\n\nA reviewer sent an earlier version of this back. Their words:\n" + note
            if why:
                prompt += ("\n\nAn earlier try left the files as they are now, and it is not done. What was wrong:\n%s"
                           "\nRead the files again and fix that." % why)
            with a_place():
                if stop.is_set():
                    return
                trouble, last, steps = work_once(run, task, work, model, prompt)
                if "issue with the selected model" in trouble and not stop.is_set() and model.ready():
                    trouble, last, steps = work_once(run, task, work, model, prompt)      # the PC was reloading the model
            if stop.is_set():
                return
            files, strays = put_back_strays(run, task, work, before)
            passed, said = check(run, task, work) if files else (False, "No file you own was changed.")
            if task.get("commands") and not (run.dir / "output" / i).exists():
                passed, said = False, "You ran none of your commands, so what you wrote is made up. Run them first, with the tool `run`."
            run.save(i, tries=run.state[i]["tries"] + 1)
            if strays:
                said += "\nThese files are not yours, and your changes to them were undone: " + ", ".join(strays[:10])
            if passed:
                odd = [trouble] if trouble else []
                odd += ["undid its changes to %s, not its files" % ", ".join(strays[:10])] if strays else []
                finish(run, task, work, files, "\n".join([last] + odd))
                run.save(i, status="passed", files=files, seconds=round(time.time() - began), why="")
                run.say("PASSED %s on try %d, %d steps, %d s, %s%s. %d of %d through." % (
                    i, n, steps, time.time() - began, ", ".join(files[:4]), "".join("; " + o for o in odd),
                    run.count("passed", "taken"), len(run.tasks)))
                return
            why = (trouble + "\n" if trouble else "") + "The check `%s` failed:\n%s" % (task["check"], said)
        run.save(i, status="failed", why=why[-1500:], seconds=round(time.time() - began))
        run.say("FAILED %s: %s" % (i, " ".join(why.split())[:300]))
    except Exception as e:      # one task's trouble never ends the swarm
        run.save(i, status="failed", why=repr(e)[:500])
        run.say("FAILED %s: %r" % (i, e))
    finally:
        with run.lock:
            remove_copy(run, work)


# ---- the commands ----

def remember(run, seconds):
    book, most = (ASKS, ASKS_LINES) if run.ask else (HISTORY, HISTORY_LINES)
    lines = book.read_text(encoding="utf-8").splitlines() if book.exists() else []
    lines.append(json.dumps({
        "run": run.dir.name, "for": run.plan.get("for"), "chars": run.plan.get("chars"), "at": time.strftime("%Y-%m-%d %H:%M"), "repo": run.repo, "base": run.plan.get("base"),
        "git": common_git(run.repo), "files": sorted({f for s in run.state.values()
                                                      if s["status"] in ("passed", "taken") for f in s.get("files", [])}),
        "tasks": len(run.tasks), "through": run.count("passed", "taken"), "failed": run.count("failed"),
        "refused": run.count("refused"), "sent_back": sum(s.get("sent_back", 0) for s in run.state.values()),
        "tries": sum(s["tries"] for s in run.state.values()), "seconds": round(seconds),
        "tokens_in": sum(s.get("tokens_in", 0) for s in run.state.values()),
        "tokens_out": sum(s.get("tokens_out", 0) for s in run.state.values())}))
    book.write_text("\n".join(lines[-most:]) + "\n", encoding="utf-8")


def common_git(repo):
    """The repo's shared .git folder, which outlives the worktree the run used."""
    if not repo:
        return None
    try:
        return git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir").decode().strip()
    except (RuntimeError, OSError):
        return None


def after(entry):
    """What became of one past run's files: every later commit on main that touched them."""
    where, base, files = entry.get("git") or entry.get("repo"), entry.get("base"), entry.get("files")
    if not (where and base and files):
        return []
    run = entry.get("run", "?")
    gitdir = ["git", "--git-dir", where] if entry.get("git") else ["git", "-C", where]
    if not Path(where).exists():
        return ["AFTER %s: its repo at %s is gone, so nothing can be read." % (run, where)]
    try:
        subprocess.run(gitdir + ["fetch", "--quiet", "origin"], capture_output=True, timeout=30)
    except (subprocess.TimeoutExpired, OSError):
        pass
    for ref in ("origin/main", "HEAD"):
        p = subprocess.run(gitdir + ["log", "--format=%h %ad %s", "--date=short", "%s..%s" % (base, ref), "--", *files],
                           capture_output=True, text=True)
        if p.returncode == 0:
            break
    else:
        return ["AFTER %s: git could not read what came after %s: %s" % (run, base[:10], p.stderr.strip()[-200:])]
    commits = p.stdout.splitlines()
    if not commits:
        return ["AFTER %s: nothing has touched its files since." % run]
    return (["AFTER %s: %d later commits touch its files. Read each: a revert or a fix to what the swarm wrote is a lesson."
             % (run, len(commits))] + ["  " + c for c in commits[:10]])


def cmd_run(target):
    source = Path(target).expanduser()
    if source.is_file():
        plan = json.loads(source.read_text(encoding="utf-8"))
        bad = problems(plan)
        if bad:
            die("the tasks were refused:\n- " + "\n- ".join(bad))
        if plan.get("repo"):
            plan["repo"] = git(plan["repo"], "rev-parse", "--show-toplevel").decode().strip()
            plan["base"] = git(plan["repo"], "rev-parse", "HEAD").decode().strip()
        plan["session"] = os.environ.get("CLAUDE_CODE_SESSION_ID")
        folder = ROOT / ("%s-%s" % (time.strftime("%Y%m%d-%H%M%S"), plan["name"]))
        folder.mkdir(parents=True)
        (folder / "tasks.json").write_text(json.dumps(plan, indent=1), encoding="utf-8")
        run = Run(folder)
    else:
        run = find(target)
    pid = run.dir / "pid"
    if pid.exists() and alive(int(pid.read_text())):
        die("that run is already going")
    pid.write_text(str(os.getpid()))
    began, stop = time.time(), threading.Event()
    model = Model(stop)
    pool = concurrent.futures.ThreadPoolExecutor(min(WIDTH_MAX, int(run.plan.get("width") or WIDTH)))

    def halt(*_):
        stop.set()
        model.close()
        for p in list(running.values()):
            p.kill()
    signal.signal(signal.SIGTERM, halt)
    signal.signal(signal.SIGINT, halt)
    try:
        todo = [t for i, t in run.tasks.items() if run.state[i]["status"] == "open"]
        run.say("RUN %s: %d tasks, %d at a time. Results go to %s" % (
            run.dir.name, len(todo), pool._max_workers, run.dir / "results"))
        if not model.ready():
            if run.ask:
                remember(run, time.time() - began)
            run.say("STOPPED %s: the model on the PC does not answer and could not be started. Every task is still open."
                    % run.dir.name)
            sys.exit(1)
        if run.ask and model.busy() > ASK_BUSY_MAX:
            remember(run, time.time() - began)
            run.say("STOPPED %s: the model is busy with other conversations and could not finish this in time. "
                    "Every part is still open; read the text yourself." % run.dir.name)
            sys.exit(1)
        for f in [pool.submit(read_part if run.ask else do_task, run, t, model, stop) for t in todo]:
            f.result()
        run.save()
        remember(run, time.time() - began)
        run.say("%s %s: %d passed, %d failed, %d refused, %d open, %d s." % (
            "STOPPED" if stop.is_set() else "ENDED", run.dir.name, run.count("passed", "taken"), run.count("failed"),
            run.count("refused"), run.count("open"), time.time() - began))
    finally:
        pool.shutdown()
        model.close()
        shutil.rmtree(run.dir / "agent", ignore_errors=True)
        shutil.rmtree(run.dir / "work", ignore_errors=True)
        shutil.rmtree(run.dir / "seen", ignore_errors=True)
        pid.unlink(missing_ok=True)


ASK = """Above is %s. Answer this question from it:

%s

Reply with the notes and nothing else, for a reader who has not seen the text. Begin with the answer itself: no
heading, no plan, no remarks about the question or how you will answer it.
- First the answer, in one to five short plain sentences. Name exact ids, files, numbers and times.
- Then the evidence: the one to four lines of the text that prove it, each copied exactly after "> ". For a long line
  copy only the part that matters.
- Say only what the text says. Never guess a cause it does not state.
- If nothing in the text helps answer the question, reply with only: %s"""


def ask_model(model, messages):
    """One answer from the model, with no tools: (the words, tokens read, tokens written)."""
    body = {"model": model.id, "max_tokens": 900, "temperature": 0.2, "thinking": {"type": "disabled"}, "messages": messages}
    r = urllib.request.Request("http://127.0.0.1:%d/inference/v1/messages" % model.port, json.dumps(body).encode(),
                               {"Content-Type": "application/json", "Authorization": "Bearer local",
                                "anthropic-version": "2023-06-01"})
    with urllib.request.urlopen(r, timeout=TRY_S) as f:
        said = json.load(f)
    used = said.get("usage") or {}
    return ("".join(b.get("text", "") for b in said.get("content") or []).strip(),
            sum(used.get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")),
            used.get("output_tokens") or 0)


def settled(notes, text):
    """The notes with only real quotes: a near miss becomes the line it was copied from, anything else is taken out.
    What the model thought aloud is dropped. Returns (notes, how many quotes are left)."""
    notes = re.sub(r"<(think|thinking|analysis)>.*?</\1>", "", notes.rpartition("</think>")[2], flags=re.S).strip()
    whole, lines = plain(text), [x.strip() for x in text.splitlines() if x.strip()]
    out, real, gone = [], set(), 0
    for line in notes.splitlines():
        if not line.startswith(">"):
            out.append(line)
            continue
        quote = plain(line.lstrip("> "))
        if quote and quote not in whole:
            near = difflib.get_close_matches(quote, [plain(x)[:len(quote) + 40] for x in lines], 1, 0.8)
            quote = near[0] if near else ""
            gone += not near
        if quote and quote not in real and len(real) < QUOTES_MAX:
            real.add(quote)
            out.append("> " + quote[:QUOTE_CHARS])
    if gone:
        out.append("(%d quotes were not in the text and were taken out, so trust this less.)" % gone)
    return "\n".join(out).strip(), len(real)


TERM = r"""(?:the\s+(?:word|term|string|text|name)\s+)?(?P<t>“[^”]{2,60}”|"[^"]{2,60}"|'[^']{2,60}'|`[^`]{2,60}`|[\w./:-]{3,60})"""
QTERM = r"""(?P<t>“[^”]{2,60}”|"[^"]{2,60}"|'[^']{2,60}'|`[^`]{2,60}`)"""
DENIALS = [re.compile(p, re.I) for p in (       # a note saying a term is not in the text (2026-12-24, ticket 10112)
    r"\bno\s+(?:matches|match|results?|hits?|mentions?|occurrences?|lines?|entries|instances?)\s+"
    r"(?:for|of|containing|mentioning|matching|with|about|named)\s+" + TERM,
    r"\b(?:does|did|do)\s+not\s+(?:contain|mention|include|show|list)\s+(?:any\s+)?" + TERM,
    r"\b(?:never|nowhere)\s+(?:mentions?|contains?)\s+" + TERM,
    QTERM + r"\s+(?:is|was|were|are)\s+(?:not\s+(?:found|present|there|mentioned|listed)|absent|missing|nowhere)",
    QTERM + r"\s+(?:does|did)\s+not\s+(?:appear|occur|show\s+up)")]


def denied(notes, text):
    """Terms the notes say are not in the text that are in it: [(term, [(line number, line), ...])].
    The quotes are checked against the text; this checks the other half, a claim that something is not there."""
    lines, found = text.splitlines(), []
    for line in notes.splitlines():
        if line.startswith(">"):
            continue
        for pattern in DENIALS:
            for m in pattern.finditer(plain(line)):
                term = m.group("t").strip("“”\"'`").strip().rstrip(".,:;")
                if len(term) < 3 or term.lower() in {"any", "the", "that", "this", "such", "other", "them"} \
                        or term in (t for t, _ in found):
                    continue
                held = [(n, x.strip()) for n, x in enumerate(lines, 1) if term.lower() in x.lower()]
                if held:
                    found.append((term, held))
    return found


def denial_why(found):
    return "Your notes say these are not in the text, but they are:\n" + "\n".join(
        '- "%s" is on %d line%s (%s), for example: %s' % (t, len(h), "" if len(h) == 1 else "s",
                                                         ", ".join(str(n) for n, _ in h[:12]), h[-1][1][:200])
        for t, h in found)


def read_part(run, task, model, stop):
    """One worker on one part. It is handed the text, so it needs no tools, and its quotes are checked here."""
    i, began, why = task["id"], time.time(), ""
    text = (run.dir / "text" / (i + ".txt")).read_text(encoding="utf-8")
    brief = ASK % (task["what"], run.plan["goal"], NOTHING)
    if run.state[i].get("note"):
        brief += "\n\nAn earlier answer missed something. What to look for:\n" + run.state[i]["note"]
    messages, halved = [{"role": "user", "content": text + "\n\n----\n" + brief}], False
    for attempt in range(ASK_TRIES):
        try:
            with a_place():
                if stop.is_set():
                    return
                notes, read, wrote = ask_model(model, messages)
        except (OSError, ValueError) as e:
            why = "the model did not answer: %s" % e
            if stop.is_set():
                why = "stopped before the model finished: the caller ran out of time"
                break
            if not model.ready():
                break
            if len(text) > 2000:      # a full part that did not come back is tried once more with its first half
                text = text[:len(text) // 2]
                messages = [{"role": "user", "content": text + "\n\n----\n" + brief}]
                halved = True
            continue
        was = run.state[i]
        run.save(i, tries=was["tries"] + 1, tokens_in=was.get("tokens_in", 0) + read, tokens_out=was.get("tokens_out", 0) + wrote)
        notes, real = settled(notes, text)
        found = denied(notes, text)
        if found and attempt < ASK_TRIES - 1:
            why = denial_why(found)
            messages = messages[:1] + [{"role": "assistant", "content": notes or "(nothing)"},
                                       {"role": "user", "content": why + "\n\nReply with the whole corrected notes and nothing else."}]
            continue
        if found:
            notes += "\n\n(%s\nSo trust this less.)" % denial_why(found)
        if real or notes.strip("*`. ") == NOTHING:
            if halved:
                notes += "\n\n(Only the first half of this part was read; the second half went unread.)"
            (run.dir / "results").mkdir(exist_ok=True)
            (run.dir / "results" / (i + ".md")).write_text(notes + "\n", encoding="utf-8")
            run.save(i, status="passed", files=[], seconds=round(time.time() - began), why="")
            return
        why = 'It gave no evidence that is in the text. Add lines starting with "> ", each copied exactly from the text.'
        messages = messages[:1] + [{"role": "assistant", "content": notes or "(nothing)"},
                                   {"role": "user", "content": why + "\n\nReply with the whole corrected notes and nothing else."}]
    run.save(i, status="failed", why=why[-1500:], seconds=round(time.time() - began))


def parts_of(sources):
    """Long text cut into pieces one worker can read whole: (where it is from, the piece)."""
    for label, text in sources:
        piece, size, first = [], 0, 1
        for n, whole in enumerate(text.splitlines(), 1):
            for i in range(0, max(len(whole), 1), LINE_MAX):
                line = whole[i:i + LINE_MAX]
                if piece and (size + len(line) + 1 > PART_CHARS or len(piece) >= PART_LINES):
                    yield "%s from line %d" % (label, first), "\n".join(piece)
                    piece, size, first = [], 0, n
                piece.append(line)
                size += len(line) + 1
        if piece:
            yield (label if first == 1 else "%s from line %d" % (label, first)), "\n".join(piece)


def cmd_ask(*given):
    """One question about long text, one worker a part. The session reads the notes instead of the text."""
    given, routine, only = list(given), None, []
    if given[:1] == ["--for"]:
        routine, given = given[1], given[2:]
    if given[:1] == ["--again"]:
        name, why, only = given[1], given[2], [p.replace(".txt", "") for p in given[3:]]
        run = find(name)
        if not run.ask or set(only) - set(run.state):
            die("%s is not an ask with those parts" % name)
        for i, s in [(i, s) for i, s in run.state.items() if not only or i in only]:
            run.save(i, status="open", note=("%s\n%s" % (s.get("note", ""), why)).strip(), why="",
                     sent_back=s.get("sent_back", 0) + 1)
    else:
        question, files = (given or [""])[0].strip(), [Path(f).expanduser() for f in given[1:]]
        if not question or question.startswith("--"):
            die("ask needs a question")
        sources = ([(f.name, f.read_text(encoding="utf-8", errors="replace")) for f in files] if files
                   else [("the text", sys.stdin.buffer.read().decode(errors="replace"))])
        parts = [(label, text) for label, text in parts_of(sources) if text.strip()]
        if not parts:
            die("there is no text to read: the files or the pipe are empty")
        if len(parts) > PARTS_MAX:
            die("that is %d parts and %d is the most: cut it down with grep, tail or a date first" % (len(parts), PARTS_MAX))
        name = "%s-ask-%d" % (time.strftime("%Y%m%d-%H%M%S"), os.getpid())
        text_dir, tasks = ROOT / name / "text", []
        text_dir.mkdir(parents=True)
        for n, (label, text) in enumerate(parts, 1):
            part = "part-%02d" % n
            (text_dir / (part + ".txt")).write_text(text, encoding="utf-8")
            tasks.append({"id": part, "label": label, "what": label if len(parts) == 1 else
                          "%s, one of %d parts, so it may begin or end midway" % (label, len(parts))})
        plan = {"name": "ask", "ask": True, "goal": question, "for": routine, "chars": sum(len(t) for _, t in parts),
                "session": os.environ.get("CLAUDE_CODE_SESSION_ID"), "tasks": tasks}
        (ROOT / name / "tasks.json").write_text(json.dumps(plan, indent=1), encoding="utf-8")
    try:
        cmd_run(name)
    except SystemExit:
        sys.exit("locust: the model on the PC does not answer or is busy with other conversations. Read the text yourself: %s" % (ROOT / name / "text"))
    run = find(name)
    for i, t in run.tasks.items():
        if only and i not in only:
            continue
        where = "[%s.txt, %s]" % (i, t["label"])
        if run.state[i]["status"] != "passed":
            print("%s NOT READ, so read it yourself: %s\n" % (where, " ".join(run.state[i].get("why", "").split())[:160]))
            continue
        notes = (run.dir / "results" / (i + ".md")).read_text(encoding="utf-8").strip()
        print("%s holds no answer\n" % where if notes.strip("*`. ") == NOTHING else "%s\n%s\n" % (where, notes))
    print("The quotes are checked, the sentences are not. The text is in %s\nMissing something: locust.py ask --again %s "
          '"<what to look for>" [part-01 ...]' % (run.dir / "text", name))


def alive(pid):
    if WINDOWS:
        out = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid, "/NH"], capture_output=True, text=True).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def cmd_watch(name):
    run = find(name)
    log, pid = run.dir / "events.log", run.dir / "pid"
    with open(log, encoding="utf-8") as f:
        while True:
            going = pid.exists() and alive(int(pid.read_text() or 0))
            for line in f:
                print(line.rstrip(), flush=True)
            if not going:
                if run.count("open") and Run(run.dir).count("open"):
                    print("The runner is gone and tasks are open. `run %s` works them." % name, flush=True)
                return
            time.sleep(1)


def cmd_take(name, *ids):
    run = find(name)
    for i in ids or die("name the tasks to take"):
        if run.state.get(i, {}).get("status") != "passed":
            die("%s has not passed, or was already taken" % i)
        if run.repo:
            git(run.repo, "apply", "--3way", data=(run.dir / "results" / (i + ".patch")).read_bytes())
        made = [git(run.repo, "hash-object", "--", p).decode().strip() for p in run.state[i]["files"]
                if (Path(run.repo) / p).is_file()] if run.repo else []
        run.save(i, status="taken", made=made)
        print("TAKEN %s: %s" % (i, ", ".join(run.state[i]["files"])))


def cmd_again(name, i, why):
    run = find(name)
    if i not in run.tasks or run.state[i]["status"] == "taken":
        die("%s is not a task that can go back" % i)
    run.save(i, status="open", note=why, why="", sent_back=run.state[i].get("sent_back", 0) + 1)
    print("OPEN %s. `run %s` works it again." % (i, name))


def cmd_status(name=None):
    if name:
        run = find(name)
        for i, s in run.state.items():
            print("%-8s %s, %d tries%s" % (s["status"], i, s["tries"], ": " + s["why"][:200] if s.get("why") else ""))
        return
    for folder in sorted(p.parent for p in ROOT.glob("*/tasks.json")):
        run = Run(folder)
        if run.ask:
            continue
        going = (folder / "pid").exists() and alive(int((folder / "pid").read_text()))
        print("%s: %d open, %d waiting for review, %d taken, %d failed%s" % (
            folder.name, run.count("open"), run.count("passed"), run.count("taken"), run.count("failed"),
            ", running" if going else ""))
    for line in HISTORY.read_text(encoding="utf-8").splitlines()[-5:] if HISTORY.exists() else []:
        print(line)
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        for said in after(entry):
            print(said)


# ---- the session guides, the workers work ----

GUIDES_WITH = re.compile(r"/scratchpad/|/Locust/|/skills/locust/lessons\.md$|/\.claude/projects/.*/memory/")
LOCKFILES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "uv.lock", "Cargo.lock", "go.sum"}
TAKE_OVER = re.compile(r"(?<!don't )(?<!not )\b((do|finish|fix|write) (it|this|that|them|the rest) yourself|"
                       r"take (it )?over|(skip|drop|without) the locusts?)\b", re.I)
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
NOT_YOURS = ("This is a /locust session: the workers do the work and you guide them. %s Write it as a task (brief, owns, "
             "check) and `locust.py run` it. A piece that came back wrong goes back with `again`, or is split smaller. If the "
             "workers cannot do it, leave it undone and tell the owner which piece and why.")


def locust_since(transcript, session):
    """When this session's /locust work began, or None once it is over: the owner has written again and no
    task is open or waiting for review, or the owner has told the session to do the work itself."""
    began, said = None, None
    for line in open(transcript, encoding="utf-8"):
        if '"user"' not in line and '"Skill"' not in line:
            continue
        e = json.loads(line)
        content = (e.get("message") or {}).get("content") or []
        blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content
        if e.get("type") == "assistant":
            called = any(b.get("name") == "Skill" and (b.get("input") or {}).get("skill") == "locust" for b in blocks)
        elif e.get("type") == "user" and not (e.get("isMeta") or e.get("isCompactSummary") or e.get("isSidechain")):
            text = "\n".join(b.get("text", "") for b in blocks if b.get("type") == "text")
            called = "<command-name>/locust</command-name>" in text
            if text and not called and (not text.startswith("<") or (e.get("origin") or {}).get("kind") == "human"):
                said = text
        else:
            continue
        if called:
            began, said = datetime.fromisoformat(e["timestamp"].replace("Z", "+00:00")).timestamp(), None
    if not began or said and (TAKE_OVER.search(said) or not any(
            r.count("open", "passed") for r in session_runs(session))):
        return None
    return began


def session_runs(session):
    return [r for r in (Run(p.parent) for p in ROOT.glob("*/tasks.json"))
            if session and r.plan.get("session") == session and not r.ask]


def not_the_swarms(repo, since, made):
    """The files in a repo written since then that hold neither a worker's result nor anything git already had.
    Hidden files and lockfiles are left out, since a worker cannot write them, and so is anything that is not text."""
    def lines(*args):
        return [x for x in git(repo, *args, ok=(0, 128)).decode(errors="replace").split("\0") if x]
    base = git(repo, "rev-list", "-1", "--before=%d" % since, "HEAD", ok=(0, 128)).decode().strip() or EMPTY_TREE
    files = lines("diff", "--name-only", "--no-renames", "--diff-filter=AM", "-z", base) + lines(
        "ls-files", "--others", "--exclude-standard", "-z")
    known, found = set(made), []
    for ref in (base, "origin/main"):
        known |= {row.split()[2] for row in lines("ls-tree", "-r", "-z", ref)}
    for p in files:
        path = Path(repo) / p
        if (Path(p).name in LOCKFILES or any(x.startswith(".") for x in Path(p).parts) or not path.is_file()
                or path.stat().st_mtime < since or b"\0" in path.read_bytes()[:8000]):
            continue
        if git(repo, "hash-object", "--", p).decode().strip() not in known:
            found.append(p)
    return found


def cmd_guard():
    """Before an edit or a helper agent: refuse it. After a shell command: name what it wrote that no worker did."""
    e = json.load(sys.stdin)
    given, session = e.get("tool_input") or {}, e.get("session_id")
    before = e.get("hook_event_name") == "PreToolUse"
    path = str(given.get("file_path") or given.get("notebook_path") or "").replace("\\", "/")
    if before and path and GUIDES_WITH.search(path):
        return
    since = locust_since(e["transcript_path"], session)
    if not since:
        return
    if before:
        why = "It was about to write %s itself." % path if path else "It was about to hand the work to a Claude agent."
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                 "permissionDecisionReason": NOT_YOURS % why}}))
        return
    runs = [r for r in session_runs(session) if r.repo]
    made = {h for r in runs for s in r.state.values() for h in s.get("made") or []}
    top = git(e.get("cwd") or ".", "rev-parse", "--show-toplevel", ok=(0, 128)).decode().strip()
    for repo in {r.repo for r in runs if Path(r.repo).is_dir()} or ({top} if top else set()):
        found = not_the_swarms(repo, since, made)
        if found:
            print(json.dumps({"decision": "block", "reason": NOT_YOURS % (
                "These files in %s hold changes no worker made: %s. Put each one back as it was first." % (
                    repo, ", ".join(found[:12])))}))
            return


if __name__ == "__main__":
    commands = {"run": cmd_run, "watch": cmd_watch, "take": cmd_take, "again": cmd_again, "status": cmd_status,
                "serve": cmd_serve, "quotes": cmd_quotes, "guard": cmd_guard, "ask": cmd_ask}
    if len(sys.argv) < 2 or sys.argv[1] not in commands:
        sys.exit(__doc__)
    try:
        commands[sys.argv[1]](*sys.argv[2:])
    except TypeError as e:
        die("%s\n\n%s" % (e, __doc__))
    except RuntimeError as e:
        die(str(e))
